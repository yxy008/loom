"""事件类型与数据结构测试用例。

覆盖 src/events/types.py 的主要功能：
- EventType 枚举完整性
- EVENT_CATEGORIES 分类覆盖
- TERMINAL_EVENT_TYPES 终态事件
- Event 序列化往返、is_terminal、category
- RunContext.new_run / next_sequence / make_event / summary
"""

from __future__ import annotations

from src.events.types import (
    EVENT_CATEGORIES,
    Event,
    EventType,
    RunContext,
    TERMINAL_EVENT_TYPES,
)


# ============================================================
# EventType 枚举测试
# ============================================================


def test_event_type_values() -> None:
    """EventType 应有 15 个事件类型，且值唯一。"""
    expected = {
        "run_started",
        "run_completed",
        "run_failed",
        "run_cancelled",
        "agent_state_changed",
        "agent_decision",
        "tool_called",
        "tool_result",
        "task_decomposed",
        "subagent_dispatched",
        "subagent_completed",
        "progress_updated",
        "token_streamed",
        "log",
        "error",
    }
    actual = {t.value for t in EventType}
    assert actual == expected


def test_event_type_values_unique() -> None:
    """EventType 的 value 应唯一。"""
    values = [t.value for t in EventType]
    assert len(values) == len(set(values))


# ============================================================
# EVENT_CATEGORIES 测试
# ============================================================


def test_event_categories_covers_all_types() -> None:
    """每个 EventType 应恰好属于一个分类。"""
    all_types = set(EventType)
    categorized: set[EventType] = set()
    for types in EVENT_CATEGORIES.values():
        categorized |= types
    assert categorized == all_types


def test_event_categories_no_overlap() -> None:
    """各分类之间不应有重叠。"""
    seen: set[EventType] = set()
    for category, types in EVENT_CATEGORIES.items():
        for t in types:
            assert t not in seen, f"事件类型 {t} 在多个分类中重复"
            seen.add(t)


def test_event_categories_known_keys() -> None:
    """应有 6 个分类。"""
    assert set(EVENT_CATEGORIES.keys()) == {
        "run",
        "agent",
        "tool",
        "orchestration",
        "progress",
        "diagnostic",
    }


# ============================================================
# TERMINAL_EVENT_TYPES 测试
# ============================================================


def test_terminal_event_types() -> None:
    """终态事件应为 RUN_COMPLETED / RUN_FAILED / RUN_CANCELLED。"""
    assert TERMINAL_EVENT_TYPES == frozenset(
        {EventType.RUN_COMPLETED, EventType.RUN_FAILED, EventType.RUN_CANCELLED}
    )


# ============================================================
# Event 测试
# ============================================================


def _make_event(
    *,
    event_type: EventType = EventType.LOG,
    run_id: str = "run-001",
    session_id: str = "s-001",
    sequence: int = 1,
    payload: dict | None = None,
) -> Event:
    """构造测试用事件。"""
    return Event(
        event_id="evt-001",
        run_id=run_id,
        session_id=session_id,
        event_type=event_type,
        sequence=sequence,
        timestamp="2026-07-04T00:00:00+00:00",
        payload=payload or {},
    )


def test_event_to_dict() -> None:
    """to_dict 应包含所有字段。"""
    event = _make_event(
        event_type=EventType.TOOL_CALLED,
        payload={"tool_name": "shell", "args": {"cmd": "ls"}},
    )
    data = event.to_dict()

    assert data["event_id"] == "evt-001"
    assert data["run_id"] == "run-001"
    assert data["session_id"] == "s-001"
    assert data["event_type"] == "tool_called"
    assert data["sequence"] == 1
    assert data["timestamp"] == "2026-07-04T00:00:00+00:00"
    assert data["payload"] == {"tool_name": "shell", "args": {"cmd": "ls"}}


def test_event_from_dict() -> None:
    """from_dict 应正确还原事件。"""
    data = {
        "event_id": "evt-002",
        "run_id": "run-002",
        "session_id": "s-002",
        "event_type": "run_completed",
        "sequence": 5,
        "timestamp": "2026-07-04T01:00:00+00:00",
        "payload": {"steps": 10},
    }
    event = Event.from_dict(data)

    assert event.event_id == "evt-002"
    assert event.run_id == "run-002"
    assert event.session_id == "s-002"
    assert event.event_type is EventType.RUN_COMPLETED
    assert event.sequence == 5
    assert event.payload == {"steps": 10}


def test_event_roundtrip() -> None:
    """事件应支持往返。"""
    original = _make_event(
        event_type=EventType.AGENT_DECISION,
        payload={"action_kind": "tool_call", "tool_name": "grep"},
    )
    restored = Event.from_dict(original.to_dict())

    assert restored.event_id == original.event_id
    assert restored.run_id == original.run_id
    assert restored.event_type is original.event_type
    assert restored.sequence == original.sequence
    assert restored.payload == original.payload


