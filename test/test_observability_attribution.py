"""失败归因测试用例。

覆盖 src/observability/attribution.py 的主要功能：
- FailureLayer 枚举
- AttributionResult 数据结构与序列化
- FailureAttributor 归因策略：
  * 空 Trace
  * RUN_CANCELLED（用户取消）
  * 显式 failure_layer
  * 失败的 TOOL_RESULT → TOOL 层
  * 验收失败关键词 → VERIFIER 层
  * 策略/上下文/状态/模型关键词
  * 兜底 UNKNOWN
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from src.events.types import Event, EventType
from src.observability.attribution import (
    AttributionResult,
    FailureAttributor,
    FailureLayer,
)
from src.observability.trace import Trace, TraceStatus


# ============================================================
# 测试辅助
# ============================================================


def _make_event(
    event_type: EventType,
    *,
    run_id: str = "r-001",
    session_id: str = "s-001",
    payload: dict | None = None,
    sequence: int = 1,
) -> Event:
    """构造测试用事件。"""
    return Event(
        event_id=str(uuid4()),
        run_id=run_id,
        session_id=session_id,
        event_type=event_type,
        sequence=sequence,
        timestamp=datetime.now(timezone.utc).isoformat(),
        payload=payload or {},
    )


def _make_trace(
    *events: Event,
    run_id: str = "r-001",
    status: TraceStatus = TraceStatus.FAILED,
) -> Trace:
    """构造测试用 Trace。"""
    trace = Trace(run_id=run_id, session_id="s-001")
    for event in events:
        trace.append(event)
    # 强制设置状态（append 会按终态事件自动更新，这里覆盖以测试非终态场景）
    trace.status = status
    return trace


# ============================================================
# FailureLayer 枚举
# ============================================================


def test_failure_layer_values() -> None:
    """FailureLayer 应包含所有失败层。"""
    assert FailureLayer.MODEL.value == "model"
    assert FailureLayer.TOOL.value == "tool"
    assert FailureLayer.CONTEXT.value == "context"
    assert FailureLayer.STATE.value == "state"
    assert FailureLayer.VERIFIER.value == "verifier"
    assert FailureLayer.POLICY.value == "policy"
    assert FailureLayer.UNKNOWN.value == "unknown"


# ============================================================
# AttributionResult 数据结构
# ============================================================


def test_attribution_result_defaults() -> None:
    """默认值应为 UNKNOWN 层，低置信度。"""
    result = AttributionResult()
    assert result.layer is FailureLayer.UNKNOWN
    assert result.reason == ""
    assert result.root_entry is None
    assert result.related_entries == []
    assert result.confidence == "low"
    assert result.suggested_fix_layer is FailureLayer.UNKNOWN
    assert result.payload_hints == []


def test_attribution_result_is_attributed() -> None:
    """is_attributed 应反映是否定位到具体层。"""
    unknown = AttributionResult()
    assert unknown.is_attributed is False

    attributed = AttributionResult(layer=FailureLayer.TOOL)
    assert attributed.is_attributed is True


def test_attribution_result_to_dict() -> None:
    """to_dict 应包含所有字段。"""
    result = AttributionResult(
        layer=FailureLayer.TOOL,
        reason="工具失败",
        run_id="r-001",
        confidence="high",
        suggested_fix_layer=FailureLayer.TOOL,
        payload_hints=["tool_failed"],
    )
    data = result.to_dict()
    assert data["layer"] == "tool"
    assert data["reason"] == "工具失败"
    assert data["run_id"] == "r-001"
    assert data["confidence"] == "high"
    assert data["suggested_fix_layer"] == "tool"
    assert data["payload_hints"] == ["tool_failed"]
    assert data["root_entry"] is None
    assert data["related_entries"] == []


# ============================================================
# FailureAttributor：空 Trace
# ============================================================


def test_attribute_empty_trace() -> None:
    """空 Trace 应返回 UNKNOWN。"""
    attributor = FailureAttributor()
    trace = Trace(run_id="r-empty", session_id="s-001")

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.UNKNOWN
    assert result.is_attributed is False
    assert "空 Trace" in result.reason
    assert result.run_id == "r-empty"


# ============================================================
# RUN_CANCELLED 不算失败
# ============================================================


def test_attribute_run_cancelled_not_failure() -> None:
    """RUN_CANCELLED 应视为用户取消，不算失败。"""
    attributor = FailureAttributor()
    event = _make_event(EventType.RUN_CANCELLED, sequence=1)
    trace = _make_trace(event, status=TraceStatus.CANCELLED)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.UNKNOWN
    assert "取消" in result.reason


# ============================================================
# 显式 failure_layer
# ============================================================


def test_attribute_explicit_layer_in_run_failed() -> None:
    """RUN_FAILED 事件 payload 含 failure_layer 时应直接采用。"""
    attributor = FailureAttributor()
    event = _make_event(
        EventType.RUN_FAILED,
        payload={
            "failure_layer": "tool",
            "reason": "工具执行失败",
        },
        sequence=1,
    )
    trace = _make_trace(event)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.TOOL
    assert result.confidence == "high"
    assert result.reason == "工具执行失败"
    assert result.is_attributed is True


def test_attribute_explicit_layer_invalid_value() -> None:
    """failure_layer 值非法时应回退到其他策略。"""
    attributor = FailureAttributor()
    event = _make_event(
        EventType.RUN_FAILED,
        payload={"failure_layer": "not_a_real_layer"},
        sequence=1,
    )
    trace = _make_trace(event)

    result = attributor.attribute(trace)

    # 非法值应被忽略，回退到兜底 UNKNOWN
    assert result.layer is FailureLayer.UNKNOWN


def test_attribute_explicit_layer_in_error_event() -> None:
    """ERROR 事件 payload 含 failure_layer 时也应采用。"""
    attributor = FailureAttributor()
    error_event = _make_event(
        EventType.ERROR,
        payload={
            "failure_layer": "model",
            "error": "API 调用失败",
        },
        sequence=1,
    )
    terminal_event = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(error_event, terminal_event)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.MODEL
    assert result.confidence == "high"


# ============================================================
# 失败的 TOOL_RESULT → TOOL 层
# ============================================================


def test_attribute_failed_tool_result() -> None:
    """失败的 TOOL_RESULT 应归因为 TOOL 层。"""
    attributor = FailureAttributor()
    tool_failed = _make_event(
        EventType.TOOL_RESULT,
        payload={
            "tool_name": "shell",
            "success": False,
            "error": "命令执行失败",
        },
        sequence=1,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(tool_failed, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.TOOL
    assert result.confidence == "high"
    assert "shell" in result.reason
    assert result.root_entry is not None
    assert result.root_entry.event is tool_failed


def test_attribute_successful_tool_result_not_attributed() -> None:
    """成功的 TOOL_RESULT 不应被归因为 TOOL 层失败。"""
    attributor = FailureAttributor()
    tool_ok = _make_event(
        EventType.TOOL_RESULT,
        payload={"tool_name": "shell", "success": True},
        sequence=1,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(tool_ok, terminal)

    result = attributor.attribute(trace)

    # 没有 failed tool → 走关键词匹配 → 兜底 UNKNOWN
    assert result.layer is FailureLayer.UNKNOWN


# ============================================================
# 验收失败关键词 → VERIFIER 层
# ============================================================


def test_attribute_verifier_failed_keyword() -> None:
    """payload 含 verifier_failed 应归因为 VERIFIER 层。"""
    attributor = FailureAttributor()
    event = _make_event(
        EventType.ERROR,
        payload={"error": "verifier_failed: 验收未通过"},
        sequence=1,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(event, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.VERIFIER
    assert "verifier_failed" in result.payload_hints


def test_attribute_completion_denied_keyword() -> None:
    """payload 含 completion_denied 应归因为 VERIFIER 层。"""
    attributor = FailureAttributor()
    event = _make_event(
        EventType.ERROR,
        payload={"error": "completion_denied: 完成被拒绝"},
        sequence=1,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(event, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.VERIFIER


# ============================================================
# 策略层关键词
# ============================================================


def test_attribute_policy_keyword() -> None:
    """payload 含 permission_denied 应归因为 POLICY 层。"""
    attributor = FailureAttributor()
    event = _make_event(
        EventType.ERROR,
        payload={"error": "permission_denied: 权限不足"},
        sequence=1,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(event, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.POLICY


def test_attribute_policy_budget_exhausted() -> None:
    """payload 含 budget_exhausted 应归因为 POLICY 层。"""
    attributor = FailureAttributor()
    event = _make_event(
        EventType.ERROR,
        payload={"error": "budget_exhausted: 预算耗尽"},
        sequence=1,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(event, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.POLICY


# ============================================================
# 上下文层关键词
# ============================================================


def test_attribute_context_keyword() -> None:
    """payload 含 context_length_exceeded 应归因为 CONTEXT 层。"""
    attributor = FailureAttributor()
    event = _make_event(
        EventType.ERROR,
        payload={"error": "context_length_exceeded: 上下文超限"},
        sequence=1,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(event, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.CONTEXT


# ============================================================
# 状态层关键词
# ============================================================


def test_attribute_state_keyword() -> None:
    """payload 含 state_error 应归因为 STATE 层。"""
    attributor = FailureAttributor()
    event = _make_event(
        EventType.ERROR,
        payload={"error": "state_error: 状态机非法转移"},
        sequence=1,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(event, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.STATE


# ============================================================
# 模型层关键词
# ============================================================


def test_attribute_model_keyword() -> None:
    """payload 含 model_error 应归因为 MODEL 层。"""
    attributor = FailureAttributor()
    event = _make_event(
        EventType.ERROR,
        payload={"error": "model_error: API 调用失败"},
        sequence=1,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(event, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.MODEL


def test_attribute_api_error_keyword() -> None:
    """payload 含 api_error 应归因为 MODEL 层。"""
    attributor = FailureAttributor()
    event = _make_event(
        EventType.ERROR,
        payload={"error": "api_error: 网络异常"},
        sequence=1,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(event, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.MODEL


# ============================================================
# 工具层关键词（无 failed TOOL_RESULT 时）
# ============================================================


def test_attribute_tool_keyword_only() -> None:
    """payload 含 tool_failed 关键词（非 TOOL_RESULT 事件）应归因为 TOOL 层。"""
    attributor = FailureAttributor()
    event = _make_event(
        EventType.ERROR,
        payload={"error": "tool_failed: 工具异常"},
        sequence=1,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=2)
    trace = _make_trace(event, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.TOOL


# ============================================================
# 兜底 UNKNOWN
# ============================================================


def test_attribute_fallback_unknown() -> None:
    """无任何失败信号时应回退到 UNKNOWN。"""
    attributor = FailureAttributor()
    # 一些无关事件
    decision = _make_event(EventType.AGENT_DECISION, sequence=1)
    progress = _make_event(EventType.PROGRESS_UPDATED, sequence=2)
    terminal = _make_event(EventType.RUN_FAILED, sequence=3)
    trace = _make_trace(decision, progress, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.UNKNOWN
    assert result.confidence == "low"
    assert result.root_entry is not None
    # 兜底时使用终态事件作为根因
    assert result.root_entry.event is terminal


# ============================================================
# 优先级：失败的 TOOL_RESULT > 验收关键词 > 其他关键词
# ============================================================


def test_attribute_priority_failed_tool_over_keyword() -> None:
    """失败的 TOOL_RESULT 优先于其他关键词（除显式 failure_layer 外）。"""
    attributor = FailureAttributor()
    # 先有 model_error 关键词事件
    error_event = _make_event(
        EventType.ERROR,
        payload={"error": "model_error: 模型错误"},
        sequence=1,
    )
    # 后有失败的 TOOL_RESULT（应优先采用）
    tool_failed = _make_event(
        EventType.TOOL_RESULT,
        payload={"tool_name": "shell", "success": False},
        sequence=2,
    )
    terminal = _make_event(EventType.RUN_FAILED, sequence=3)
    trace = _make_trace(error_event, tool_failed, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.TOOL


# ============================================================
# 优先级：显式 failure_layer > 其他
# ============================================================


def test_attribute_priority_explicit_layer_over_tool() -> None:
    """显式 failure_layer 优先于失败的 TOOL_RESULT。"""
    attributor = FailureAttributor()
    tool_failed = _make_event(
        EventType.TOOL_RESULT,
        payload={"tool_name": "shell", "success": False},
        sequence=1,
    )
    # 终态事件显式指定 layer=MODEL（即使有 tool 失败）
    terminal = _make_event(
        EventType.RUN_FAILED,
        payload={"failure_layer": "model", "reason": "模型超时"},
        sequence=2,
    )
    trace = _make_trace(tool_failed, terminal)

    result = attributor.attribute(trace)

    assert result.layer is FailureLayer.MODEL
    assert result.confidence == "high"


# ============================================================
# 无终态事件
# ============================================================


def test_attribute_no_terminal_event() -> None:
    """无终态事件时应根据其他信号归因。"""
    attributor = FailureAttributor()
    error_event = _make_event(
        EventType.ERROR,
        payload={"error": "model_error: 模型错误"},
        sequence=1,
    )
    # 没有 RUN_FAILED/RUN_CANCELLED
    trace = _make_trace(error_event, status=TraceStatus.RECORDING)

    result = attributor.attribute(trace)

    # terminal 为 None，但 ERROR 事件可被关键词匹配
    assert result.layer is FailureLayer.MODEL
