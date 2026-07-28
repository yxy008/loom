"""CLIApp 交互式命令行测试用例。

覆盖 src/cli/app.py 的主要功能：
- RunResult 数据结构与状态标签
- CLICommand / COMMAND_ALIASES
- TaskRunner Protocol（MockTaskRunner 实现）
- CLIApp 命令分发（/exit /quit /cancel /help /status /history）
- CLIApp 任务执行（run_once）
- start_run / finish_run 辅助函数
- 取消信号处理
"""

from __future__ import annotations

import asyncio

import pytest

from src.cli.app import (
    CLIApp,
    CLICommand,
    COMMAND_ALIASES,
    RunResult,
    TaskRunner,
    finish_run,
    start_run,
)
from src.cli.cancel import CancelController, CancelRequested
from src.contract.builder import ContractBuilder
from src.events.bus import EventBus
from src.events.types import Event, EventType, RunContext
from src.session.types import Session


# ============================================================
# 辅助：MockTaskRunner
# ============================================================


class MockTaskRunner:
    """可编程的任务运行器 mock。

    支持配置：
    - events_to_publish: 执行时发布的事件列表
    - delay: 执行耗时（秒）
    - check_cancel: 是否在执行中检查取消信号
    - result: 返回的 RunResult
    - raise_cancelled: 是否抛 CancelRequested
    - raise_exception: 是否抛普通异常
    """

    def __init__(
        self,
        *,
        events_to_publish: list[Event] | None = None,
        delay: float = 0.0,
        check_cancel: bool = True,
        result: RunResult | None = None,
        raise_cancelled: bool = False,
        raise_exception: str | None = None,
    ) -> None:
        self._events = events_to_publish or []
        self._delay = delay
        self._check_cancel = check_cancel
        self._result = result
        self._raise_cancelled = raise_cancelled
        self._raise_exception = raise_exception
        self.calls: list[str] = []  # 记录调用

    async def run(
        self,
        user_input: str,
        bus: EventBus,
        cancel: CancelController,
    ) -> RunResult:
        """执行 mock 任务。"""
        self.calls.append(user_input)

        if self._raise_cancelled:
            raise CancelRequested("mock 取消")

        if self._raise_exception is not None:
            raise RuntimeError(self._raise_exception)

        # 发布事件
        for event in self._events:
            if self._check_cancel:
                cancel.check_cancelled()
            bus.publish(event)
            if self._delay > 0:
                await asyncio.sleep(self._delay)

        return self._result or RunResult(
            run_id="run-mock",
            session_id="s-mock",
            is_complete=True,
            summary={"steps": len(self._events)},
        )


# ============================================================
# RunResult 测试
# ============================================================


def test_run_result_defaults() -> None:
    """RunResult 默认状态应为未完成、未取消。"""
    result = RunResult(run_id="r", session_id="s")
    assert not result.is_complete
    assert not result.is_cancelled
    assert not result.is_success
    assert result.failure_reason is None
    assert result.summary == {}


def test_run_result_is_success() -> None:
    """完成且未取消时 is_success 应为 True。"""
    result = RunResult(run_id="r", session_id="s", is_complete=True)
    assert result.is_success


def test_run_result_is_success_false_when_cancelled() -> None:
    """取消时即使 is_complete 也非 success。"""
    result = RunResult(
        run_id="r", session_id="s", is_complete=True, is_cancelled=True
    )
    assert not result.is_success


def test_run_result_status_label_completed() -> None:
    """完成状态标签应为 COMPLETED。"""
    result = RunResult(run_id="r", session_id="s", is_complete=True)
    assert result.status_label() == "COMPLETED"


def test_run_result_status_label_cancelled() -> None:
    """取消状态标签应为 CANCELLED。"""
    result = RunResult(run_id="r", session_id="s", is_cancelled=True)
    assert result.status_label() == "CANCELLED"


def test_run_result_status_label_failed() -> None:
    """失败状态标签应为 FAILED。"""
    result = RunResult(run_id="r", session_id="s", failure_reason="测试失败")
    assert result.status_label() == "FAILED"


# ============================================================
# CLICommand / COMMAND_ALIASES 测试
# ============================================================


