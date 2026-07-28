"""事件总线测试用例。

覆盖 src/events/bus.py 的主要功能：
- subscribe / unsubscribe / consumer_count / clear_subscribers
- publish / publish_many（顺序、终态标记）
- 消费端异常隔离
- 历史查询（by run / session / type / category / terminal）
- is_run_terminated
- 统计与清理（count / count_by_type / summary / clear_history）
"""

from __future__ import annotations

from src.events.bus import EventBus
from src.events.types import (
    Event,
    EventType,
    RunContext,
)


# ============================================================
# 订阅管理测试
# ============================================================


def test_bus_subscribe_increments_count() -> None:
    """subscribe 应增加 consumer_count。"""
    bus = EventBus()
    assert bus.consumer_count == 0

    bus.subscribe(lambda e: None)
    assert bus.consumer_count == 1

    bus.subscribe(lambda e: None)
    assert bus.consumer_count == 2


def test_bus_unsubscribe_removes_consumer() -> None:
    """unsubscribe 应移除订阅。"""
    bus = EventBus()
    unsubscribe = bus.subscribe(lambda e: None)
    assert bus.consumer_count == 1

    unsubscribe()
    assert bus.consumer_count == 0


def test_bus_unsubscribe_idempotent() -> None:
    """重复 unsubscribe 应安全无异常。"""
    bus = EventBus()
    unsubscribe = bus.subscribe(lambda e: None)
    unsubscribe()
    unsubscribe()  # 重复调用不应抛异常


def test_bus_clear_subscribers() -> None:
    """clear_subscribers 应清空所有订阅。"""
    bus = EventBus()
    bus.subscribe(lambda e: None)
    bus.subscribe(lambda e: None)

    bus.clear_subscribers()
    assert bus.consumer_count == 0


# ============================================================
# 发布与通知测试
# ============================================================


def _make_event(
    event_type: EventType = EventType.LOG,
    *,
    run_id: str = "run-001",
    session_id: str = "s-001",
    sequence: int = 1,
) -> Event:
    """构造测试用事件。"""
    return Event(
        event_id=f"evt-{sequence}",
        run_id=run_id,
        session_id=session_id,
        event_type=event_type,
        sequence=sequence,
        timestamp="2026-07-04T00:00:00+00:00",
    )


def test_bus_publish_notifies_consumers() -> None:
    """publish 应通知所有订阅者。"""
    bus = EventBus()
    received: list[Event] = []
    bus.subscribe(lambda e: received.append(e))

    event = _make_event()
    bus.publish(event)

    assert len(received) == 1
    assert received[0] is event


def test_bus_publish_multiple_consumers() -> None:
    """publish 应通知多个订阅者，顺序与订阅顺序一致。"""
    bus = EventBus()
    order: list[str] = []
    bus.subscribe(lambda e: order.append("first"))
    bus.subscribe(lambda e: order.append("second"))
    bus.subscribe(lambda e: order.append("third"))

    bus.publish(_make_event())

    assert order == ["first", "second", "third"]


def test_bus_publish_appends_history() -> None:
    """publish 应把事件追加到历史。"""
    bus = EventBus()
    e1 = _make_event(EventType.RUN_STARTED, sequence=1)
    e2 = _make_event(EventType.LOG, sequence=2)
    e3 = _make_event(EventType.RUN_COMPLETED, sequence=3)

    bus.publish(e1)
    bus.publish(e2)
    bus.publish(e3)

    assert bus.history == [e1, e2, e3]
    assert bus.count() == 3


def test_bus_publish_many() -> None:
    """publish_many 应按顺序发布多个事件。"""
    bus = EventBus()
    received: list[Event] = []
    bus.subscribe(lambda e: received.append(e))

    events = [
        _make_event(EventType.RUN_STARTED, sequence=1),
        _make_event(EventType.LOG, sequence=2),
        _make_event(EventType.RUN_COMPLETED, sequence=3),
    ]
    bus.publish_many(events)

    assert received == events
    assert bus.history == events


