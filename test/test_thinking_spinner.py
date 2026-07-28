"""推理等待指示器测试用例。

覆盖 2.3 优化项：
- SpinnerController：生命周期（start/stop/幂等/重启）
- RichRenderer 集成：在模型思考期间显示 spinner
  - TOOL_RESULT / RUN_STARTED 后启动 spinner（模型开始思考）
  - AGENT_DECISION / TOOL_CALLED 后不启动 spinner（非思考阶段）
  - 收到下一个非 LOG 事件时停止 spinner
  - 终态事件停止 spinner
  - enable_spinner=False 时不启动
  - LOG 事件不停止 spinner（compaction 日志可能在思考期间发生）

设计依据：
- SpinnerController 用真实 rich 组件测试生命周期
- RichRenderer 集成用 FakeSpinner 注入，断言 start/stop 调用次数与状态
"""

from __future__ import annotations

import asyncio
import io

import pytest
from rich.console import Console

from src.cli.display import Display, RichRenderer, SpinnerController
from src.events.bus import EventBus
from src.events.types import Event, EventType, RunContext


# ============================================================
# 辅助函数
# ============================================================


def _make_console() -> Console:
    """构造捕获输出的 Console（纯文本，无颜色，固定宽度）。"""
    return Console(
        file=io.StringIO(),
        force_terminal=False,
        no_color=True,
        width=120,
        highlight=False,
    )


def _make_event(
    event_type: EventType,
    sequence: int = 1,
    payload: dict | None = None,
) -> Event:
    """构造测试用事件。"""
    return Event(
        event_id=f"evt-{sequence}",
        run_id="run-001",
        session_id="s-001",
        event_type=event_type,
        sequence=sequence,
        timestamp="2026-07-09T00:00:00+00:00",
        payload=payload or {},
    )


class FakeSpinner:
    """伪 SpinnerController，记录 start/stop 调用次数与运行状态。

    实现 SpinnerController 的公开接口（is_running / start / stop），
    便于在 RichRenderer 集成测试中注入，断言调用时序。
    """

    def __init__(self) -> None:
        self.start_count = 0
        self.stop_count = 0
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        self.start_count += 1
        self._running = True

    def stop(self) -> None:
        self.stop_count += 1
        self._running = False


# ============================================================
# SpinnerController 生命周期测试
# ============================================================


class TestSpinnerController:
    """SpinnerController 基础生命周期。"""

    def test_initial_not_running(self) -> None:
        """构造后不应处于运行状态。"""
        ctrl = SpinnerController(_make_console())
        assert ctrl.is_running is False

    def test_start_sets_running(self) -> None:
        """start 后应处于运行状态。"""
        ctrl = SpinnerController(_make_console())
        try:
            ctrl.start()
            assert ctrl.is_running is True
        finally:
            ctrl.stop()

    def test_stop_clears_running(self) -> None:
        """stop 后应清除运行状态。"""
        ctrl = SpinnerController(_make_console())
        ctrl.start()
        ctrl.stop()
        assert ctrl.is_running is False

    def test_start_is_idempotent(self) -> None:
        """重复 start 不应重复创建 Live。"""
        ctrl = SpinnerController(_make_console())
        try:
            ctrl.start()
            ctrl.start()
            assert ctrl.is_running is True
        finally:
            ctrl.stop()

    def test_stop_without_start_is_safe(self) -> None:
        """未 start 时 stop 不应抛异常。"""
        ctrl = SpinnerController(_make_console())
        ctrl.stop()
        assert ctrl.is_running is False

    def test_restart_after_stop(self) -> None:
        """stop 后可以重新 start。"""
        ctrl = SpinnerController(_make_console())
        try:
            ctrl.start()
            ctrl.stop()
            ctrl.start()
            assert ctrl.is_running is True
        finally:
            ctrl.stop()


# ============================================================
# RichRenderer spinner 集成测试
# ============================================================


