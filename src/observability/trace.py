"""执行轨迹（Trace）数据结构与记录器。

对应 spec SubTask 16.1：实现完整执行轨迹记录（模型调用、工具调用、环境变化）。

设计依据：
- Trace 是过程的完整记录：每个事件 + 上下文快照组成一条 TraceEntry
- Trace 由 EventBus 派生：TraceRecorder 订阅 EventBus，把事件持久化为 Trace
- Trace 独立于事件流：EventBus 是实时流，Trace 是持久化快照
- Trace 支持回放：通过 TraceReplayer 还原执行过程
- TraceStore 管理多个 Trace：按 run_id / session_id / 时间范围查询

数据模型：
- TraceEntry: 单条条目（event_id + event + context_snapshot + recorded_at）
- Trace: 一次运行的完整轨迹（run_id + entries + 起止时间 + 状态）
- TraceRecorder: 订阅 EventBus，把事件追加到 Trace
- TraceStore: 多个 Trace 的存储与查询
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from src.events.bus import EventBus
from src.events.types import Event, EventType, TERMINAL_EVENT_TYPES


# ============================================================
# TraceEntry：单条轨迹条目
# ============================================================


@dataclass
class TraceEntry:
    """单条轨迹条目。

    由事件 + 上下文快照组成，用于回放与归因。

    属性说明：
    - event_id: 关联的事件 ID（与 Event.event_id 一致）
    - event: 完整事件对象
    - context_snapshot: 上下文快照（如当前步数、预算剩余、契约状态）
    - recorded_at: 记录时间（ISO 8601 UTC）
    - sequence: 在 Trace 中的序号（从 1 开始）
    """

    event_id: str
    event: Event
    context_snapshot: dict[str, Any] = field(default_factory=dict)
    recorded_at: str = ""
    sequence: int = 0

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "event_id": self.event_id,
            "event": self.event.to_dict(),
            "context_snapshot": dict(self.context_snapshot),
            "recorded_at": self.recorded_at,
            "sequence": self.sequence,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TraceEntry":
        """从 dict 构造。"""
        return cls(
            event_id=str(data["event_id"]),
            event=Event.from_dict(data["event"]),
            context_snapshot=dict(data.get("context_snapshot") or {}),
            recorded_at=str(data.get("recorded_at", "")),
            sequence=int(data.get("sequence", 0)),
        )


# ============================================================
# TraceStatus：轨迹状态
# ============================================================


from enum import Enum


class TraceStatus(Enum):
    """轨迹状态。

    - RECORDING: 正在记录（运行中）
    - COMPLETED: 正常结束（发布过 RUN_COMPLETED）
    - FAILED: 异常结束（发布过 RUN_FAILED）
    - CANCELLED: 被取消（发布过 RUN_CANCELLED）
    """

    RECORDING = "recording"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


# 终态事件到 TraceStatus 的映射
_TERMINAL_STATUS_MAP: dict[EventType, TraceStatus] = {
    EventType.RUN_COMPLETED: TraceStatus.COMPLETED,
    EventType.RUN_FAILED: TraceStatus.FAILED,
    EventType.RUN_CANCELLED: TraceStatus.CANCELLED,
}


# ============================================================
# Trace：一次运行的完整轨迹
# ============================================================


@dataclass
class Trace:
    """一次运行的完整轨迹。

    对应一次 run_id 的所有事件条目，按发布顺序排列。

    属性说明：
    - run_id: 运行实例标识
    - session_id: 会话身份
    - entries: 轨迹条目列表（按发布顺序）
    - started_at: 开始时间
    - ended_at: 结束时间（终态事件时填充）
    - status: 轨迹状态
    - metadata: 附加元数据（如 loom 版本、配置摘要）
    """

    run_id: str
    session_id: str
    entries: list[TraceEntry] = field(default_factory=list)
    started_at: str = ""
    ended_at: str = ""
    status: TraceStatus = TraceStatus.RECORDING
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """填充默认开始时间。"""
        if not self.started_at:
            self.started_at = datetime.now(timezone.utc).isoformat()

    # ------------------------------------------------------------
    # 条目管理
    # ------------------------------------------------------------

    def append(
        self,
        event: Event,
        *,
        context_snapshot: dict[str, Any] | None = None,
    ) -> TraceEntry:
        """追加一条事件到轨迹。

        终态事件会更新 status 与 ended_at。

        Args:
            event: 待记录的事件。
            context_snapshot: 上下文快照。

        Returns:
            新建的 TraceEntry。
        """
        sequence = len(self.entries) + 1
        entry = TraceEntry(
            event_id=event.event_id,
            event=event,
            context_snapshot=dict(context_snapshot) if context_snapshot else {},
            recorded_at=datetime.now(timezone.utc).isoformat(),
            sequence=sequence,
        )
        self.entries.append(entry)

        # 终态事件更新状态
        if event.event_type in _TERMINAL_STATUS_MAP:
            self.status = _TERMINAL_STATUS_MAP[event.event_type]
            self.ended_at = entry.recorded_at

        return entry

    # ------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------

    @property
    def entry_count(self) -> int:
        """返回条目数。"""
        return len(self.entries)

    @property
    def is_terminal(self) -> bool:
        """是否已结束（非 RECORDING 状态）。"""
        return self.status is not TraceStatus.RECORDING

    def get_entry(self, event_id: str) -> TraceEntry | None:
        """按 event_id 查找条目。"""
        for entry in self.entries:
            if entry.event_id == event_id:
                return entry
        return None

    def get_entry_at(self, sequence: int) -> TraceEntry | None:
        """按序号查找条目（从 1 开始）。"""
        if 1 <= sequence <= len(self.entries):
            return self.entries[sequence - 1]
        return None

    def get_entries_by_type(self, event_type: EventType) -> list[TraceEntry]:
        """按事件类型筛选条目。"""
        return [e for e in self.entries if e.event.event_type is event_type]

    def get_entries_by_category(self, category: str) -> list[TraceEntry]:
        """按事件分类筛选条目。"""
        return [e for e in self.entries if e.event.category == category]

    def first_entry(self) -> TraceEntry | None:
        """返回首条条目。"""
        return self.entries[0] if self.entries else None

    def last_entry(self) -> TraceEntry | None:
        """返回末条条目。"""
        return self.entries[-1] if self.entries else None

    def terminal_entry(self) -> TraceEntry | None:
        """返回终态事件条目（无则 None）。"""
        if not self.is_terminal:
            return None
        for entry in reversed(self.entries):
            if entry.event.event_type in TERMINAL_EVENT_TYPES:
                return entry
        return None

    # ------------------------------------------------------------
    # 统计
    # ------------------------------------------------------------

    def duration_seconds(self) -> float:
        """返回轨迹时长（秒）。

        基于首末条目的 recorded_at 计算。
        """
        if len(self.entries) < 2:
            return 0.0
        first = self.entries[0]
        last = self.entries[-1]
        try:
            t1 = datetime.fromisoformat(first.recorded_at)
            t2 = datetime.fromisoformat(last.recorded_at)
            return (t2 - t1).total_seconds()
        except (ValueError, TypeError):
            return 0.0

    def event_type_counts(self) -> dict[str, int]:
        """按事件类型统计条目数。"""
        counts: dict[str, int] = {}
        for entry in self.entries:
            key = entry.event.event_type.value
            counts[key] = counts.get(key, 0) + 1
        return counts

    def summary(self) -> dict[str, Any]:
        """返回轨迹摘要。"""
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "entry_count": self.entry_count,
            "status": self.status.value,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_seconds": self.duration_seconds(),
            "event_type_counts": self.event_type_counts(),
        }

    # ------------------------------------------------------------
    # 序列化
    # ------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "entries": [e.to_dict() for e in self.entries],
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "status": self.status.value,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Trace":
        """从 dict 构造。"""
        return cls(
            run_id=str(data["run_id"]),
            session_id=str(data["session_id"]),
            entries=[TraceEntry.from_dict(e) for e in (data.get("entries") or [])],
            started_at=str(data.get("started_at", "")),
            ended_at=str(data.get("ended_at", "")),
            status=TraceStatus(data.get("status", "recording")),
            metadata=dict(data.get("metadata") or {}),
        )


# ============================================================
# TraceRecorder：订阅 EventBus 持久化 Trace
# ============================================================


class TraceRecorder:
    """轨迹记录器：订阅 EventBus，把事件持久化为 Trace。

    工作流程：
    1. subscribe() 注册到 EventBus
    2. 收到事件时，按 run_id 路由到对应 Trace
    3. 新 run_id 自动创建 Trace
    4. 终态事件标记 Trace 结束
    5. unsubscribe() 注销订阅

    使用示例：
        bus = EventBus()
        recorder = TraceRecorder(bus)
        recorder.subscribe()

        # 主流程发布事件
        ctx = RunContext.new_run(session_id="s-001")
        bus.publish(ctx.make_event(EventType.RUN_STARTED))

        # 获取轨迹
        trace = recorder.get_trace(ctx.run_id)
    """

    def __init__(
        self,
        bus: EventBus,
        *,
        context_provider: "Callable[[], dict[str, Any]] | None" = None,
    ) -> None:
        """初始化轨迹记录器。

        Args:
            bus: 事件总线。
            context_provider: 上下文快照提供者，每次记录条目时调用。
                None 时上下文快照为空。
        """
        from typing import Callable

        self._bus = bus
        self._traces: dict[str, Trace] = {}
        self._context_provider: Callable[[], dict[str, Any]] | None = context_provider
        self._unsubscribe: Callable[[], None] | None = None

    # ------------------------------------------------------------
    # 订阅生命周期
    # ------------------------------------------------------------

    def subscribe(self) -> None:
        """订阅事件总线。

        幂等：重复调用安全。
        """
        if self._unsubscribe is not None:
            return
        self._unsubscribe = self._bus.subscribe(self._on_event)

    def unsubscribe(self) -> None:
        """注销订阅。"""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    # ------------------------------------------------------------
    # 事件处理
    # ------------------------------------------------------------

    def _on_event(self, event: Event) -> None:
        """事件处理：路由到对应 Trace。"""
        trace = self._get_or_create_trace(event)
        snapshot = self._capture_context()
        trace.append(event, context_snapshot=snapshot)

    def _get_or_create_trace(self, event: Event) -> Trace:
        """获取或创建对应 run_id 的 Trace。"""
        trace = self._traces.get(event.run_id)
        if trace is None:
            trace = Trace(run_id=event.run_id, session_id=event.session_id)
            self._traces[event.run_id] = trace
        return trace

    def _capture_context(self) -> dict[str, Any]:
        """捕获上下文快照。"""
        if self._context_provider is None:
            return {}
        try:
            return dict(self._context_provider())
        except Exception:
            return {}

    # ------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------

    @property
    def bus(self) -> EventBus:
        """返回关联的事件总线。"""
        return self._bus

    @property
    def trace_count(self) -> int:
        """返回已记录的 Trace 数量。"""
        return len(self._traces)

    def get_trace(self, run_id: str) -> Trace | None:
        """按 run_id 获取 Trace。"""
        return self._traces.get(run_id)

    def get_traces_by_session(self, session_id: str) -> list[Trace]:
        """按 session_id 获取所有 Trace。"""
        return [t for t in self._traces.values() if t.session_id == session_id]

    def list_traces(self) -> list[Trace]:
        """返回所有 Trace。"""
        return list(self._traces.values())

    def list_run_ids(self) -> list[str]:
        """返回所有 run_id。"""
        return list(self._traces.keys())

    def get_completed_traces(self) -> list[Trace]:
        """返回所有已结束的 Trace。"""
        return [t for t in self._traces.values() if t.is_terminal]

    def get_active_traces(self) -> list[Trace]:
        """返回所有正在记录的 Trace。"""
        return [t for t in self._traces.values() if not t.is_terminal]

    # ------------------------------------------------------------
    # 清理
    # ------------------------------------------------------------

    def clear(self) -> None:
        """清空所有 Trace（不影响订阅状态）。"""
        self._traces.clear()


# ============================================================
# TraceStore：多 Trace 存储与查询
# ============================================================


class TraceStore:
    """Trace 持久化存储与查询。

    与 TraceRecorder 的区别：
    - TraceRecorder 在线订阅 EventBus，实时记录
    - TraceStore 离线存储与查询，可加载外部 Trace

    使用示例：
        store = TraceStore()
        store.save(trace)
        loaded = store.load(run_id)
        recent = store.list_recent(limit=10)
    """

    def __init__(self) -> None:
        """初始化 Trace 存储。"""
        self._traces: dict[str, Trace] = {}

    def save(self, trace: Trace) -> None:
        """保存 Trace（覆盖同 run_id）。"""
        self._traces[trace.run_id] = trace

    def load(self, run_id: str) -> Trace | None:
        """按 run_id 加载 Trace。"""
        return self._traces.get(run_id)

    def delete(self, run_id: str) -> bool:
        """删除 Trace，返回是否删除成功。"""
        if run_id in self._traces:
            del self._traces[run_id]
            return True
        return False

    def list_all(self) -> list[Trace]:
        """返回所有 Trace。"""
        return list(self._traces.values())

    def list_by_session(self, session_id: str) -> list[Trace]:
        """按 session_id 列出 Trace。"""
        return [t for t in self._traces.values() if t.session_id == session_id]

    def list_recent(self, limit: int = 10) -> list[Trace]:
        """返回最近的 N 个 Trace（按 started_at 降序）。"""
        sorted_traces = sorted(
            self._traces.values(),
            key=lambda t: t.started_at,
            reverse=True,
        )
        return sorted_traces[:limit]

    def list_by_status(self, status: TraceStatus) -> list[Trace]:
        """按状态列出 Trace。"""
        return [t for t in self._traces.values() if t.status is status]

    def count(self) -> int:
        """返回 Trace 总数。"""
        return len(self._traces)

    def clear(self) -> None:
        """清空所有 Trace。"""
        self._traces.clear()
