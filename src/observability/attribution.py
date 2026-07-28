"""失败归因。

对应 spec SubTask 18.1：从 Trace 定位失败层（模型/工具/上下文/状态/验证）。

设计依据：
- 重要失败进入回归闭环：保存 Trace，定位失败层，加入 Eval 集
- 失败归因由代码执行：基于 Trace 中的事件类型与 payload 推断，不依赖模型自述
- 修改最接近根因的 Loom 层：归因结果指向具体的 Loom 层（不是模型权重）

失败层分类（FailureLayer）：
- MODEL:     模型层（API 错误、超时、无效输出、token 超限）
- TOOL:      工具层（命令执行失败、参数校验失败、工具异常）
- CONTEXT:   上下文层（上下文窗口超限、关键信息丢失）
- STATE:     状态层（状态机非法转移、会话状态不一致）
- VERIFIER:  验证层（验收未通过、测试失败、断言失败）
- POLICY:    策略层（权限拒绝、审批被拒、预算耗尽）
- UNKNOWN:   未知层（无法定位）

归因策略（按优先级从高到低）：
1. 终态事件为 RUN_CANCELLED → 用户取消，不算失败
2. 终态事件为 RUN_FAILED 且 payload 含 failure_layer → 直接采用
3. 最后一个 ERROR 事件的 payload 含 layer 提示 → 采用
4. 失败的 TOOL_RESULT → TOOL 层
5. 失败的验收（payload 含 verifier_failed / completion_denied）→ VERIFIER 层
6. 状态机异常（payload 含 state_error）→ STATE 层
7. 上下文超限（payload 含 context_length_exceeded）→ CONTEXT 层
8. 模型错误（payload 含 model_error / api_error）→ MODEL 层
9. 默认 → UNKNOWN 层
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from src.observability.trace import Trace, TraceEntry
from src.events.types import EventType


# ============================================================
# 失败层枚举
# ============================================================


class FailureLayer(Enum):
    """失败层枚举。

    每个失败层对应 Loom 的一个责任区：
    - MODEL:    模型 API、模型输出解析
    - TOOL:     工具执行、参数校验
    - CONTEXT:  上下文窗口、上下文构造
    - STATE:    状态机、会话状态
    - VERIFIER: 验收、测试、断言
    - POLICY:   权限、审批、预算
    - UNKNOWN:  无法定位
    """

    MODEL = "model"
    TOOL = "tool"
    CONTEXT = "context"
    STATE = "state"
    VERIFIER = "verifier"
    POLICY = "policy"
    UNKNOWN = "unknown"


# payload 中暗示失败层的关键词（按优先级排序）
_LAYER_KEYWORDS: list[tuple[FailureLayer, tuple[str, ...]]] = [
    (FailureLayer.VERIFIER, ("verifier_failed", "completion_denied", "acceptance_failed")),
    (FailureLayer.POLICY, ("permission_denied", "approval_rejected", "budget_exhausted", "policy_blocked")),
    (FailureLayer.CONTEXT, ("context_length_exceeded", "context_window_full", "context_overflow")),
    (FailureLayer.STATE, ("state_error", "illegal_transition", "state_inconsistent")),
    (FailureLayer.MODEL, ("model_error", "api_error", "invalid_output", "parse_failed")),
    (FailureLayer.TOOL, ("tool_failed", "command_failed", "tool_exception", "validation_failed")),
]


# ============================================================
# 归因结果
# ============================================================


@dataclass
class AttributionResult:
    """失败归因结果。

    属性说明：
    - layer: 失败层
    - reason: 归因理由（人类可读）
    - run_id: 关联的运行 ID
    - root_entry: 根因 TraceEntry（最接近失败源头的事件）
    - related_entries: 相关 TraceEntry 列表（用于回放与调试）
    - confidence: 置信度（high/medium/low）
    - suggested_fix_layer: 建议修复的 Loom 层（与 layer 通常一致）
    - payload_hints: 触发归因的 payload 关键词列表
    """

    layer: FailureLayer = FailureLayer.UNKNOWN
    reason: str = ""
    run_id: str = ""
    root_entry: TraceEntry | None = None
    related_entries: list[TraceEntry] = field(default_factory=list)
    confidence: str = "low"
    suggested_fix_layer: FailureLayer = FailureLayer.UNKNOWN
    payload_hints: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "layer": self.layer.value,
            "reason": self.reason,
            "run_id": self.run_id,
            "root_entry": self.root_entry.to_dict() if self.root_entry else None,
            "related_entries": [e.to_dict() for e in self.related_entries],
            "confidence": self.confidence,
            "suggested_fix_layer": self.suggested_fix_layer.value,
            "payload_hints": list(self.payload_hints),
        }

    @property
    def is_attributed(self) -> bool:
        """是否成功定位到具体失败层（非 UNKNOWN）。"""
        return self.layer is not FailureLayer.UNKNOWN


# ============================================================
# 失败归因器
# ============================================================


class FailureAttributor:
    """失败归因器：从 Trace 定位失败层。

    使用示例：
        attributor = FailureAttributor()
        result = attributor.attribute(trace)
        if result.is_attributed:
            print(f"失败层：{result.layer.value}，理由：{result.reason}")
    """

    def attribute(self, trace: Trace) -> AttributionResult:
        """从 Trace 推断失败层。

        Args:
            trace: 一次运行的完整 Trace。

        Returns:
            AttributionResult 归因结果。
        """
        if not trace.entries:
            return self._empty_result(trace.run_id, "空 Trace，无法归因")

        # 1. 检查终态事件
        terminal = trace.terminal_entry()
        if terminal is not None:
            # 用户取消：不算失败
            if terminal.event.event_type is EventType.RUN_CANCELLED:
                return self._empty_result(
                    trace.run_id,
                    "运行被用户取消，不算失败",
                )

            # 终态事件显式指定 failure_layer
            if terminal.event.event_type is EventType.RUN_FAILED:
                result = self._check_explicit_layer(terminal, trace.run_id)
                if result is not None:
                    return result

        # 2. 找最后一个 ERROR 事件
        error_entry = self._find_last_by_type(trace, EventType.ERROR)
        if error_entry is not None:
            result = self._check_explicit_layer(error_entry, trace.run_id)
            if result is not None:
                return result

        # 3. 找失败的 TOOL_RESULT
        failed_tool = self._find_failed_tool_result(trace)
        if failed_tool is not None:
            return self._build_result(
                layer=FailureLayer.TOOL,
                reason=f"工具调用失败：{self._tool_name(failed_tool)}",
                run_id=trace.run_id,
                root_entry=failed_tool,
                confidence="high",
                hints=self._extract_hints(failed_tool),
            )

        # 4. 找失败的验收（payload 含 verifier_failed）
        verifier_entry = self._find_by_payload_keywords(
            trace, ("verifier_failed", "completion_denied", "acceptance_failed")
        )
        if verifier_entry is not None:
            return self._build_result(
                layer=FailureLayer.VERIFIER,
                reason="验收未通过",
                run_id=trace.run_id,
                root_entry=verifier_entry,
                confidence="high",
                hints=self._extract_hints(verifier_entry),
            )

        # 5. 按关键词顺序匹配其他层
        for layer, keywords in _LAYER_KEYWORDS:
            entry = self._find_by_payload_keywords(trace, keywords)
            if entry is not None:
                return self._build_result(
                    layer=layer,
                    reason=f"检测到 {layer.value} 层失败信号",
                    run_id=trace.run_id,
                    root_entry=entry,
                    confidence="medium",
                    hints=self._extract_hints(entry),
                )

        # 6. 兜底：用终态事件本身
        if terminal is not None:
            return self._build_result(
                layer=FailureLayer.UNKNOWN,
                reason="无法精确定位失败层，使用终态事件作为根因",
                run_id=trace.run_id,
                root_entry=terminal,
                confidence="low",
                hints=[],
            )

        return self._empty_result(trace.run_id, "无终态事件，无法归因")

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _empty_result(self, run_id: str, reason: str) -> AttributionResult:
        """构造空结果。"""
        return AttributionResult(
            layer=FailureLayer.UNKNOWN,
            reason=reason,
            run_id=run_id,
            root_entry=None,
            related_entries=[],
            confidence="low",
            suggested_fix_layer=FailureLayer.UNKNOWN,
            payload_hints=[],
        )

    def _build_result(
        self,
        *,
        layer: FailureLayer,
        reason: str,
        run_id: str,
        root_entry: TraceEntry,
        confidence: str,
        hints: list[str],
    ) -> AttributionResult:
        """构造归因结果。"""
        return AttributionResult(
            layer=layer,
            reason=reason,
            run_id=run_id,
            root_entry=root_entry,
            related_entries=[root_entry],
            confidence=confidence,
            suggested_fix_layer=layer,
            payload_hints=hints,
        )

    def _check_explicit_layer(
        self, entry: TraceEntry, run_id: str
    ) -> AttributionResult | None:
        """检查事件 payload 是否显式指定 failure_layer。"""
        payload = entry.event.payload
        layer_value = payload.get("failure_layer")
        if not isinstance(layer_value, str):
            return None

        try:
            layer = FailureLayer(layer_value)
        except ValueError:
            return None

        reason = payload.get("reason") or payload.get("error") or "显式指定的失败层"
        return self._build_result(
            layer=layer,
            reason=str(reason),
            run_id=run_id,
            root_entry=entry,
            confidence="high",
            hints=self._extract_hints(entry),
        )

    def _find_last_by_type(
        self, trace: Trace, event_type: EventType
    ) -> TraceEntry | None:
        """找最后一个指定类型的事件。"""
        for entry in reversed(trace.entries):
            if entry.event.event_type is event_type:
                return entry
        return None

    def _find_failed_tool_result(self, trace: Trace) -> TraceEntry | None:
        """找失败的 TOOL_RESULT（success=False）。"""
        for entry in reversed(trace.entries):
            if entry.event.event_type is not EventType.TOOL_RESULT:
                continue
            success = entry.event.payload.get("success")
            if success is False:
                return entry
        return None

    def _find_by_payload_keywords(
        self, trace: Trace, keywords: tuple[str, ...]
    ) -> TraceEntry | None:
        """找 payload 中包含任一关键词的最后一条事件。"""
        for entry in reversed(trace.entries):
            payload_str = self._payload_to_str(entry.event.payload)
            for kw in keywords:
                if kw in payload_str:
                    return entry
        return None

    @staticmethod
    def _payload_to_str(payload: dict[str, Any]) -> str:
        """把 payload 转为可搜索的字符串。"""
        parts: list[str] = []
        for key, value in payload.items():
            parts.append(str(key))
            parts.append(str(value))
        return " ".join(parts)

    @staticmethod
    def _tool_name(entry: TraceEntry) -> str:
        """从 TOOL_RESULT 事件中提取工具名。"""
        return str(entry.event.payload.get("tool_name", "unknown"))

    @staticmethod
    def _extract_hints(entry: TraceEntry) -> list[str]:
        """从事件中提取归因提示关键词。"""
        hints: list[str] = []
        payload = entry.event.payload
        for key, value in payload.items():
            value_str = str(value).lower()
            for layer, keywords in _LAYER_KEYWORDS:
                for kw in keywords:
                    if kw in value_str or kw in str(key).lower():
                        if kw not in hints:
                            hints.append(kw)
        return hints
