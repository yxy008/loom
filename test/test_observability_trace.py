"""Trace 数据结构与记录器测试用例。

覆盖 src/observability/trace.py 的主要功能：
- TraceEntry 序列化往返
- TraceStatus 枚举与终态映射
- Trace 追加条目、终态更新、查询、统计、序列化
- TraceRecorder 订阅 EventBus、自动创建 Trace、上下文快照
- TraceStore 保存/加载/查询/清理
"""

from __future__ import annotations

from src.events.bus import EventBus
from src.events.types import Event, EventType, RunContext
from src.observability.trace import (
    Trace,
    TraceEntry,
    TraceRecorder,
    TraceStatus,
    TraceStore,
)


# ============================================================
# 辅助函数
# ============================================================


def _make_event(
    event_type: EventType = EventType.LOG,
    *,
    run_id: str = "run-001",
    session_id: str = "s-001",
    sequence: int = 1,
    payload: dict | None = None,
) -> Event:
    """构造测试用事件。"""
    return Event(
        event_id=f"evt-{run_id}-{sequence}",
        run_id=run_id,
        session_id=session_id,
        event_type=event_type,
        sequence=sequence,
        timestamp="2026-07-04T00:00:00+00:00",
        payload=payload or {},
    )


# ============================================================
# TraceEntry 测试
# ============================================================


def test_trace_entry_defaults() -> None:
    """TraceEntry 默认状态。"""
    event = _make_event()
    entry = TraceEntry(event_id=event.event_id, event=event)

    assert entry.event_id == event.event_id
    assert entry.event is event
    assert entry.context_snapshot == {}
    assert entry.recorded_at == ""
    assert entry.sequence == 0


def test_trace_entry_to_dict() -> None:
    """TraceEntry 序列化。"""
    event = _make_event(EventType.RUN_STARTED, payload={"goal": "x"})
    entry = TraceEntry(
        event_id=event.event_id,
        event=event,
        context_snapshot={"steps": 5},
        recorded_at="2026-07-04T00:00:00+00:00",
        sequence=3,
    )

    data = entry.to_dict()
    assert data["event_id"] == event.event_id
    assert data["event"]["event_type"] == "run_started"
    assert data["context_snapshot"] == {"steps": 5}
    assert data["sequence"] == 3


def test_trace_entry_roundtrip() -> None:
    """TraceEntry 往返。"""
    event = _make_event(EventType.TOOL_RESULT, payload={"success": True})
    original = TraceEntry(
        event_id=event.event_id,
        event=event,
        context_snapshot={"exit_code": 0},
        recorded_at="2026-07-04T00:00:00+00:00",
        sequence=7,
    )

    restored = TraceEntry.from_dict(original.to_dict())
    assert restored.event_id == original.event_id
    assert restored.event.event_type is EventType.TOOL_RESULT
    assert restored.context_snapshot == {"exit_code": 0}
    assert restored.sequence == 7


# ============================================================
# TraceStatus 测试
# ============================================================


def test_trace_status_values() -> None:
    """TraceStatus 应有 4 个状态。"""
    assert TraceStatus.RECORDING.value == "recording"
    assert TraceStatus.COMPLETED.value == "completed"
    assert TraceStatus.FAILED.value == "failed"
    assert TraceStatus.CANCELLED.value == "cancelled"


# ============================================================
# Trace 测试
# ============================================================


def test_trace_defaults() -> None:
    """Trace 默认状态应为 RECORDING。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    assert trace.entry_count == 0
    assert trace.status is TraceStatus.RECORDING
    assert not trace.is_terminal
    assert trace.started_at != ""
    assert trace.ended_at == ""


def test_trace_append_increments_sequence() -> None:
    """append 应递增序号。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    e1 = trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    e2 = trace.append(_make_event(EventType.LOG, sequence=2))
    e3 = trace.append(_make_event(EventType.RUN_COMPLETED, sequence=3))

    assert e1.sequence == 1
    assert e2.sequence == 2
    assert e3.sequence == 3
    assert trace.entry_count == 3