def test_event_is_terminal() -> None:
    """终态事件的 is_terminal 应为 True。"""
    assert _make_event(event_type=EventType.RUN_COMPLETED).is_terminal
    assert _make_event(event_type=EventType.RUN_FAILED).is_terminal
    assert _make_event(event_type=EventType.RUN_CANCELLED).is_terminal
    assert not _make_event(event_type=EventType.RUN_STARTED).is_terminal
    assert not _make_event(event_type=EventType.LOG).is_terminal


def test_event_category() -> None:
    """事件应返回正确的分类。"""
    assert _make_event(event_type=EventType.RUN_STARTED).category == "run"
    assert _make_event(event_type=EventType.AGENT_DECISION).category == "agent"
    assert _make_event(event_type=EventType.TOOL_RESULT).category == "tool"
    assert (
        _make_event(event_type=EventType.TASK_DECOMPOSED).category
        == "orchestration"
    )
    assert _make_event(event_type=EventType.PROGRESS_UPDATED).category == "progress"
    assert _make_event(event_type=EventType.ERROR).category == "diagnostic"


def test_event_payload_default_empty() -> None:
    """未提供 payload 时应为空 dict。"""
    event = _make_event()
    assert event.payload == {}


# ============================================================
# RunContext 测试
# ============================================================


def test_run_context_new_run_generates_run_id() -> None:
    """new_run 未提供 run_id 时应自动生成。"""
    ctx = RunContext.new_run(session_id="s-001")
    assert ctx.run_id != ""
    assert ctx.session_id == "s-001"
    assert ctx.started_at != ""


def test_run_context_new_run_with_explicit_run_id() -> None:
    """new_run 显式提供 run_id 时应使用。"""
    ctx = RunContext.new_run(session_id="s-001", run_id="run-custom")
    assert ctx.run_id == "run-custom"


def test_run_context_next_sequence_monotonic() -> None:
    """next_sequence 应单调递增。"""
    ctx = RunContext.new_run(session_id="s-001")
    assert ctx.next_sequence() == 1
    assert ctx.next_sequence() == 2
    assert ctx.next_sequence() == 3


def test_run_context_make_event_identity() -> None:
    """make_event 应携带 run_id 与 session_id。"""
    ctx = RunContext.new_run(session_id="s-001", run_id="run-001")
    event = ctx.make_event(EventType.RUN_STARTED, payload={"goal": "实现登录"})

    assert event.run_id == "run-001"
    assert event.session_id == "s-001"
    assert event.event_type is EventType.RUN_STARTED
    assert event.payload == {"goal": "实现登录"}
    assert event.event_id != ""


def test_run_context_make_event_sequence_increments() -> None:
    """make_event 应递增序列号。"""
    ctx = RunContext.new_run(session_id="s-001", run_id="run-001")
    e1 = ctx.make_event(EventType.RUN_STARTED)
    e2 = ctx.make_event(EventType.LOG)
    e3 = ctx.make_event(EventType.RUN_COMPLETED)

    assert e1.sequence == 1
    assert e2.sequence == 2
    assert e3.sequence == 3


def test_run_context_make_event_payload_default_empty() -> None:
    """make_event 未提供 payload 时应为空 dict。"""
    ctx = RunContext.new_run(session_id="s-001")
    event = ctx.make_event(EventType.LOG)
    assert event.payload == {}


def test_run_context_make_event_payload_copied() -> None:
    """make_event 应深拷贝 payload，避免外部修改影响事件。"""
    ctx = RunContext.new_run(session_id="s-001")
    payload = {"key": "value"}
    event = ctx.make_event(EventType.LOG, payload=payload)
    payload["key"] = "modified"

    assert event.payload == {"key": "value"}


def test_run_context_summary() -> None:
    """summary 应返回运行上下文摘要。"""
    ctx = RunContext.new_run(session_id="s-001", run_id="run-001")
    ctx.make_event(EventType.RUN_STARTED)
    ctx.make_event(EventType.LOG)

    summary = ctx.summary()
    assert summary["run_id"] == "run-001"
    assert summary["session_id"] == "s-001"
    assert summary["events_generated"] == 2


def test_run_context_started_at_filled() -> None:
    """未提供 started_at 时应填充。"""
    ctx = RunContext(run_id="r", session_id="s")
    assert ctx.started_at != ""


def test_run_context_unique_run_ids() -> None:
    """多次 new_run 应生成不同的 run_id。"""
    ctx1 = RunContext.new_run(session_id="s-001")
    ctx2 = RunContext.new_run(session_id="s-001")
    assert ctx1.run_id != ctx2.run_id
