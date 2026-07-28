"""过程回放测试用例。

覆盖 src/observability/replay.py 的主要功能：
- TraceReplayer 基本属性（position / total / is_finished）
- replay / replay_from / replay_to / replay_range / replay_step
- replay_by_type / replay_by_category / replay_terminating
- seek_to_event / seek_to_sequence
- current_entry / next_entry / previous_entry
- reset
"""

from __future__ import annotations

from src.events.types import Event, EventType
from src.observability.replay import TraceReplayer
from src.observability.trace import Trace


# ============================================================
# 辅助函数
# ============================================================


def _make_event(
    event_type: EventType,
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


def _build_trace() -> Trace:
    """构造含 5 条目的事件轨迹。"""
    trace = Trace(run_id="run-001", session_id="s-001")
    trace.append(_make_event(EventType.RUN_STARTED, sequence=1))
    trace.append(_make_event(EventType.AGENT_DECISION, sequence=2))
    trace.append(_make_event(EventType.TOOL_CALLED, sequence=3))
    trace.append(_make_event(EventType.TOOL_RESULT, sequence=4))
    trace.append(_make_event(EventType.RUN_COMPLETED, sequence=5))
    return trace


# ============================================================
# 基本属性测试
# ============================================================


def test_replayer_initial_state() -> None:
    """初始 position 应为 0，is_finished 为 False。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    assert replayer.trace is trace
    assert replayer.position == 0
    assert replayer.total == 5
    assert not replayer.is_finished


def test_replayer_empty_trace() -> None:
    """空 Trace 的回放器。"""
    trace = Trace(run_id="r", session_id="s")
    replayer = TraceReplayer(trace)

    assert replayer.total == 0
    assert replayer.is_finished
    assert replayer.current_entry() is None


def test_replayer_reset() -> None:
    """reset 应回到起点。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)
    replayer.replay(lambda e: None)

    assert replayer.position == 5
    replayer.reset()
    assert replayer.position == 0


# ============================================================
# 回放测试
# ============================================================


def test_replayer_replay_all() -> None:
    """replay 应从头回放所有条目。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    sequences: list[int] = []
    count = replayer.replay(lambda e: sequences.append(e.sequence))

    assert count == 5
    assert sequences == [1, 2, 3, 4, 5]
    assert replayer.position == 5
    assert replayer.is_finished


def test_replayer_replay_from() -> None:
    """replay_from 从指定序号回放。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    sequences: list[int] = []
    count = replayer.replay_from(3, lambda e: sequences.append(e.sequence))

    assert count == 3
    assert sequences == [3, 4, 5]


def test_replayer_replay_from_below_one() -> None:
    """replay_from 序号小于 1 应从 1 开始。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    count = replayer.replay_from(0, lambda e: None)
    assert count == 5


def test_replayer_replay_to() -> None:
    """replay_to 回放到指定序号。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    sequences: list[int] = []
    count = replayer.replay_to(3, lambda e: sequences.append(e.sequence))

    assert count == 3
    assert sequences == [1, 2, 3]


def test_replayer_replay_to_beyond_end() -> None:
    """replay_to 超过总数应回放到末尾。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    count = replayer.replay_to(99, lambda e: None)
    assert count == 5


def test_replayer_replay_range() -> None:
    """replay_range 回放指定范围。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    sequences: list[int] = []
    count = replayer.replay_range(2, 4, lambda e: sequences.append(e.sequence))

    assert count == 3
    assert sequences == [2, 3, 4]


def test_replayer_replay_range_invalid() -> None:
    """replay_range start > end 应返回 0。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    count = replayer.replay_range(4, 2, lambda e: None)
    assert count == 0


def test_replayer_replay_step() -> None:
    """replay_step 逐条回放。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    sequences: list[int] = []
    while replayer.replay_step(lambda e: sequences.append(e.sequence)):
        pass

    assert sequences == [1, 2, 3, 4, 5]
    assert replayer.is_finished


def test_replayer_replay_step_at_end() -> None:
    """replay_step 在末尾应返回 False。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)
    replayer.replay(lambda e: None)

    assert replayer.replay_step(lambda e: None) is False


# ============================================================
# 过滤回放测试
# ============================================================


def test_replayer_replay_by_type() -> None:
    """按事件类型回放。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    sequences: list[int] = []
    count = replayer.replay_by_type(
        EventType.TOOL_CALLED,
        lambda e: sequences.append(e.sequence),
    )

    assert count == 1
    assert sequences == [3]