class TestRichRendererSpinner:
    """RichRenderer 与 spinner 的集成行为。"""

    @pytest.mark.asyncio
    async def test_spinner_starts_after_run_started(self) -> None:
        """RUN_STARTED 后应启动 spinner（模型开始思考第一步）。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        fake = FakeSpinner()
        renderer = RichRenderer(bus, display=display, spinner=fake)
        await renderer.start()
        try:
            ctx = RunContext.new_run("s-001")
            bus.publish(
                ctx.make_event(EventType.RUN_STARTED, payload={"goal": "任务"})
            )
            await asyncio.sleep(0.3)
        finally:
            await renderer.stop()
            renderer.close()
        assert fake.start_count >= 1

    @pytest.mark.asyncio
    async def test_spinner_starts_after_tool_result(self) -> None:
        """TOOL_RESULT 后应启动 spinner（模型思考下一步）。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        fake = FakeSpinner()
        renderer = RichRenderer(bus, display=display, spinner=fake)
        await renderer.start()
        try:
            ctx = RunContext.new_run("s-001")
            bus.publish(
                ctx.make_event(
                    EventType.TOOL_RESULT,
                    payload={"tool_name": "file_read", "output": "ok"},
                )
            )
            await asyncio.sleep(0.3)
        finally:
            await renderer.stop()
            renderer.close()
        assert fake.start_count >= 1

    @pytest.mark.asyncio
    async def test_spinner_not_started_after_tool_called(self) -> None:
        """TOOL_CALLED 后不应启动 spinner（工具执行中，非思考）。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        fake = FakeSpinner()
        renderer = RichRenderer(bus, display=display, spinner=fake)
        await renderer.start()
        try:
            ctx = RunContext.new_run("s-001")
            bus.publish(
                ctx.make_event(
                    EventType.TOOL_CALLED, payload={"tool_name": "file_read"}
                )
            )
            await asyncio.sleep(0.3)
        finally:
            await renderer.stop()
            renderer.close()
        assert fake.start_count == 0

    @pytest.mark.asyncio
    async def test_spinner_not_started_after_agent_decision(self) -> None:
        """AGENT_DECISION 后不应启动 spinner（决策已完成）。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        fake = FakeSpinner()
        renderer = RichRenderer(bus, display=display, spinner=fake)
        await renderer.start()
        try:
            ctx = RunContext.new_run("s-001")
            bus.publish(
                ctx.make_event(
                    EventType.AGENT_DECISION,
                    payload={"action_kind": "tool_call", "tool_name": "x"},
                )
            )
            await asyncio.sleep(0.3)
        finally:
            await renderer.stop()
            renderer.close()
        assert fake.start_count == 0

    @pytest.mark.asyncio
    async def test_spinner_stops_before_next_event(self) -> None:
        """spinner 运行中收到下一个事件时应停止。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        fake = FakeSpinner()
        renderer = RichRenderer(bus, display=display, spinner=fake)
        await renderer.start()
        try:
            ctx = RunContext.new_run("s-001")
            # TOOL_RESULT 启动 spinner
            bus.publish(
                ctx.make_event(EventType.TOOL_RESULT, payload={"tool_name": "x"})
            )
            await asyncio.sleep(0.2)
            assert fake.is_running is True
            # AGENT_DECISION 停止 spinner
            bus.publish(
                ctx.make_event(
                    EventType.AGENT_DECISION, payload={"action_kind": "stop"}
                )
            )
            await asyncio.sleep(0.2)
        finally:
            await renderer.stop()
            renderer.close()
        assert fake.is_running is False
        assert fake.stop_count >= 1

    @pytest.mark.asyncio
    async def test_spinner_stopped_on_terminal_event(self) -> None:
        """终态事件应停止 spinner。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        fake = FakeSpinner()
        renderer = RichRenderer(bus, display=display, spinner=fake)
        await renderer.start()
        try:
            ctx = RunContext.new_run("s-001")
            bus.publish(
                ctx.make_event(EventType.RUN_STARTED, payload={"goal": "x"})
            )
            await asyncio.sleep(0.2)
            assert fake.is_running is True
            bus.publish(
                ctx.make_event(EventType.RUN_COMPLETED, payload={"steps": 1})
            )
            await asyncio.sleep(0.2)
        finally:
            await renderer.stop()
            renderer.close()
        assert fake.is_running is False

    @pytest.mark.asyncio
    async def test_spinner_disabled_when_enable_false(self) -> None:
        """enable_spinner=False 时不启动 spinner。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        fake = FakeSpinner()
        renderer = RichRenderer(
            bus, display=display, enable_spinner=False, spinner=fake
        )
        await renderer.start()
        try:
            ctx = RunContext.new_run("s-001")
            bus.publish(
                ctx.make_event(EventType.TOOL_RESULT, payload={"tool_name": "x"})
            )
            await asyncio.sleep(0.3)
        finally:
            await renderer.stop()
            renderer.close()
        assert fake.start_count == 0

    @pytest.mark.asyncio
    async def test_spinner_not_stopped_by_log_event(self) -> None:
        """LOG 事件不应停止 spinner（compaction 日志可能在思考期间发生）。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        fake = FakeSpinner()
        renderer = RichRenderer(bus, display=display, spinner=fake)
        await renderer.start()
        try:
            ctx = RunContext.new_run("s-001")
            bus.publish(
                ctx.make_event(EventType.TOOL_RESULT, payload={"tool_name": "x"})
            )
            await asyncio.sleep(0.2)
            assert fake.is_running is True
            # LOG 事件不应停止 spinner
            bus.publish(
                ctx.make_event(EventType.LOG, payload={"message": "compacting"})
            )
            await asyncio.sleep(0.2)
            assert fake.is_running is True
        finally:
            await renderer.stop()
            renderer.close()
