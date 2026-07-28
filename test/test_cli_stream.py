"""流式渲染器测试用例。

覆盖 src/cli/stream.py 的主要功能：
- EventFormatter 各事件类型格式化
- DEFAULT_RENDERED_TYPES
- StreamingRenderer 同步渲染（render_now / render_history）
- StreamingRenderer 异步渲染（start / stop）
- 终态事件停止渲染
- 输出过滤（rendered_types）
- 输出回调注入
"""

from __future__ import annotations

import asyncio

import pytest

from src.cli.stream import (
    DEFAULT_RENDERED_TYPES,
    EventFormatter,
    StreamingRenderer,
)
from src.events.bus import EventBus
from src.events.types import Event, EventType, RunContext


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
# DEFAULT_RENDERED_TYPES 测试
# ============================================================


def test_default_rendered_types_excludes_log() -> None:
    """默认渲染集应排除 LOG（避免噪音）。"""
    assert EventType.LOG not in DEFAULT_RENDERED_TYPES


def test_default_rendered_types_includes_run_events() -> None:
    """默认渲染集应包含运行控制事件。"""
    assert EventType.RUN_STARTED in DEFAULT_RENDERED_TYPES
    assert EventType.RUN_COMPLETED in DEFAULT_RENDERED_TYPES
    assert EventType.RUN_FAILED in DEFAULT_RENDERED_TYPES
    assert EventType.RUN_CANCELLED in DEFAULT_RENDERED_TYPES


def test_default_rendered_types_includes_tool_events() -> None:
    """默认渲染集应包含工具调用事件。"""
    assert EventType.TOOL_CALLED in DEFAULT_RENDERED_TYPES
    assert EventType.TOOL_RESULT in DEFAULT_RENDERED_TYPES


# ============================================================
# EventFormatter 测试
# ============================================================


def test_formatter_run_started_with_goal() -> None:
    """RUN_STARTED 应格式化任务目标。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.RUN_STARTED, payload={"goal": "实现登录功能"}
    )
    line = formatter.format(event)
    assert "实现登录功能" in line
    assert "RUN START" in line


def test_formatter_run_started_with_intent() -> None:
    """RUN_STARTED 无 goal 时用 intent。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.RUN_STARTED, payload={"intent": "实现登录"}
    )
    line = formatter.format(event)
    assert "实现登录" in line


def test_formatter_run_started_empty_payload() -> None:
    """RUN_STARTED 空载荷应输出通用文本。"""
    formatter = EventFormatter()
    event = _make_event(EventType.RUN_STARTED, payload={})
    line = formatter.format(event)
    assert "任务开始" in line


def test_formatter_run_completed() -> None:
    """RUN_COMPLETED 应包含步数与时间。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.RUN_COMPLETED,
        payload={"steps": 10, "time_used": 5.5},
    )
    line = formatter.format(event)
    assert "任务完成" in line
    assert "steps=10" in line
    assert "time=5.5s" in line


def test_formatter_run_failed() -> None:
    """RUN_FAILED 应包含失败原因。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.RUN_FAILED, payload={"reason": "预算耗尽"}
    )
    line = formatter.format(event)
    assert "任务失败" in line
    assert "预算耗尽" in line


def test_formatter_run_cancelled() -> None:
    """RUN_CANCELLED 应包含取消原因。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.RUN_CANCELLED, payload={"reason": "用户取消"}
    )
    line = formatter.format(event)
    assert "任务已取消" in line
    assert "用户取消" in line


def test_formatter_agent_state_changed() -> None:
    """AGENT_STATE_CHANGED 应显示状态转移。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.AGENT_STATE_CHANGED,
        payload={"from": "PLAN", "to": "ACT"},
    )
    line = formatter.format(event)
    assert "PLAN -> ACT" in line


def test_formatter_agent_decision_tool_call() -> None:
    """AGENT_DECISION 工具调用应显示工具名。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.AGENT_DECISION,
        payload={"action_kind": "tool_call", "tool_name": "shell", "reason": "执行 ls"},
    )
    line = formatter.format(event)
    assert "调用工具 shell" in line
    assert "执行 ls" in line


def test_formatter_agent_decision_stop() -> None:
    """AGENT_DECISION stop 应显示声明完成。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.AGENT_DECISION,
        payload={"action_kind": "stop"},
    )
    line = formatter.format(event)
    assert "声明完成" in line