def test_trace_append_terminal_updates_status() -> None:
    """终态事件应更新 status 与 ended_at。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    assert trace.status is TraceStatus.RECORDING
    assert trace.ended_at == ""

    trace.append(_make_event(EventType.RUN_COMPLETED, sequence=2))

    assert trace.status is TraceStatus.COMPLETED
    assert trace.ended_at != ""
    assert trace.is_terminal


def test_trace_append_failed_status() -> None:
    """RUN_FAILED 应标记为 FAILED。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_FAILED, sequence=1))
    assert trace.status is TraceStatus.FAILED


def test_trace_append_cancelled_status() -> None:
    """RUN_CANCELLED 应标记为 CANCELLED。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_CANCELLED, sequence=1))
    assert trace.status is TraceStatus.CANCELLED


def test_trace_get_entry_by_event_id() -> None:
    """按 event_id 查找条目。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    e1 = trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    e2 = trace.append(_make_event(EventType.LOG, sequence=2))

    found = trace.get_entry(e1.event_id)
    assert found is e1
    assert trace.get_entry("nonexistent") is None


def test_trace_get_entry_at_sequence() -> None:
    """按序号查找条目。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    e2 = trace.append(_make_event(EventType.LOG, sequence=2))

    assert trace.get_entry_at(2) is e2
    assert trace.get_entry_at(0) is None  # 越界
    assert trace.get_entry_at(99) is None  # 越界


def test_trace_get_entries_by_type() -> None:
    """按事件类型筛选条目。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    trace.append(_make_event(EventType.LOG, sequence=2))
    trace.append(_make_event(EventType.LOG, sequence=3))

    log_entries = trace.get_entries_by_type(EventType.LOG)
    assert len(log_entries) == 2


def test_trace_get_entries_by_category() -> None:
    """按分类筛选条目。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    trace.append(_make_event(EventType.TOOL_CALLED, sequence=2))
    trace.append(_make_event(EventType.TOOL_RESULT, sequence=3))

    tool_entries = trace.get_entries_by_category("tool")
    assert len(tool_entries) == 2


def test_trace_first_last_entry() -> None:
    """首末条目。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    assert trace.first_entry() is None
    assert trace.last_entry() is None

    e1 = trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    e2 = trace.append(_make_event(EventType.LOG, sequence=2))

    assert trace.first_entry() is e1
    assert trace.last_entry() is e2


def test_trace_terminal_entry() -> None:
    """终态条目查询。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    assert trace.terminal_entry() is None

    e_term = trace.append(_make_event(EventType.RUN_COMPLETED, sequence=2))
    assert trace.terminal_entry() is e_term


def test_trace_terminal_entry_none_when_recording() -> None:
    """未结束时 terminal_entry 应为 None。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    assert trace.terminal_entry() is None


def test_trace_event_type_counts() -> None:
    """事件类型统计。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    trace.append(_make_event(EventType.LOG, sequence=2))
    trace.append(_make_event(EventType.LOG, sequence=3))

    counts = trace.event_type_counts()
    assert counts["run_started"] == 1
    assert counts["log"] == 2


def test_trace_summary() -> None:
    """轨迹摘要。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    trace.append(_make_event(EventType.RUN_COMPLETED, sequence=2))

    summary = trace.summary()
    assert summary["run_id"] == "run-001"
    assert summary["session_id"] == "s-001"
    assert summary["entry_count"] == 2
    assert summary["status"] == "completed"
    assert "started_at" in summary
    assert "ended_at" in summary


def test_trace_roundtrip() -> None:
    """Trace 往返序列化。"""
    trace = Trace(run_id="run-001", session_id="s-001", metadata={"version": "1.0"})
    trace.append(_make_event(EventType.RUN_STARTED, sequence=1, payload={"goal": "x"}))
    trace.append(_make_event(EventType.RUN_COMPLETED, sequence=2))

    restored = Trace.from_dict(trace.to_dict())
    assert restored.run_id == "run-001"
    assert restored.session_id == "s-001"
    assert restored.entry_count == 2
    assert restored.status is TraceStatus.COMPLETED
    assert restored.metadata == {"version": "1.0"}


# ============================================================
# TraceRecorder 测试
# ============================================================


def test_recorder_subscribe_unsubscribe() -> None:
    """subscribe/unsubscribe 应正确管理订阅。"""
    bus = EventBus()
    recorder = TraceRecorder(bus)

    recorder.subscribe()
    assert bus.consumer_count == 1

    recorder.unsubscribe()
    assert bus.consumer_count == 0