def test_bus_consumer_exception_isolated() -> None:
    """消费端异常不应影响其他消费端与历史记录。"""
    bus = EventBus()
    received: list[Event] = []

    def bad_consumer(_event: Event) -> None:
        raise RuntimeError("消费端故障")

    bus.subscribe(bad_consumer)
    bus.subscribe(lambda e: received.append(e))

    event = _make_event()
    bus.publish(event)  # 不应抛异常

    # 第二个消费端应正常收到事件
    assert len(received) == 1
    # 历史也应正常记录
    assert bus.count() == 1


def test_bus_publish_terminal_marks_run_terminated() -> None:
    """发布终态事件应标记 run 结束。"""
    bus = EventBus()
    assert not bus.is_run_terminated("run-001")

    bus.publish(_make_event(EventType.RUN_STARTED, run_id="run-001", sequence=1))
    assert not bus.is_run_terminated("run-001")

    bus.publish(_make_event(EventType.RUN_COMPLETED, run_id="run-001", sequence=2))
    assert bus.is_run_terminated("run-001")


def test_bus_publish_different_runs_terminated_independently() -> None:
    """不同 run 的终态标记应独立。"""
    bus = EventBus()
    bus.publish(_make_event(EventType.RUN_COMPLETED, run_id="run-001", sequence=1))
    bus.publish(_make_event(EventType.RUN_STARTED, run_id="run-002", sequence=1))

    assert bus.is_run_terminated("run-001")
    assert not bus.is_run_terminated("run-002")


# ============================================================
# 历史查询测试
# ============================================================


def test_bus_get_events_by_run() -> None:
    """按 run_id 检索事件。"""
    bus = EventBus()
    bus.publish(_make_event(EventType.LOG, run_id="run-001", sequence=1))
    bus.publish(_make_event(EventType.LOG, run_id="run-002", sequence=1))
    bus.publish(_make_event(EventType.LOG, run_id="run-001", sequence=2))

    events = bus.get_events_by_run("run-001")
    assert len(events) == 2
    assert all(e.run_id == "run-001" for e in events)


def test_bus_get_events_by_session() -> None:
    """按 session_id 检索事件。"""
    bus = EventBus()
    bus.publish(_make_event(EventType.LOG, run_id="r1", session_id="s-001", sequence=1))
    bus.publish(_make_event(EventType.LOG, run_id="r2", session_id="s-002", sequence=1))

    events = bus.get_events_by_session("s-001")
    assert len(events) == 1
    assert events[0].session_id == "s-001"


def test_bus_get_events_by_type() -> None:
    """按事件类型检索。"""
    bus = EventBus()
    bus.publish(_make_event(EventType.RUN_STARTED, sequence=1))
    bus.publish(_make_event(EventType.LOG, sequence=2))
    bus.publish(_make_event(EventType.LOG, sequence=3))

    events = bus.get_events_by_type(EventType.LOG)
    assert len(events) == 2
    assert all(e.event_type is EventType.LOG for e in events)


def test_bus_get_events_by_category() -> None:
    """按分类检索事件。"""
    bus = EventBus()
    bus.publish(_make_event(EventType.RUN_STARTED, sequence=1))
    bus.publish(_make_event(EventType.AGENT_DECISION, sequence=2))
    bus.publish(_make_event(EventType.TOOL_CALLED, sequence=3))
    bus.publish(_make_event(EventType.TOOL_RESULT, sequence=4))
    bus.publish(_make_event(EventType.LOG, sequence=5))

    run_events = bus.get_events_by_category("run")
    assert len(run_events) == 1
    assert run_events[0].event_type is EventType.RUN_STARTED

    tool_events = bus.get_events_by_category("tool")
    assert len(tool_events) == 2

    diagnostic_events = bus.get_events_by_category("diagnostic")
    assert len(diagnostic_events) == 1


def test_bus_get_events_by_category_unknown_returns_empty() -> None:
    """未知分类应返回空列表。"""
    bus = EventBus()
    bus.publish(_make_event())

    assert bus.get_events_by_category("unknown") == []