def test_cli_command_values() -> None:
    """CLICommand 应有 6 个命令。"""
    assert CLICommand.EXIT.value == "exit"
    assert CLICommand.QUIT.value == "quit"
    assert CLICommand.CANCEL.value == "cancel"
    assert CLICommand.HELP.value == "help"
    assert CLICommand.STATUS.value == "status"
    assert CLICommand.HISTORY.value == "history"


def test_command_aliases_exit() -> None:
    """/exit /quit /q 都应映射到 EXIT/QUIT。"""
    assert COMMAND_ALIASES["/exit"] is CLICommand.EXIT
    assert COMMAND_ALIASES["/quit"] is CLICommand.QUIT
    assert COMMAND_ALIASES["/q"] is CLICommand.QUIT


def test_command_aliases_help() -> None:
    """/help /h /? 都应映射到 HELP。"""
    assert COMMAND_ALIASES["/help"] is CLICommand.HELP
    assert COMMAND_ALIASES["/h"] is CLICommand.HELP
    assert COMMAND_ALIASES["/?"] is CLICommand.HELP


def test_command_aliases_cancel_status_history() -> None:
    """/cancel /status /history 应映射到对应命令。"""
    assert COMMAND_ALIASES["/cancel"] is CLICommand.CANCEL
    assert COMMAND_ALIASES["/status"] is CLICommand.STATUS
    assert COMMAND_ALIASES["/history"] is CLICommand.HISTORY


# ============================================================
# MockTaskRunner 满足 TaskRunner 协议测试
# ============================================================


def test_mock_runner_satisfies_protocol() -> None:
    """MockTaskRunner 应满足 TaskRunner 协议。"""
    runner = MockTaskRunner()
    assert isinstance(runner, TaskRunner)


# ============================================================
# CLIApp 基本属性测试
# ============================================================


def test_cli_app_defaults() -> None:
    """CLIApp 默认应创建 bus/cancel 实例。"""
    runner = MockTaskRunner()
    app = CLIApp(runner=runner)

    assert app.bus is not None
    assert app.cancel is not None
    assert app.last_result is None


def test_cli_app_accepts_injected_bus_cancel() -> None:
    """CLIApp 应接受外部注入的 bus/cancel。"""
    runner = MockTaskRunner()
    bus = EventBus()
    cancel = CancelController()
    app = CLIApp(runner=runner, bus=bus, cancel=cancel)

    assert app.bus is bus
    assert app.cancel is cancel


def test_cli_app_next_session_id_increments() -> None:
    """next_session_id 应单调递增。"""
    runner = MockTaskRunner()
    app = CLIApp(runner=runner, project_id="test")

    sid1 = app.next_session_id()
    sid2 = app.next_session_id()
    sid3 = app.next_session_id()

    assert sid1 == "test-session-0001"
    assert sid2 == "test-session-0002"
    assert sid3 == "test-session-0003"


# ============================================================
# CLIApp 命令分发测试
# ============================================================


