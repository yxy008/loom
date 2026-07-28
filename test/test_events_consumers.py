"""事件消费端测试用例。

覆盖 src/events/consumers.py 的主要功能：
- EventConsumer 协议（runtime_checkable）
- CallbackConsumer：包装 callable
- LogConsumer：写入日志文件
- QueueConsumer：推入 asyncio.Queue
- FilteredConsumer：按类型/分类过滤
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from src.events.consumers import (
    CallbackConsumer,
    EventConsumer,
    FilteredConsumer,
    LogConsumer,
    QueueConsumer,
)
from src.events.types import Event, EventType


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
        event_id=f"evt-{sequence}",
        run_id=run_id,
        session_id=session_id,
        event_type=event_type,
        sequence=sequence,
        timestamp="2026-07-04T00:00:00+00:00",
        payload=payload or {},
    )


# ============================================================
# EventConsumer 协议测试
# ============================================================


def test_callback_consumer_satisfies_protocol() -> None:
    """CallbackConsumer 应满足 EventConsumer 协议。"""
    consumer = CallbackConsumer(lambda e: None)
    assert isinstance(consumer, EventConsumer)


def test_log_consumer_satisfies_protocol() -> None:
    """LogConsumer 应满足 EventConsumer 协议。"""
    consumer = LogConsumer(Path("dummy.log"))
    assert isinstance(consumer, EventConsumer)


# ============================================================
# CallbackConsumer 测试
# ============================================================


def test_callback_consumer_invokes_callback() -> None:
    """CallbackConsumer 应调用内部回调。"""
    received: list[Event] = []
    consumer = CallbackConsumer(lambda e: received.append(e))

    event = _make_event()
    consumer.consume(event)

    assert len(received) == 1
    assert received[0] is event


def test_callback_consumer_callback_property() -> None:
    """callback 属性应返回内部回调。"""
    callback = lambda e: None  # noqa: E731
    consumer = CallbackConsumer(callback)
    assert consumer.callback is callback


# ============================================================
# LogConsumer 测试
# ============================================================


def test_log_consumer_writes_to_file(tmp_path: Path) -> None:
    """LogConsumer 应把事件写入日志文件。"""
    log_path = tmp_path / "events.log"
    consumer = LogConsumer(log_path)

    consumer.consume(_make_event(EventType.RUN_STARTED, sequence=1, payload={"goal": "x"}))
    consumer.consume(_make_event(EventType.RUN_COMPLETED, sequence=2))

    assert log_path.exists()
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert "run_started" in lines[0]
    assert "run_completed" in lines[1]
    assert consumer.written_count == 2


def test_log_consumer_creates_parent_dir(tmp_path: Path) -> None:
    """LogConsumer 应自动创建父目录。"""
    log_path = tmp_path / "runs" / "nested" / "events.log"
    consumer = LogConsumer(log_path)

    consumer.consume(_make_event())

    assert log_path.exists()
    assert log_path.parent.exists()


def test_log_consumer_appends_mode(tmp_path: Path) -> None:
    """LogConsumer 应以追加模式写入，保留之前的内容。"""
    log_path = tmp_path / "events.log"
    log_path.write_text("existing line\n", encoding="utf-8")

    consumer = LogConsumer(log_path)
    consumer.consume(_make_event())

    content = log_path.read_text(encoding="utf-8")
    assert content.startswith("existing line\n")
    assert "run=run-001" in content


def test_log_consumer_format_payload_empty(tmp_path: Path) -> None:
    """空 payload 应格式化为 {}。"""
    log_path = tmp_path / "events.log"
    consumer = LogConsumer(log_path)

    consumer.consume(_make_event(payload={}))

    line = log_path.read_text(encoding="utf-8").strip()
    assert "payload={}" in line


def test_log_consumer_format_payload_with_values(tmp_path: Path) -> None:
    """非空 payload 应格式化为 {k=v, ...}。"""
    log_path = tmp_path / "events.log"
    consumer = LogConsumer(log_path)

    consumer.consume(_make_event(payload={"goal": "实现登录", "steps": 5}))

    line = log_path.read_text(encoding="utf-8").strip()
    assert "goal='实现登录'" in line
    assert "steps=5" in line


def test_log_consumer_utf8_no_garbled(tmp_path: Path) -> None:
    """LogConsumer 应使用 UTF-8 编码，中文不乱码。"""
    log_path = tmp_path / "events.log"
    consumer = LogConsumer(log_path)

    consumer.consume(_make_event(payload={"msg": "实现登录功能"}))

    content = log_path.read_text(encoding="utf-8")
    assert "实现登录功能" in content


def test_log_consumer_log_path_property(tmp_path: Path) -> None:
    """log_path 属性应返回日志文件路径。"""
    log_path = tmp_path / "events.log"
    consumer = LogConsumer(log_path)
    assert consumer.log_path == log_path


# ============================================================
# QueueConsumer 测试
# ============================================================


def test_queue_consumer_pushes_to_queue() -> None:
    """QueueConsumer 应把事件推入队列。"""
    queue: asyncio.Queue[Event] = asyncio.Queue()
    consumer = QueueConsumer(queue)

    event = _make_event()
    consumer.consume(event)

    assert queue.qsize() == 1
    assert queue.get_nowait() is event


def test_queue_consumer_queue_property() -> None:
    """queue 属性应返回内部队列。"""
    queue: asyncio.Queue[Event] = asyncio.Queue()
    consumer = QueueConsumer(queue)
    assert consumer.queue is queue


def test_queue_consumer_drops_when_full() -> None:
    """队列满时 QueueConsumer 应丢弃事件，不抛异常。"""
    queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=1)
    consumer = QueueConsumer(queue)

    consumer.consume(_make_event(sequence=1))
    # 第二个事件应被丢弃，不抛异常
    consumer.consume(_make_event(sequence=2))

    assert queue.qsize() == 1
    assert queue.get_nowait().sequence == 1


# ============================================================
# FilteredConsumer 测试
# ============================================================


def test_filtered_consumer_by_types() -> None:
    """FilteredConsumer 应按类型过滤。"""
    received: list[Event] = []
    inner = CallbackConsumer(lambda e: received.append(e))
    filtered = FilteredConsumer(
        inner,
        types={EventType.AGENT_DECISION, EventType.TOOL_RESULT},
    )

    filtered.consume(_make_event(EventType.RUN_STARTED, sequence=1))
    filtered.consume(_make_event(EventType.AGENT_DECISION, sequence=2))
    filtered.consume(_make_event(EventType.TOOL_CALLED, sequence=3))
    filtered.consume(_make_event(EventType.TOOL_RESULT, sequence=4))

    assert len(received) == 2
    assert {e.sequence for e in received} == {2, 4}


def test_filtered_consumer_by_categories() -> None:
    """FilteredConsumer 应按分类过滤。"""
    received: list[Event] = []
    inner = CallbackConsumer(lambda e: received.append(e))
    filtered = FilteredConsumer(inner, categories={"tool", "diagnostic"})

    filtered.consume(_make_event(EventType.RUN_STARTED, sequence=1))
    filtered.consume(_make_event(EventType.TOOL_CALLED, sequence=2))
    filtered.consume(_make_event(EventType.LOG, sequence=3))
    filtered.consume(_make_event(EventType.TOOL_RESULT, sequence=4))

    assert len(received) == 3
    assert {e.sequence for e in received} == {2, 3, 4}


def test_filtered_consumer_by_both_types_and_categories() -> None:
    """同时按类型和分类过滤：必须同时满足。"""
    received: list[Event] = []
    inner = CallbackConsumer(lambda e: received.append(e))
    # AGENT_DECISION 既在 agent 分类，也在 types 中
    # LOG 在 diagnostic 分类，但不在 types 中 → 被过滤
    filtered = FilteredConsumer(
        inner,
        types={EventType.AGENT_DECISION},
        categories={"agent", "diagnostic"},
    )

    filtered.consume(_make_event(EventType.AGENT_DECISION, sequence=1))  # 通过
    filtered.consume(_make_event(EventType.LOG, sequence=2))             # 类型不符
    filtered.consume(_make_event(EventType.TOOL_CALLED, sequence=3))     # 分类不符

    assert len(received) == 1
    assert received[0].sequence == 1


def test_filtered_consumer_no_filter_passes_all() -> None:
    """未设置过滤条件时应全部通过。"""
    received: list[Event] = []
    inner = CallbackConsumer(lambda e: received.append(e))
    filtered = FilteredConsumer(inner)

    filtered.consume(_make_event(EventType.RUN_STARTED, sequence=1))
    filtered.consume(_make_event(EventType.LOG, sequence=2))

    assert len(received) == 2


def test_filtered_consumer_inner_property() -> None:
    """inner 属性应返回内部消费端。"""
    inner = CallbackConsumer(lambda e: None)
    filtered = FilteredConsumer(inner, types={EventType.LOG})
    assert filtered.inner is inner


def test_filtered_consumer_satisfies_protocol() -> None:
    """FilteredConsumer 应满足 EventConsumer 协议。"""
    filtered = FilteredConsumer(CallbackConsumer(lambda e: None))
    assert isinstance(filtered, EventConsumer)


# ============================================================
# 端到端：EventBus + 多消费端测试
# ============================================================


def test_bus_with_multiple_consumers_end_to_end(tmp_path: Path) -> None:
    """端到端：EventBus 同时通知 LogConsumer、CallbackConsumer、FilteredConsumer。"""
    from src.events.bus import EventBus

    bus = EventBus()

    callback_received: list[Event] = []
    log_path = tmp_path / "events.log"
    log_consumer = LogConsumer(log_path)
    callback_consumer = CallbackConsumer(lambda e: callback_received.append(e))
    filtered_received: list[Event] = []
    filtered_consumer = FilteredConsumer(
        CallbackConsumer(lambda e: filtered_received.append(e)),
        categories={"run"},
    )

    bus.subscribe(log_consumer.consume)
    bus.subscribe(callback_consumer.consume)
    bus.subscribe(filtered_consumer.consume)

    bus.publish(_make_event(EventType.RUN_STARTED, sequence=1))
    bus.publish(_make_event(EventType.LOG, sequence=2))
    bus.publish(_make_event(EventType.RUN_COMPLETED, sequence=3))

    # 所有消费端应正常工作
    assert len(callback_received) == 3
    assert log_consumer.written_count == 3
    # 过滤消费端只收到 run 分类的事件
    assert len(filtered_received) == 2
    assert {e.sequence for e in filtered_received} == {1, 3}