def test_replayer_replay_by_category() -> None:
    """按分类回放。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    sequences: list[int] = []
    count = replayer.replay_by_category("tool", lambda e: sequences.append(e.sequence))

    assert count == 2
    assert sequences == [3, 4]


def test_replayer_replay_terminating() -> None:
    """只回放终态事件。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    sequences: list[int] = []
    count = replayer.replay_terminating(lambda e: sequences.append(e.sequence))

    assert count == 1
    assert sequences == [5]


# ============================================================
# 跳转测试
# ============================================================


def test_replayer_seek_to_event() -> None:
    """跳转到指定 event_id。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    # 跳到第 3 条
    assert replayer.seek_to_event("evt-3") is True
    assert replayer.position == 2  # 0-based 索引

    # 下一个待回放的应是第 3 条
    entry = replayer.current_entry()
    assert entry is not None
    assert entry.sequence == 3


def test_replayer_seek_to_event_not_found() -> None:
    """跳转到不存在的 event_id 应返回 False。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    assert replayer.seek_to_event("nonexistent") is False
    assert replayer.position == 0


def test_replayer_seek_to_sequence() -> None:
    """跳转到指定序号。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    assert replayer.seek_to_sequence(4) is True
    assert replayer.position == 3

    entry = replayer.current_entry()
    assert entry is not None
    assert entry.sequence == 4


def test_replayer_seek_to_sequence_out_of_range() -> None:
    """越界序号应返回 False。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    assert replayer.seek_to_sequence(0) is False
    assert replayer.seek_to_sequence(99) is False


# ============================================================
# 当前/下一个/上一个条目测试
# ============================================================


def test_replayer_current_entry() -> None:
    """current_entry 返回当前位置。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    entry = replayer.current_entry()
    assert entry is not None
    assert entry.sequence == 1


def test_replayer_current_entry_at_end() -> None:
    """末尾时 current_entry 为 None。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)
    replayer.replay(lambda e: None)

    assert replayer.current_entry() is None


def test_replayer_next_entry_same_as_current() -> None:
    """next_entry 应与 current_entry 相同（不推进）。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    assert replayer.next_entry() is replayer.current_entry()


def test_replayer_previous_entry() -> None:
    """previous_entry 返回上一个已回放条目。"""
    trace = _build_trace()
    replayer = TraceReplayer(trace)

    # 初始无上一个
    assert replayer.previous_entry() is None

    # 回放一条后
    replayer.replay_step(lambda e: None)
    prev = replayer.previous_entry()
    assert prev is not None
    assert prev.sequence == 1


# ============================================================
# 端到端测试
# ============================================================


def test_replayer_end_to_end_with_event_bus() -> None:
    """端到端：EventBus → TraceRecorder → Trace → TraceReplayer。"""
    from src.events.bus import EventBus
    from src.events.types import RunContext
    from src.observability.trace import TraceRecorder

    bus = EventBus()
    recorder = TraceRecorder(bus)
    recorder.subscribe()

    ctx = RunContext.new_run(session_id="s-001", run_id="run-001")
    bus.publish(ctx.make_event(EventType.RUN_STARTED, payload={"goal": "实现登录"}))
    bus.publish(ctx.make_event(EventType.AGENT_DECISION, payload={
        "action_kind": "tool_call", "tool_name": "shell"
    }))
    bus.publish(ctx.make_event(EventType.TOOL_CALLED, payload={"tool_name": "shell"}))
    bus.publish(ctx.make_event(EventType.TOOL_RESULT, payload={"success": True}))
    bus.publish(ctx.make_event(EventType.RUN_COMPLETED, payload={"steps": 2}))

    trace = recorder.get_trace("run-001")
    assert trace is not None
    assert trace.entry_count == 5

    # 回放所有条目
    replayer = TraceReplayer(trace)
    types: list[EventType] = []
    replayer.replay(lambda e: types.append(e.event.event_type))

    assert types == [
        EventType.RUN_STARTED,
        EventType.AGENT_DECISION,
        EventType.TOOL_CALLED,
        EventType.TOOL_RESULT,
        EventType.RUN_COMPLETED,
    ]

    # 只回放工具相关
    replayer.reset()
    tool_seqs: list[int] = []
    replayer.replay_by_category("tool", lambda e: tool_seqs.append(e.sequence))
    assert tool_seqs == [3, 4]