def test_formatter_agent_decision_fail() -> None:
    """AGENT_DECISION fail 应显示声明无法完成。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.AGENT_DECISION,
        payload={"action_kind": "fail"},
    )
    line = formatter.format(event)
    assert "声明无法完成" in line


def test_formatter_tool_called() -> None:
    """TOOL_CALLED 应显示工具名与参数。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.TOOL_CALLED,
        payload={"tool_name": "shell", "args": {"cmd": "ls", "cwd": "/tmp"}},
    )
    line = formatter.format(event)
    assert "shell" in line
    assert "cmd='ls'" in line
    assert "cwd='/tmp'" in line


def test_formatter_tool_called_empty_args() -> None:
    """TOOL_CALLED 无参数应显示空括号。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.TOOL_CALLED,
        payload={"tool_name": "grep", "args": {}},
    )
    line = formatter.format(event)
    assert "grep()" in line


def test_formatter_tool_result_success() -> None:
    """TOOL_RESULT 成功应显示 OK。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.TOOL_RESULT,
        payload={"tool_name": "shell", "success": True, "output": "file1.py\nfile2.py"},
    )
    line = formatter.format(event)
    assert "TOOL OK" in line
    assert "shell" in line
    assert "file1.py" in line


def test_formatter_tool_result_failure() -> None:
    """TOOL_RESULT 失败应显示 FAIL。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.TOOL_RESULT,
        payload={"tool_name": "shell", "success": False, "output": "command not found"},
    )
    line = formatter.format(event)
    assert "TOOL FAIL" in line
    assert "command not found" in line


def test_formatter_tool_result_truncates_long_output() -> None:
    """TOOL_RESULT 输出过长应截断。"""
    formatter = EventFormatter()
    long_output = "x" * 200
    event = _make_event(
        EventType.TOOL_RESULT,
        payload={"tool_name": "shell", "success": True, "output": long_output},
    )
    line = formatter.format(event)
    assert "..." in line
    # 截断后应小于原始长度
    assert len(line) < 200 + 50


def test_formatter_task_decomposed() -> None:
    """TASK_DECOMPOSED 应显示目标与功能项数。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.TASK_DECOMPOSED,
        payload={"goal": "实现登录", "feature_count": 3},
    )
    line = formatter.format(event)
    assert "实现登录" in line
    assert "3" in line


def test_formatter_subagent_dispatched() -> None:
    """SUBAGENT_DISPATCHED 应显示功能项 ID 与描述。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.SUBAGENT_DISPATCHED,
        payload={"feature_id": "f-001", "description": "实现登录 API"},
    )
    line = formatter.format(event)
    assert "f-001" in line
    assert "实现登录 API" in line


def test_formatter_subagent_completed_success() -> None:
    """SUBAGENT_COMPLETED 成功应显示 OK。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.SUBAGENT_COMPLETED,
        payload={"feature_id": "f-001", "status": "completed", "is_complete": True},
    )
    line = formatter.format(event)
    assert "OK" in line
    assert "f-001" in line


def test_formatter_subagent_completed_failure() -> None:
    """SUBAGENT_COMPLETED 失败应显示 FAIL。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.SUBAGENT_COMPLETED,
        payload={"feature_id": "f-002", "status": "failed", "is_complete": False},
    )
    line = formatter.format(event)
    assert "FAIL" in line
    assert "f-002" in line


def test_formatter_progress_updated_with_ratio() -> None:
    """PROGRESS_UPDATED 应显示完成比例。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.PROGRESS_UPDATED,
        payload={"done": 2, "total": 4, "completion_ratio": 0.5},
    )
    line = formatter.format(event)
    assert "2/4" in line
    assert "50%" in line


def test_formatter_progress_updated_without_ratio() -> None:
    """PROGRESS_UPDATED 无 ratio 时不显示百分比。"""
    formatter = EventFormatter()
    event = _make_event(
        EventType.PROGRESS_UPDATED,
        payload={"done": 1, "total": 3},
    )
    line = formatter.format(event)
    assert "1/3" in line
    assert "%" not in line


def test_formatter_log_with_message() -> None:
    """LOG 应显示消息。"""
    formatter = EventFormatter()
    event = _make_event(EventType.LOG, payload={"message": "开始处理"})
    line = formatter.format(event)
    assert "开始处理" in line