def test_bus_get_terminal_events() -> None:
    """检索指定 run 的终态事件。"""
    bus = EventBus()
    bus.publish(_make_event(EventType.RUN_STARTED, run_id="run-001", sequence=1))
    bus.publish(_make_event(EventType.LOG, run_id="run-001", sequence=2))
    bus.publish(_make_event(EventType.RUN_COMPLETED, run_id="run-001", sequence=3))
    bus.publish(_make_event(EventType.RUN_FAILED, run_id="run-001", sequence=4))

    terminals = bus.get_terminal_events("run-001")
    assert len(terminals) == 2
    assert {t.event_type for t in terminals} == {
        EventType.RUN_COMPLETED,
        EventType.RUN_FAILED,
    }


def test_bus_get_terminal_events_empty() -> None:
    """未结束的 run 应返回空终态列表。"""
    bus = EventBus()
    bus.publish(_make_event(EventType.RUN_STARTED, run_id="run-001", sequence=1))

    assert bus.get_terminal_events("run-001") == []


# ============================================================
# 统计与清理测试
# ============================================================


def test_bus_count() -> None:
    """count 应返回历史事件总数。"""
    bus = EventBus()
    assert bus.count() == 0

    bus.publish(_make_event())
    bus.publish(_make_event())
    assert bus.count() == 2


def test_bus_count_by_type() -> None:
    """count_by_type 应按类型统计。"""
    bus = EventBus()
    bus.publish(_make_event(EventType.RUN_STARTED, sequence=1))
    bus.publish(_make_event(EventType.LOG, sequence=2))
    bus.publish(_make_event(EventType.LOG, sequence=3))

    stats = bus.count_by_type()
    assert stats[EventType.RUN_STARTED] == 1
    assert stats[EventType.LOG] == 2


def test_bus_summary() -> None:
    """summary 应包含统计信息。"""
    bus = EventBus()
    bus.subscribe(lambda e: None)
    bus.publish(_make_event(EventType.RUN_STARTED, run_id="run-001", sequence=1))
    bus.publish(_make_event(EventType.RUN_COMPLETED, run_id="run-001", sequence=2))

    summary = bus.summary()
    assert summary["total_events"] == 2
    assert summary["consumer_count"] == 1
    assert summary["terminated_runs"] == ["run-001"]
    assert summary["by_type"]["run_started"] == 1
    assert summary["by_type"]["run_completed"] == 1


def test_bus_clear_history() -> None:
    """clear_history 应清空历史与终态标记，但保留订阅。"""
    bus = EventBus()
    bus.subscribe(lambda e: None)
    bus.publish(_make_event(EventType.RUN_COMPLETED, run_id="run-001", sequence=1))

    bus.clear_history()

    assert bus.count() == 0
    assert not bus.is_run_terminated("run-001")
    assert bus.consumer_count == 1


def test_bus_history_returns_copy() -> None:
    """history 应返回副本，外部修改不影响内部。"""
    bus = EventBus()
    bus.publish(_make_event())

    history = bus.history
    history.clear()

    assert bus.count() == 1


# ============================================================
# 端到端：RunContext + EventBus 测试
# ============================================================


def test_bus_end_to_end_with_run_context() -> None:
    """端到端：RunContext 创建事件 → EventBus 发布 → 消费端接收。"""
    bus = EventBus()
    received: list[Event] = []
    bus.subscribe(lambda e: received.append(e))

    ctx = RunContext.new_run(session_id="s-001", run_id="run-001")
    bus.publish(ctx.make_event(EventType.RUN_STARTED, payload={"goal": "实现登录"}))
    bus.publish(ctx.make_event(EventType.AGENT_DECISION, payload={"action": "tool_call"}))
    bus.publish(ctx.make_event(EventType.RUN_COMPLETED, payload={"steps": 5}))

    # 消费端应收到 3 个事件
    assert len(received) == 3
    # 序列号应单调递增
    assert [e.sequence for e in received] == [1, 2, 3]
    # 所有事件应携带同一 run_id 与 session_id
    assert all(e.run_id == "run-001" for e in received)
    assert all(e.session_id == "s-001" for e in received)
    # run 应已结束
    assert bus.is_run_terminated("run-001")
