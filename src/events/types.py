"""统一事件流数据结构。

对应 spec SubTask 15.1：定义统一事件流（Run ID、事件类型、载荷）。

设计依据：
- Run ID 贯穿一次调度的所有事件：从 RUN_STARTED 到 RUN_COMPLETED/FAILED/CANCELLED
- 事件类型覆盖 Agent 全生命周期：运行控制、Agent 状态、工具调用、调度协作、进度更新
- 事件载荷为结构化 dict，便于序列化与回放
- 事件序列号在同一个 Run 内单调递增，便于排序与去重
- 事件分类（EVENT_CATEGORIES）便于消费端按类别过滤
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4


class EventType(Enum):
    """事件类型枚举。

    按生命周期阶段分组：
    - 运行控制：RUN_STARTED / RUN_COMPLETED / RUN_FAILED / RUN_CANCELLED
    - Agent 状态：AGENT_STATE_CHANGED
    - 决策与行动：AGENT_DECISION / TOOL_CALLED / TOOL_RESULT
    - 调度协作：TASK_DECOMPOSED / SUBAGENT_DISPATCHED / SUBAGENT_COMPLETED
    - 进度与日志：PROGRESS_UPDATED / TOKEN_STREAMED / LOG / ERROR
    """

    # 运行控制
    RUN_STARTED = "run_started"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"
    RUN_CANCELLED = "run_cancelled"

    # Agent 状态
    AGENT_STATE_CHANGED = "agent_state_changed"

    # 决策与行动
    AGENT_DECISION = "agent_decision"
    TOOL_CALLED = "tool_called"
    TOOL_RESULT = "tool_result"

    # 调度协作
    TASK_DECOMPOSED = "task_decomposed"
    SUBAGENT_DISPATCHED = "subagent_dispatched"
    SUBAGENT_COMPLETED = "subagent_completed"

    # 进度与日志
    PROGRESS_UPDATED = "progress_updated"
    # Token 级流式输出：模型 reasoning/explanation 文本 chunk
    TOKEN_STREAMED = "token_streamed"
    LOG = "log"
    ERROR = "error"


# 事件分类：便于消费端按类别过滤
EVENT_CATEGORIES: dict[str, frozenset[EventType]] = {
    "run": frozenset(
        {
            EventType.RUN_STARTED,
            EventType.RUN_COMPLETED,
            EventType.RUN_FAILED,
            EventType.RUN_CANCELLED,
        }
    ),
    "agent": frozenset(
        {
            EventType.AGENT_STATE_CHANGED,
            EventType.AGENT_DECISION,
        }
    ),
    "tool": frozenset(
        {
            EventType.TOOL_CALLED,
            EventType.TOOL_RESULT,
        }
    ),
    "orchestration": frozenset(
        {
            EventType.TASK_DECOMPOSED,
            EventType.SUBAGENT_DISPATCHED,
            EventType.SUBAGENT_COMPLETED,
        }
    ),
    "progress": frozenset({EventType.PROGRESS_UPDATED, EventType.TOKEN_STREAMED}),
    "diagnostic": frozenset({EventType.LOG, EventType.ERROR}),
}


# 终态事件类型：发布后视为运行结束
TERMINAL_EVENT_TYPES: frozenset[EventType] = frozenset(
    {EventType.RUN_COMPLETED, EventType.RUN_FAILED, EventType.RUN_CANCELLED}
)


@dataclass
class Event:
    """统一事件数据结构。

    对应 spec "Run ID、统一事件流、载荷"：
    - 每个事件携带 run_id 与 session_id，贯穿一次调度
    - event_type 取自 EventType 枚举，由代码解释
    - payload 为结构化 dict，可序列化
    - sequence 在同一 run_id 内单调递增

    属性说明：
    - event_id: 事件唯一标识（UUID）
    - run_id: 运行实例标识（同一次调度的所有事件共享）
    - session_id: 会话身份
    - event_type: 事件类型
    - sequence: 序列号（同 run_id 内单调递增）
    - timestamp: 时间戳（ISO 8601 UTC）
    - payload: 事件载荷
    """

    event_id: str
    run_id: str
    session_id: str
    event_type: EventType
    sequence: int
    timestamp: str
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict，便于持久化与传输。"""
        return {
            "event_id": self.event_id,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "event_type": self.event_type.value,
            "sequence": self.sequence,
            "timestamp": self.timestamp,
            "payload": dict(self.payload),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Event":
        """从 dict 构造，便于从持久化存储恢复。"""
        return cls(
            event_id=str(data["event_id"]),
            run_id=str(data["run_id"]),
            session_id=str(data["session_id"]),
            event_type=EventType(str(data["event_type"])),
            sequence=int(data["sequence"]),
            timestamp=str(data["timestamp"]),
            payload=dict(data.get("payload") or {}),
        )

    @property
    def is_terminal(self) -> bool:
        """是否为终态事件。"""
        return self.event_type in TERMINAL_EVENT_TYPES

    @property
    def category(self) -> str:
        """返回事件所属分类（用于过滤）。

        每个事件类型只属于一个分类。
        """
        for category, types in EVENT_CATEGORIES.items():
            if self.event_type in types:
                return category
        return "unknown"


@dataclass
class RunContext:
    """运行上下文：封装一次调度的身份信息与序列号生成器。

    对应 spec "Run ID 贯穿一次调度的所有事件"：
    - 一次 CLI 调用或一次调度器执行对应一个 RunContext
    - RunContext 提供 run_id、session_id 与序列号生成
    - 所有事件通过 RunContext 创建，保证身份一致

    属性说明：
    - run_id: 运行实例标识
    - session_id: 会话身份
    - started_at: 运行开始时间（ISO 8601 UTC）
    - _sequence: 内部序列号计数器
    """

    run_id: str
    session_id: str
    started_at: str = ""
    _sequence: int = field(default=0, repr=False)

    def __post_init__(self) -> None:
        """填充默认开始时间。"""
        if not self.started_at:
            self.started_at = datetime.now(timezone.utc).isoformat()

    @classmethod
    def new_run(cls, session_id: str, *, run_id: str | None = None) -> "RunContext":
        """工厂方法：创建新的运行上下文。

        Args:
            session_id: 会话身份。
            run_id: 可选运行实例标识，未提供时自动生成 UUID。

        Returns:
            新建的 RunContext。
        """
        return cls(
            run_id=run_id or uuid4().hex,
            session_id=session_id,
        )

    def next_sequence(self) -> int:
        """生成下一个事件序列号（同 run_id 内单调递增）。"""
        self._sequence += 1
        return self._sequence

    def make_event(
        self,
        event_type: EventType,
        *,
        payload: dict[str, Any] | None = None,
    ) -> Event:
        """创建属于本运行上下文的事件。

        Args:
            event_type: 事件类型。
            payload: 事件载荷。

        Returns:
            新建的 Event。
        """
        return Event(
            event_id=uuid4().hex,
            run_id=self.run_id,
            session_id=self.session_id,
            event_type=event_type,
            sequence=self.next_sequence(),
            timestamp=datetime.now(timezone.utc).isoformat(),
            payload=dict(payload) if payload else {},
        )

    def summary(self) -> dict[str, Any]:
        """返回运行上下文摘要。"""
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "started_at": self.started_at,
            "events_generated": self._sequence,
        }