@pytest.mark.asyncio
async def test_cli_app_run_once_executes_task() -> None:
    """run_once 应执行任务并返回结果。"""
    runner = MockTaskRunner(
        events_to_publish=[
            _make_event(EventType.RUN_STARTED, sequence=1, payload={"goal": "测试"}),
            _make_event(EventType.RUN_COMPLETED, sequence=2),
        ]
    )
    outputs: list[str] = []
    app = CLIApp(runner=runner, output_callback=lambda s: outputs.append(s))

    result = await app.run_once("实现登录")

    assert result.is_complete
    assert result.run_id == "run-mock"
    assert runner.calls == ["实现登录"]
    assert app.last_result is result
    # 应有渲染输出
    assert any("RUN START" in line for line in outputs)
    assert any("RUN DONE" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_run_once_handles_cancelled() -> None:
    """run_once 应处理 CancelRequested 异常，返回 cancelled 结果。"""
    runner = MockTaskRunner(raise_cancelled=True)
    app = CLIApp(runner=runner, output_callback=lambda s: None)

    result = await app.run_once("测试任务")

    assert result.is_cancelled
    assert not result.is_complete
    assert "mock 取消" in (result.failure_reason or "")


@pytest.mark.asyncio
async def test_cli_app_run_once_handles_exception() -> None:
    """run_once 应处理普通异常，返回 FAILED 结果。"""
    runner = MockTaskRunner(raise_exception="运行器故障")
    app = CLIApp(runner=runner, output_callback=lambda s: None)

    result = await app.run_once("测试任务")

    assert not result.is_complete
    assert not result.is_cancelled
    assert "运行器异常" in (result.failure_reason or "")
    assert "运行器故障" in (result.failure_reason or "")


# ============================================================
# CLIApp REPL 命令测试
# ============================================================


@pytest.mark.asyncio
async def test_cli_app_repl_exit() -> None:
    """REPL 收到 /exit 应退出。"""
    inputs = iter(["/exit"])
    outputs: list[str] = []
    runner = MockTaskRunner()
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    assert any("再见" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_repl_quit() -> None:
    """REPL 收到 /quit 应退出。"""
    inputs = iter(["/quit"])
    outputs: list[str] = []
    runner = MockTaskRunner()
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    assert any("再见" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_repl_help_command() -> None:
    """REPL 收到 /help 应输出帮助信息。"""
    inputs = iter(["/help", "/exit"])
    outputs: list[str] = []
    runner = MockTaskRunner()
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    help_lines = [line for line in outputs if "可用命令" in line]
    assert len(help_lines) >= 1
    assert any("/exit" in line for line in outputs)
    assert any("/cancel" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_repl_unknown_command() -> None:
    """REPL 收到未知命令应提示。"""
    inputs = iter(["/unknown", "/exit"])
    outputs: list[str] = []
    runner = MockTaskRunner()
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    assert any("未知命令" in line for line in outputs)
    assert any("/unknown" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_repl_empty_input_ignored() -> None:
    """REPL 收到空输入应忽略，继续读取。"""
    inputs = iter(["", "  ", "/exit"])
    outputs: list[str] = []
    runner = MockTaskRunner()
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    # 空输入不应触发任务执行
    assert runner.calls == []
    assert any("再见" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_repl_cancel_command() -> None:
    """REPL 收到 /cancel 应请求取消。"""
    inputs = iter(["/cancel", "/exit"])
    outputs: list[str] = []
    runner = MockTaskRunner()
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    assert app.cancel.is_cancelled
    assert any("已请求取消" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_repl_status_command_no_run() -> None:
    """REPL /status 在无运行记录时应提示。"""
    inputs = iter(["/status", "/exit"])
    outputs: list[str] = []
    runner = MockTaskRunner()
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    assert any("暂无任务运行记录" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_repl_status_after_run() -> None:
    """REPL 任务执行后 /status 应显示状态。"""
    inputs = iter(["测试任务", "/status", "/exit"])
    outputs: list[str] = []
    runner = MockTaskRunner(
        events_to_publish=[
            _make_event(EventType.RUN_STARTED, sequence=1, payload={"goal": "测试"}),
            _make_event(EventType.RUN_COMPLETED, sequence=2),
        ]
    )
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    status_lines = [line for line in outputs if "运行 ID" in line]
    assert len(status_lines) >= 1
    assert any("run-mock" in line for line in outputs)
    assert any("COMPLETED" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_repl_history_command_empty() -> None:
    """REPL /history 在无事件时应提示。"""
    inputs = iter(["/history", "/exit"])
    outputs: list[str] = []
    runner = MockTaskRunner()
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    assert any("暂无事件历史" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_repl_history_after_run() -> None:
    """REPL 任务执行后 /history 应显示事件统计。"""
    inputs = iter(["测试任务", "/history", "/exit"])
    outputs: list[str] = []
    runner = MockTaskRunner(
        events_to_publish=[
            _make_event(EventType.RUN_STARTED, sequence=1),
            _make_event(EventType.RUN_COMPLETED, sequence=2),
        ]
    )
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    assert any("事件总数" in line for line in outputs)
    assert any("run_started" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_repl_executes_task_then_continues() -> None:
    """REPL 执行任务后应继续读取下一条输入。"""
    inputs = iter(["任务1", "/exit"])
    outputs: list[str] = []
    runner = MockTaskRunner(
        events_to_publish=[
            _make_event(EventType.RUN_STARTED, sequence=1, payload={"goal": "任务1"}),
            _make_event(EventType.RUN_COMPLETED, sequence=2),
        ]
    )
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    assert runner.calls == ["任务1"]
    assert any("任务结束" in line for line in outputs)


@pytest.mark.asyncio
async def test_cli_app_repl_multiple_tasks() -> None:
    """REPL 应支持连续执行多个任务。"""
    inputs = iter(["任务1", "任务2", "/exit"])
    outputs: list[str] = []
    runner = MockTaskRunner(
        events_to_publish=[
            _make_event(EventType.RUN_STARTED, sequence=1, payload={"goal": "x"}),
            _make_event(EventType.RUN_COMPLETED, sequence=2),
        ]
    )
    app = CLIApp(
        runner=runner,
        input_callback=lambda _prompt="": next(inputs),
        output_callback=lambda s: outputs.append(s),
    )

    await app.run()

    assert runner.calls == ["任务1", "任务2"]


# ============================================================
# start_run / finish_run 辅助函数测试
# ============================================================


@pytest.mark.asyncio
async def test_start_run_publishes_run_started() -> None:
    """start_run 应发布 RUN_STARTED 事件。"""
    bus = EventBus()
    session = Session.create(session_id="s-001", task_intent="实现登录")
    contract = ContractBuilder().build("实现登录")

    ctx = start_run(session, contract, bus)

    assert ctx.session_id == "s-001"
    events = bus.get_events_by_type(EventType.RUN_STARTED)
    assert len(events) == 1
    event = events[0]
    assert event.run_id == ctx.run_id
    assert event.payload["goal"] == "实现登录"
    assert event.payload["contract_id"] == contract.contract_id


@pytest.mark.asyncio
async def test_finish_run_completed() -> None:
    """finish_run 完成时应发布 RUN_COMPLETED。"""
    bus = EventBus()
    ctx = RunContext.new_run(session_id="s-001", run_id="run-001")

    event = finish_run(
        ctx,
        bus,
        is_complete=True,
        extra_payload={"steps": 5},
    )

    assert event.event_type is EventType.RUN_COMPLETED
    assert event.run_id == "run-001"
    assert event.payload["steps"] == 5
    assert event.is_terminal
    assert bus.is_run_terminated("run-001")


@pytest.mark.asyncio
async def test_finish_run_failed() -> None:
    """finish_run 失败时应发布 RUN_FAILED。"""
    bus = EventBus()
    ctx = RunContext.new_run(session_id="s-001", run_id="run-001")

    event = finish_run(
        ctx,
        bus,
        is_complete=False,
        failure_reason="预算耗尽",
    )

    assert event.event_type is EventType.RUN_FAILED
    assert event.payload["reason"] == "预算耗尽"
    assert bus.is_run_terminated("run-001")


@pytest.mark.asyncio
async def test_finish_run_with_extra_payload() -> None:
    """finish_run 应合并 extra_payload。"""
    bus = EventBus()
    ctx = RunContext.new_run(session_id="s-001")

    event = finish_run(
        ctx,
        bus,
        is_complete=False,
        failure_reason="测试失败",
        extra_payload={"steps": 10, "time_used": 5.5},
    )

    assert event.payload["reason"] == "测试失败"
    assert event.payload["steps"] == 10
    assert event.payload["time_used"] == 5.5


# ============================================================
# 端到端：CLIApp + MockTaskRunner + 事件流测试
# ============================================================


@pytest.mark.asyncio
async def test_cli_app_end_to_end_with_events() -> None:
    """端到端：CLIApp 执行任务，事件流被渲染输出。"""
    events = [
        _make_event(EventType.RUN_STARTED, sequence=1, payload={"goal": "实现登录"}),
        _make_event(EventType.AGENT_DECISION, sequence=2, payload={
            "action_kind": "tool_call", "tool_name": "shell", "reason": "执行测试"
        }),
        _make_event(EventType.TOOL_CALLED, sequence=3, payload={
            "tool_name": "shell", "args": {"cmd": "pytest"}
        }),
        _make_event(EventType.TOOL_RESULT, sequence=4, payload={
            "tool_name": "shell", "success": True, "output": "all passed"
        }),
        _make_event(EventType.RUN_COMPLETED, sequence=5, payload={"steps": 2}),
    ]
    runner = MockTaskRunner(events_to_publish=events)
    outputs: list[str] = []
    app = CLIApp(runner=runner, output_callback=lambda s: outputs.append(s))

    result = await app.run_once("实现登录功能")

    assert result.is_complete
    # 应渲染所有事件
    rendered = [line for line in outputs if line.startswith("[")]
    assert len(rendered) >= 5
    assert any("实现登录" in line for line in outputs)
    assert any("shell" in line for line in outputs)
    assert any("all passed" in line for line in outputs)
    assert any("RUN DONE" in line for line in outputs)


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