def test_recorder_subscribe_idempotent() -> None:
    """重复 subscribe 应安全。"""
    bus = EventBus()
    recorder = TraceRecorder(bus)

    recorder.subscribe()
    recorder.subscribe()  # 重复

    assert bus.consumer_count == 1


def test_recorder_creates_trace_for_new_run() -> None:
    """新 run_id 应自动创建 Trace。"""
    bus = EventBus()
    recorder = TraceRecorder(bus)
    recorder.subscribe()

    ctx = RunContext.new_run(session_id="s-001", run_id="run-001")
    bus.publish(ctx.make_event(EventType.RUN_STARTED, payload={"goal": "x"}))

    trace = recorder.get_trace("run-001")
    assert trace is not None
    assert trace.run_id == "run-001"
    assert trace.session_id == "s-001"
    assert trace.entry_count == 1


def test_recorder_routes_events_by_run_id() -> None:
    """不同 run_id 的事件应路由到不同 Trace。"""
    bus = EventBus()
    recorder = TraceRecorder(bus)
    recorder.subscribe()

    bus.publish(_make_event(EventType.LOG, run_id="run-A", sequence=1))
    bus.publish(_make_event(EventType.LOG, run_id="run-B", sequence=1))
    bus.publish(_make_event(EventType.LOG, run_id="run-A", sequence=2))

    assert recorder.trace_count == 2
    assert recorder.get_trace("run-A").entry_count == 2
    assert recorder.get_trace("run-B").entry_count == 1


def test_recorder_terminal_event_marks_trace_ended() -> None:
    """终态事件应标记 Trace 结束。"""
    bus = EventBus()
    recorder = TraceRecorder(bus)
    recorder.subscribe()

    bus.publish(_make_event(EventType.RUN_STARTED, run_id="run-001", sequence=1))
    bus.publish(_make_event(EventType.RUN_COMPLETED, run_id="run-001", sequence=2))

    trace = recorder.get_trace("run-001")
    assert trace.is_terminal
    assert trace.status is TraceStatus.COMPLETED


def test_recorder_context_provider() -> None:
    """context_provider 应捕获上下文快照。"""
    bus = EventBus()
    counter = {"step": 0}

    def provider() -> dict:
        counter["step"] += 1
        return {"step": counter["step"]}

    recorder = TraceRecorder(bus, context_provider=provider)
    recorder.subscribe()

    bus.publish(_make_event(EventType.LOG, run_id="run-001", sequence=1))
    bus.publish(_make_event(EventType.LOG, run_id="run-001", sequence=2))

    trace = recorder.get_trace("run-001")
    assert trace.entries[0].context_snapshot == {"step": 1}
    assert trace.entries[1].context_snapshot == {"step": 2}


def test_recorder_context_provider_exception_isolated() -> None:
    """context_provider 异常应被捕获，快照为空。"""
    bus = EventBus()

    def bad_provider() -> dict:
        raise RuntimeError("故障")

    recorder = TraceRecorder(bus, context_provider=bad_provider)
    recorder.subscribe()

    bus.publish(_make_event(EventType.LOG, run_id="run-001", sequence=1))

    trace = recorder.get_trace("run-001")
    assert trace.entries[0].context_snapshot == {}


def test_recorder_get_traces_by_session() -> None:
    """按 session_id 查询 Trace。"""
    bus = EventBus()
    recorder = TraceRecorder(bus)
    recorder.subscribe()

    bus.publish(_make_event(EventType.LOG, run_id="r1", session_id="s-001", sequence=1))
    bus.publish(_make_event(EventType.LOG, run_id="r2", session_id="s-002", sequence=1))
    bus.publish(_make_event(EventType.LOG, run_id="r3", session_id="s-001", sequence=1))

    traces = recorder.get_traces_by_session("s-001")
    assert len(traces) == 2
    assert all(t.session_id == "s-001" for t in traces)


def test_recorder_list_run_ids() -> None:
    """列出所有 run_id。"""
    bus = EventBus()
    recorder = TraceRecorder(bus)
    recorder.subscribe()

    bus.publish(_make_event(EventType.LOG, run_id="r1", sequence=1))
    bus.publish(_make_event(EventType.LOG, run_id="r2", sequence=1))

    run_ids = set(recorder.list_run_ids())
    assert run_ids == {"r1", "r2"}