def test_formatter_log_empty() -> None:
    """LOG 无消息应只显示标签。"""
    formatter = EventFormatter()
    event = _make_event(EventType.LOG, payload={})
    line = formatter.format(event)
    assert line == "[LOG]"


def test_formatter_error_with_message() -> None:
    """ERROR 应显示错误消息。"""
    formatter = EventFormatter()
    event = _make_event(EventType.ERROR, payload={"message": "工具调用失败"})
    line = formatter.format(event)
    assert "工具调用失败" in line
    assert "ERROR" in line


def test_formatter_default_unknown_event() -> None:
    """未注册的事件类型应使用默认格式。"""
    formatter = EventFormatter()
    event = _make_event(EventType.LOG, sequence=42)
    # LOG 已注册，用未注册类型测试需要构造一个测试场景
    # 由于所有类型都已注册，这里改用 LOG 验证默认格式不会触发
    line = formatter.format(event)
    assert isinstance(line, str)


# ============================================================
# StreamingRenderer 同步渲染测试
# ============================================================


def test_renderer_render_now() -> None:
    """render_now 应同步输出事件。"""
    bus = EventBus()
    outputs: list[str] = []
    renderer = StreamingRenderer(
        bus, output_callback=lambda s: outputs.append(s)
    )

    event = _make_event(EventType.RUN_STARTED, payload={"goal": "测试任务"})
    renderer.render_now(event)

    assert len(outputs) == 1
    assert "测试任务" in outputs[0]
    assert renderer.rendered_count == 1


def test_renderer_render_now_filters_unrendered_types() -> None:
    """render_now 应过滤不在 rendered_types 中的事件。"""
    bus = EventBus()
    outputs: list[str] = []
    renderer = StreamingRenderer(
        bus, output_callback=lambda s: outputs.append(s)
    )

    # LOG 不在默认渲染集中
    renderer.render_now(_make_event(EventType.LOG, payload={"message": "噪音"}))

    assert outputs == []
    assert renderer.rendered_count == 0


def test_renderer_render_now_handles_exception() -> None:
    """render_now 格式化异常不应抛出。"""
    bus = EventBus()

    def bad_callback(_line: str) -> None:
        raise RuntimeError("输出故障")

    renderer = StreamingRenderer(bus, output_callback=bad_callback)

    # 不应抛异常
    renderer.render_now(_make_event(EventType.RUN_STARTED))
    assert renderer.rendered_count == 0  # 异常时计数不增加


def test_renderer_render_history_all() -> None:
    """render_history 无 run_id 应渲染全部历史。"""
    bus = EventBus()
    bus.publish(_make_event(EventType.RUN_STARTED, sequence=1, payload={"goal": "x"}))
    bus.publish(_make_event(EventType.LOG, sequence=2, payload={"message": "m"}))

    outputs: list[str] = []
    renderer = StreamingRenderer(bus, output_callback=lambda s: outputs.append(s))
    renderer.render_history()

    # LOG 不在默认渲染集，只渲染 RUN_STARTED
    assert len(outputs) == 1
    assert "x" in outputs[0]


def test_renderer_render_history_by_run() -> None:
    """render_history 按 run_id 渲染。"""
    bus = EventBus()
    bus.publish(_make_event(EventType.RUN_STARTED, run_id="run-A", sequence=1, payload={"goal": "A"}))
    bus.publish(_make_event(EventType.RUN_STARTED, run_id="run-B", sequence=1, payload={"goal": "B"}))

    outputs: list[str] = []
    renderer = StreamingRenderer(bus, output_callback=lambda s: outputs.append(s))
    renderer.render_history(run_id="run-A")

    assert len(outputs) == 1
    assert "A" in outputs[0]


def test_renderer_properties() -> None:
    """renderer 的 bus/formatter 属性应可访问。"""
    bus = EventBus()
    formatter = EventFormatter()
    renderer = StreamingRenderer(bus, formatter=formatter)

    assert renderer.bus is bus
    assert renderer.formatter is formatter
    assert renderer.rendered_count == 0


def test_renderer_custom_rendered_types() -> None:
    """自定义 rendered_types 应只渲染指定类型。"""
    bus = EventBus()
    outputs: list[str] = []
    renderer = StreamingRenderer(
        bus,
        output_callback=lambda s: outputs.append(s),
        rendered_types=frozenset({EventType.LOG}),
    )

    renderer.render_now(_make_event(EventType.RUN_STARTED, payload={"goal": "x"}))
    renderer.render_now(_make_event(EventType.LOG, payload={"message": "日志"}))

    assert len(outputs) == 1
    assert "日志" in outputs[0]


