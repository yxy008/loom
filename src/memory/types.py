"""四层记忆数据结构与模型客户端接口。

对应 spec SubTask 10.1：将记忆管线重构为正式模块的数据结构。

设计依据：
- 保持与 scripts/ 原有产物字段完全一致（to_dict 输出格式锁）
- 抽取靠模型，治理靠代码：晋升判定（promotion_reason）由代码执行
- MemoryModelClient 为 Protocol，默认 Agently 实现，测试可注入 mock

字段对照表（与 scripts/ 产物保持一致）：
- RawEvent ↔ raw_events.jsonl 行
- ConsolidatedSession ↔ consolidated_sessions.jsonl 行
- CandidateMemory ↔ candidate_memories.jsonl 行
- SemanticRule ↔ semantic_rules.jsonl 行
- KeptCandidate ↔ kept_candidates.jsonl 行
- TaskBrief ↔ task_brief.json
- HeartbeatStateData ↔ heartbeat_state.json
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, runtime_checkable


# ============================================================
# 枚举：记忆层、晋升原因、语义类型
# ============================================================


class MemoryLayer(Enum):
    """四层记忆枚举。"""

    RAW = "raw"
    CONSOLIDATED = "consolidated"
    SEMANTIC = "semantic"
    WORKING = "working"


class PromotionReason(Enum):
    """语义规则晋升原因。

    与 scripts/04_promote_semantic.py 的 promotion_reason 函数输出一致。
    """

    REPEATED_ACROSS_SESSIONS = "repeated_across_sessions"
    TOOL_FAILURE_EVIDENCE = "tool_failure_evidence"
    EXPLICIT_USER_INSTRUCTION = "explicit_user_instruction"


class SemanticKind(Enum):
    """语义规则类型。

    与 scripts/04 的 SEMANTIC_KIND_BY_TYPE 映射一致：
    - user_preference → user_preference_rule
    - lesson → project_rule
    - fact → stable_fact
    """

    USER_PREFERENCE_RULE = "user_preference_rule"
    PROJECT_RULE = "project_rule"
    STABLE_FACT = "stable_fact"


# candidate.type → SemanticKind 映射（与 scripts/ 一致）
SEMANTIC_KIND_BY_TYPE: dict[str, str] = {
    "user_preference": "user_preference_rule",
    "lesson": "project_rule",
    "fact": "stable_fact",
}


# ============================================================
# Raw Episodic 层数据结构
# ============================================================


@dataclass
class RawEvent:
    """原始事件（Raw Episodic 层）。

    对应 raw_events.jsonl 的每一行。原样记录对话与工具调用事件。

    属性说明：
    - event_id: 事件唯一标识
    - project_id: 项目标识
    - session_id: 会话标识
    - turn: 会话内轮次
    - role: 角色（user / assistant / tool）
    - text: 事件文本
    - tool: 工具名（仅工具事件有值）
    - status: 工具状态（success / failed，仅工具事件有值）
    """

    event_id: str
    project_id: str
    session_id: str
    turn: int
    role: str
    text: str
    tool: str | None = None
    status: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict（字段顺序与 scripts/ 一致）。"""
        return {
            "event_id": self.event_id,
            "project_id": self.project_id,
            "session_id": self.session_id,
            "turn": self.turn,
            "role": self.role,
            "tool": self.tool,
            "status": self.status,
            "text": self.text,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RawEvent":
        """从 dict 构造。"""
        return cls(
            event_id=str(data["event_id"]),
            project_id=str(data["project_id"]),
            session_id=str(data["session_id"]),
            turn=int(data["turn"]),
            role=str(data["role"]),
            text=str(data["text"]),
            tool=data.get("tool"),
            status=data.get("status"),
        )


# event_index.jsonl 行与 raw_events.jsonl 行字段一致，复用 RawEvent 表示
# 为保持清晰，提供别名
EventIndexEntry = RawEvent


# ============================================================
# Consolidated Episodic 层数据结构
# ============================================================


@dataclass
class ConsolidatedSession:
    """整理后的会话摘要（Consolidated Episodic 层）。

    对应 consolidated_sessions.jsonl 的每一行。

    属性说明：
    - project_id: 项目标识
    - session_id: 会话标识
    - summary: 会话摘要（三句话以内）
    - source_event_ids: 源事件 id 列表
    - candidate_count: 候选记忆数量
    """

    project_id: str
    session_id: str
    summary: str
    source_event_ids: list[str] = field(default_factory=list)
    candidate_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "project_id": self.project_id,
            "session_id": self.session_id,
            "summary": self.summary,
            "source_event_ids": list(self.source_event_ids),
            "candidate_count": self.candidate_count,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConsolidatedSession":
        """从 dict 构造。"""
        return cls(
            project_id=str(data["project_id"]),
            session_id=str(data["session_id"]),
            summary=str(data["summary"]),
            source_event_ids=list(data.get("source_event_ids") or []),
            candidate_count=int(data.get("candidate_count", 0)),
        )


@dataclass
class CandidateMemory:
    """候选记忆（Consolidated Episodic 层）。

    对应 candidate_memories.jsonl 的每一行。
    候选记忆等待晋升为 SemanticRule 或保留为 KeptCandidate。

    属性说明：
    - candidate_id: 候选 id（格式 "<session_id>#<idx>"）
    - project_id: 项目标识
    - session_id: 会话标识
    - type: 类型（user_preference / fact / lesson）
    - statement: 记忆陈述
    - durable: 是否显式要求长期生效
    - supported_event_ids: 支撑事件 id 列表
    """

    candidate_id: str
    project_id: str
    session_id: str
    type: str
    statement: str
    durable: bool = False
    supported_event_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "candidate_id": self.candidate_id,
            "project_id": self.project_id,
            "session_id": self.session_id,
            "type": self.type,
            "statement": self.statement,
            "durable": self.durable,
            "supported_event_ids": list(self.supported_event_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CandidateMemory":
        """从 dict 构造。"""
        return cls(
            candidate_id=str(data["candidate_id"]),
            project_id=str(data["project_id"]),
            session_id=str(data["session_id"]),
            type=str(data.get("type", "fact")),
            statement=str(data.get("statement", "")),
            durable=bool(data.get("durable", False)),
            supported_event_ids=list(data.get("supported_event_ids") or []),
        )


# ============================================================
# Semantic-Policy 层数据结构
# ============================================================


@dataclass
class SemanticRule:
    """语义规则（Semantic-Policy 层）。

    对应 semantic_rules.jsonl 的每一行。
    已晋升的稳定规则，构成 task_brief 的 stable_rules。

    属性说明：
    - rule_id: 规则 id（格式 "rule_NNN"）
    - project_id: 项目标识
    - kind: 规则类型（user_preference_rule / project_rule / stable_fact）
    - rule: 规则陈述
    - promotion_reason: 晋升原因
    - supporting_event_ids: 支撑事件 id 列表
    - supporting_sessions: 支撑会话 id 列表
    - derived_from: 派生来源（含 session_id 与 summary）
    """

    rule_id: str
    project_id: str
    kind: str
    rule: str
    promotion_reason: str
    supporting_event_ids: list[str] = field(default_factory=list)
    supporting_sessions: list[str] = field(default_factory=list)
    derived_from: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "rule_id": self.rule_id,
            "project_id": self.project_id,
            "kind": self.kind,
            "rule": self.rule,
            "promotion_reason": self.promotion_reason,
            "supporting_event_ids": list(self.supporting_event_ids),
            "supporting_sessions": list(self.supporting_sessions),
            "derived_from": [dict(item) for item in self.derived_from],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SemanticRule":
        """从 dict 构造。"""
        return cls(
            rule_id=str(data["rule_id"]),
            project_id=str(data["project_id"]),
            kind=str(data["kind"]),
            rule=str(data["rule"]),
            promotion_reason=str(data["promotion_reason"]),
            supporting_event_ids=list(data.get("supporting_event_ids") or []),
            supporting_sessions=list(data.get("supporting_sessions") or []),
            derived_from=[dict(item) for item in (data.get("derived_from") or [])],
        )


@dataclass
class KeptCandidate:
    """暂留候选（Semantic-Policy 层）。

    对应 kept_candidates.jsonl 的每一行。
    证据不足晋升的候选，保留待后续积累。

    属性说明：
    - project_id: 项目标识
    - statement: 记忆陈述
    - member_ids: 合并成员 id 列表
    - reason: 保留原因（默认 "not_enough_evidence"）
    """

    project_id: str
    statement: str
    member_ids: list[str] = field(default_factory=list)
    reason: str = "not_enough_evidence"

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "project_id": self.project_id,
            "statement": self.statement,
            "member_ids": list(self.member_ids),
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "KeptCandidate":
        """从 dict 构造。"""
        return cls(
            project_id=str(data["project_id"]),
            statement=str(data["statement"]),
            member_ids=list(data.get("member_ids") or []),
            reason=str(data.get("reason", "not_enough_evidence")),
        )


# ============================================================
# Working Memory 层数据结构
# ============================================================


@dataclass
class TaskBrief:
    """任务简报（Working Memory 层）。

    对应 task_brief.json。按当前任务挑选稳定规则与相关片段组装。

    属性说明：
    - task: 当前任务描述
    - project_id: 项目标识
    - stable_rules: 稳定规则列表（含 rule_id / kind / rule / promotion_reason）
    - selected_episodes: 选中片段列表（含 session_id / summary）
    - source_files: 源文件路径列表
    """

    task: str
    project_id: str
    stable_rules: list[dict[str, str]] = field(default_factory=list)
    selected_episodes: list[dict[str, str]] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "task": self.task,
            "project_id": self.project_id,
            "stable_rules": [dict(rule) for rule in self.stable_rules],
            "selected_episodes": [dict(ep) for ep in self.selected_episodes],
            "source_files": list(self.source_files),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskBrief":
        """从 dict 构造。"""
        return cls(
            task=str(data["task"]),
            project_id=str(data["project_id"]),
            stable_rules=[dict(rule) for rule in (data.get("stable_rules") or [])],
            selected_episodes=[dict(ep) for ep in (data.get("selected_episodes") or [])],
            source_files=list(data.get("source_files") or []),
        )

    def to_prompt_section(self) -> str:
        """转换为可注入系统提示的文本段。

        Returns:
            可注入 PromptBuilder 的文本段。
        """
        parts: list[str] = [f"## 任务简报: {self.task}"]
        if self.stable_rules:
            parts.append("\n稳定规则:")
            for rule in self.stable_rules:
                parts.append(f"- [{rule.get('kind', '')}] {rule.get('rule', '')}")
        if self.selected_episodes:
            parts.append("\n相关片段:")
            for ep in self.selected_episodes:
                parts.append(f"- {ep.get('summary', '')}")
        return "\n".join(parts)


# ============================================================
# 心跳状态数据结构
# ============================================================


@dataclass
class HeartbeatStateData:
    """心跳状态（Checkpoint 层）。

    对应 heartbeat_state.json。记录已处理事件与上次报告。

    属性说明：
    - processed_event_ids: 已处理事件 id 列表
    - last_report: 上次心跳报告（含 new_raw_count / processed_event_count / steps_ran / next_interval_seconds）
    """

    processed_event_ids: list[str] = field(default_factory=list)
    last_report: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "processed_event_ids": list(self.processed_event_ids),
            "last_report": dict(self.last_report),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HeartbeatStateData":
        """从 dict 构造。"""
        return cls(
            processed_event_ids=list(data.get("processed_event_ids") or []),
            last_report=dict(data.get("last_report") or {}),
        )


# ============================================================
# 通用记忆事件（用于适配层记录）
# ============================================================


@dataclass
class MemoryEvent:
    """记忆事件（适配层用）。

    适配层接收到 Agent Loop 的事件后，转换为 RawEvent 写入 raw_events.jsonl。
    此结构作为适配层入参，解耦 Agent Loop 与 RawEvent 的字段。

    属性说明：
    - event_id: 事件唯一标识
    - session_id: 会话标识
    - turn: 会话内轮次
    - role: 角色
    - text: 事件文本
    - tool: 工具名（可选）
    - status: 工具状态（可选）
    """

    event_id: str
    session_id: str
    turn: int
    role: str
    text: str
    tool: str | None = None
    status: str | None = None

    def to_raw_event(self, project_id: str) -> RawEvent:
        """转换为 RawEvent。

        Args:
            project_id: 项目标识。

        Returns:
            RawEvent 实例。
        """
        return RawEvent(
            event_id=self.event_id,
            project_id=project_id,
            session_id=self.session_id,
            turn=self.turn,
            role=self.role,
            text=self.text,
            tool=self.tool,
            status=self.status,
        )


# ============================================================
# 模型客户端接口
# ============================================================


@runtime_checkable
class MemoryModelClient(Protocol):
    """记忆模型客户端接口。

    抽象记忆管线中的模型调用，便于测试注入 mock。
    默认实现 AgentlyMemoryModelClient 使用 Agently + DeepSeek。

    两个核心模型调用：
    - extract_session_memories: 单会话记忆抽取（03 逻辑）
    - merge_candidates: 候选记忆合并（04 逻辑）

    设计依据：抽取靠模型，治理靠代码。模型负责理解语义，
    代码负责晋升判定（promotion_reason）与格式校验。
    """

    async def extract_session_memories(
        self, session_events: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """单会话记忆抽取。

        Args:
            session_events: 单会话的事件列表（dict 格式）。

        Returns:
            抽取结果，含 episode_summary 与 memory_items。
        """
        ...

    async def merge_candidates(
        self, candidates: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """候选记忆合并。

        Args:
            candidates: 候选记忆列表（含 candidate_id / type / statement）。

        Returns:
            合并后的记忆列表，每项含 statement / type / member_ids。
        """
        ...