def test_recorder_get_completed_and_active() -> None:
    """已完成与正在记录的 Trace。"""
    bus = EventBus()
    recorder = TraceRecorder(bus)
    recorder.subscribe()

    bus.publish(_make_event(EventType.LOG, run_id="r1", sequence=1))
    bus.publish(_make_event(EventType.RUN_COMPLETED, run_id="r1", sequence=2))
    bus.publish(_make_event(EventType.LOG, run_id="r2", sequence=1))

    completed = recorder.get_completed_traces()
    active = recorder.get_active_traces()
    assert len(completed) == 1
    assert len(active) == 1
    assert completed[0].run_id == "r1"
    assert active[0].run_id == "r2"


def test_recorder_clear() -> None:
    """clear 应清空所有 Trace。"""
    bus = EventBus()
    recorder = TraceRecorder(bus)
    recorder.subscribe()

    bus.publish(_make_event(EventType.LOG, run_id="r1", sequence=1))
    assert recorder.trace_count == 1

    recorder.clear()
    assert recorder.trace_count == 0


# ============================================================
# TraceStore 测试
# ============================================================


def test_store_save_and_load() -> None:
    """save/load Trace。"""
    store = TraceStore()
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_STARTED, sequence=1))

    store.save(trace)

    loaded = store.load("run-001")
    assert loaded is not None
    assert loaded.run_id == "run-001"
    assert loaded.entry_count == 1


def test_store_load_nonexistent() -> None:
    """加载不存在的 Trace 应返回 None。"""
    store = TraceStore()
    assert store.load("nonexistent") is None


def test_store_delete() -> None:
    """delete 应删除 Trace。"""
    store = TraceStore()
    trace = Trace(run_id="run-001", session_id="s-001")
    store.save(trace)

    assert store.delete("run-001") is True
    assert store.load("run-001") is None
    assert store.delete("run-001") is False  # 重复删除


def test_store_list_all() -> None:
    """list_all 返回所有 Trace。"""
    store = TraceStore()
    store.save(Trace(run_id="r1", session_id="s-001"))
    store.save(Trace(run_id="r2", session_id="s-001"))

    all_traces = store.list_all()
    assert len(all_traces) == 2


def test_store_list_by_session() -> None:
    """按 session_id 列出 Trace。"""
    store = TraceStore()
    store.save(Trace(run_id="r1", session_id="s-001"))
    store.save(Trace(run_id="r2", session_id="s-002"))
    store.save(Trace(run_id="r3", session_id="s-001"))

    traces = store.list_by_session("s-001")
    assert len(traces) == 2


def test_store_list_recent() -> None:
    """list_recent 返回最近的 N 个。"""
    store = TraceStore()
    # 按 started_at 降序排列
    store.save(Trace(run_id="r1", session_id="s", started_at="2026-01-01T00:00:00+00:00"))
    store.save(Trace(run_id="r2", session_id="s", started_at="2026-01-03T00:00:00+00:00"))
    store.save(Trace(run_id="r3", session_id="s", started_at="2026-01-02T00:00:00+00:00"))

    recent = store.list_recent(limit=2)
    assert len(recent) == 2
    assert recent[0].run_id == "r2"  # 最新
    assert recent[1].run_id == "r3"


def test_store_list_by_status() -> None:
    """按状态列出 Trace。"""
    store = TraceStore()
    t1 = Trace(run_id="r1", session_id="s")
    t1.append(_make_event(EventType.RUN_COMPLETED, run_id="r1", sequence=1))
    store.save(t1)

    t2 = Trace(run_id="r2", session_id="s")
    t2.append(_make_event(EventType.LOG, run_id="r2", sequence=1))
    store.save(t2)

    completed = store.list_by_status(TraceStatus.COMPLETED)
    recording = store.list_by_status(TraceStatus.RECORDING)
    assert len(completed) == 1
    assert len(recording) == 1


def test_store_count_and_clear() -> None:
    """count 与 clear。"""
    store = TraceStore()
    store.save(Trace(run_id="r1", session_id="s"))
    store.save(Trace(run_id="r2", session_id="s"))

    assert store.count() == 2
    store.clear()
    assert store.count() == 0