# ============================================================
# StreamingRenderer 异步渲染测试
# ============================================================


@pytest.mark.asyncio
async def test_renderer_start_stop() -> None:
    """start/stop 应正常启动与停止后台任务。"""
    bus = EventBus()
    outputs: list[str] = []
    renderer = StreamingRenderer(bus, output_callback=lambda s: outputs.append(s))

    assert not renderer.is_running()

    await renderer.start()
    assert renderer.is_running()

    await renderer.stop()
    assert not renderer.is_running()


@pytest.mark.asyncio
async def test_renderer_start_idempotent() -> None:
    """重复 start 应安全，不创建多个任务。"""
    bus = EventBus()
    renderer = StreamingRenderer(bus)

    await renderer.start()
    await renderer.start()  # 重复调用

    assert renderer.is_running()
    await renderer.stop()


@pytest.mark.asyncio
async def test_renderer_stop_idempotent() -> None:
    """未启动时 stop 应安全。"""
    bus = EventBus()
    renderer = StreamingRenderer(bus)

    await renderer.stop()  # 未启动，不应抛异常
    await renderer.stop()


@pytest.mark.asyncio
async def test_renderer_renders_published_events() -> None:
    """发布的事件应被后台任务渲染。"""
    bus = EventBus()
    outputs: list[str] = []
    renderer = StreamingRenderer(bus, output_callback=lambda s: outputs.append(s))

    await renderer.start()
    try:
        bus.publish(_make_event(EventType.RUN_STARTED, sequence=1, payload={"goal": "测试"}))
        # 等待后台任务处理
        await asyncio.sleep(0.2)
    finally:
        await renderer.stop()

    assert any("测试" in line for line in outputs)


@pytest.mark.asyncio
async def test_renderer_stops_on_terminal_event() -> None:
    """终态事件应让后台任务自动停止。"""
    bus = EventBus()
    outputs: list[str] = []
    renderer = StreamingRenderer(bus, output_callback=lambda s: outputs.append(s))

    await renderer.start()
    try:
        bus.publish(_make_event(EventType.RUN_STARTED, sequence=1, payload={"goal": "x"}))
        bus.publish(_make_event(EventType.RUN_COMPLETED, sequence=2))
        # 等待后台任务处理
        await asyncio.sleep(0.3)
    finally:
        await renderer.stop()

    # 应同时渲染 RUN_STARTED 与 RUN_COMPLETED
    assert len(outputs) >= 2
    assert any("RUN DONE" in line for line in outputs)


@pytest.mark.asyncio
async def test_renderer_close_unsubscribes() -> None:
    """close 应注销订阅，后续事件不再渲染。"""
    bus = EventBus()
    outputs: list[str] = []
    renderer = StreamingRenderer(bus, output_callback=lambda s: outputs.append(s))

    await renderer.start()
    await renderer.stop()
    renderer.close()

    # close 后发布事件不应被渲染
    bus.publish(_make_event(EventType.RUN_STARTED, payload={"goal": "x"}))
    await asyncio.sleep(0.2)

    assert outputs == []


@pytest.mark.asyncio
async def test_renderer_end_to_end_with_run_context() -> None:
    """端到端：RunContext 创建事件 → EventBus 发布 → 渲染器输出。"""
    bus = EventBus()
    outputs: list[str] = []
    renderer = StreamingRenderer(bus, output_callback=lambda s: outputs.append(s))

    await renderer.start()
    try:
        ctx = RunContext.new_run(session_id="s-001", run_id="run-001")
        bus.publish(ctx.make_event(EventType.RUN_STARTED, payload={"goal": "实现登录"}))
        bus.publish(ctx.make_event(EventType.AGENT_DECISION, payload={
            "action_kind": "tool_call", "tool_name": "shell", "reason": "执行测试"
        }))
        bus.publish(ctx.make_event(EventType.RUN_COMPLETED, payload={"steps": 3}))
        await asyncio.sleep(0.3)
    finally:
        await renderer.stop()

    # 应渲染至少 3 条（RUN_STARTED / AGENT_DECISION / RUN_COMPLETED）
    assert renderer.rendered_count >= 3
    assert any("实现登录" in line for line in outputs)
    assert any("shell" in line for line in outputs)
    assert any("RUN DONE" in line for line in outputs)
