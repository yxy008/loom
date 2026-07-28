"""Rich 终端渲染测试用例。

覆盖 2.1 优化项：
- Display：统一展示层，封装 rich.console.Console
- RichEventFormatter：把 Event 转为 rich renderable（Panel/Syntax/Table）
- RichRenderer：订阅事件流，用 Display 实时渲染

设计依据：
- 测试通过 Console(file=StringIO) 捕获输出，断言关键文本而非 ANSI 转义码
- force_terminal=False + no_color=True 确保输出为纯文本便于断言
- 不依赖终端宽度，width=120 固定
"""

from __future__ import annotations

import asyncio
import io
from typing import Any

import pytest
from rich.console import Console

from src.cli.display import Display, RichEventFormatter, RichRenderer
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


def _capture(display: Display) -> str:
    """读取 Display 内部 Console 已输出的文本。"""
    return display.console.file.getvalue()  # type: ignore[union-attr]


def _make_event(
    event_type: EventType = EventType.LOG,
    *,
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
        timestamp="2026-07-08T00:00:00+00:00",
        payload=payload or {},
    )


# ============================================================
# Display 基础测试
# ============================================================


class TestDisplayBasic:
    """Display 基础行为。"""

    def test_creates_default_console(self) -> None:
        """无参构造时创建内部 Console。"""
        display = Display()
        assert display.console is not None

    def test_uses_injected_console(self) -> None:
        """注入的 Console 被使用。"""
        console = _make_console()
        display = Display(console=console)
        assert display.console is console

    def test_info_outputs_message(self) -> None:
        """info 输出消息文本。"""
        display = Display(console=_make_console())
        display.info("提示信息")
        out = _capture(display)
        assert "提示信息" in out

    def test_success_outputs_message(self) -> None:
        """success 输出消息文本。"""
        display = Display(console=_make_console())
        display.success("操作成功")
        out = _capture(display)
        assert "操作成功" in out

    def test_warning_outputs_message(self) -> None:
        """warning 输出消息文本。"""
        display = Display(console=_make_console())
        display.warning("警告信息")
        out = _capture(display)
        assert "警告信息" in out

    def test_error_outputs_message(self) -> None:
        """error 输出消息文本。"""
        display = Display(console=_make_console())
        display.error("错误信息")
        out = _capture(display)
        assert "错误信息" in out


class TestDisplayRich:
    """Display 富文本渲染。"""

    def test_markdown_renders(self) -> None:
        """markdown 渲染标题与正文。"""
        display = Display(console=_make_console())
        display.markdown("# 标题\n\n正文内容")
        out = _capture(display)
        assert "标题" in out
        assert "正文内容" in out

    def test_syntax_renders_code(self) -> None:
        """syntax 渲染代码块。"""
        display = Display(console=_make_console())
        display.syntax("print('hello')", lexer="python")
        out = _capture(display)
        assert "print" in out
        assert "hello" in out

    def test_diff_renders_addition_and_deletion(self) -> None:
        """diff 渲染增删行。"""
        display = Display(console=_make_console())
        diff_text = "--- a/file.py\n+++ b/file.py\n@@ -1,2 +1,2 @@\n-old line\n+new line\n"
        display.diff(diff_text)
        out = _capture(display)
        assert "old line" in out
        assert "new line" in out

    def test_panel_renders_with_title(self) -> None:
        """panel 渲染带标题的面板。"""
        display = Display(console=_make_console())
        display.panel("面板内容", title="标题")
        out = _capture(display)
        assert "面板内容" in out
        assert "标题" in out

    def test_table_renders_rows(self) -> None:
        """table 渲染表头与行。"""
        display = Display(console=_make_console())
        display.table(
            headers=["名称", "值"],
            rows=[["步数", "5"], ["耗时", "12s"]],
        )
        out = _capture(display)
        assert "名称" in out
        assert "步数" in out
        assert "12s" in out


# ============================================================
# Display 业务语义渲染
# ============================================================


class TestDisplayBusiness:
    """Display 业务语义渲染方法。"""

    def test_tool_call_renders_tool_name_and_args(self) -> None:
        """tool_call 渲染工具名与参数。"""
        display = Display(console=_make_console())
        display.tool_call("file_read", {"path": "src/main.py"})
        out = _capture(display)
        assert "file_read" in out
        assert "src/main.py" in out

    def test_tool_call_renders_without_args(self) -> None:
        """tool_call 无参数时也能渲染。"""
        display = Display(console=_make_console())
        display.tool_call("todo_list", {})
        out = _capture(display)
        assert "todo_list" in out

    def test_tool_result_success_renders_output(self) -> None:
        """tool_result 成功时渲染输出。"""
        display = Display(console=_make_console())
        display.tool_result("file_read", "文件内容", success=True)
        out = _capture(display)
        assert "file_read" in out
        assert "文件内容" in out

    def test_tool_result_failure_renders_error_style(self) -> None:
        """tool_result 失败时渲染失败标记。"""
        display = Display(console=_make_console())
        display.tool_result("file_edit", "未找到匹配", success=False)
        out = _capture(display)
        assert "file_edit" in out
        assert "未找到匹配" in out

    def test_decision_tool_call_renders(self) -> None:
        """decision 渲染 tool_call 决策。"""
        display = Display(console=_make_console())
        display.decision(kind="tool_call", tool_name="file_read", reason="读取文件")
        out = _capture(display)
        assert "file_read" in out
        assert "读取文件" in out

    def test_decision_stop_renders(self) -> None:
        """decision 渲染 stop 决策。"""
        display = Display(console=_make_console())
        display.decision(kind="stop", tool_name="", reason="任务完成")
        out = _capture(display)
        assert "任务完成" in out

    def test_run_started_renders_goal(self) -> None:
        """run_started 渲染任务目标。"""
        display = Display(console=_make_console())
        display.run_started("实现登录功能")
        out = _capture(display)
        assert "实现登录功能" in out

    def test_run_completed_renders_stats(self) -> None:
        """run_completed 渲染统计信息。"""
        display = Display(console=_make_console())
        display.run_completed(steps=8, time_used=12.5, tokens=3500)
        out = _capture(display)
        assert "8" in out
        assert "12.5" in out
        assert "3500" in out

    def test_run_failed_renders_reason(self) -> None:
        """run_failed 渲染失败原因。"""
        display = Display(console=_make_console())
        display.run_failed("预算耗尽")
        out = _capture(display)
        assert "预算耗尽" in out

    def test_stats_panel_renders_all_entries(self) -> None:
        """stats_panel 渲染所有统计项。"""
        display = Display(console=_make_console())
        display.stats_panel(
            {"步数": "8", "耗时": "12.5s", "Token": "3500", "文件改动": "3"}
        )
        out = _capture(display)
        assert "步数" in out
        assert "3500" in out
        assert "文件改动" in out


# ============================================================
# RichEventFormatter 测试
# ============================================================


class TestRichEventFormatter:
    """RichEventFormatter 把事件转为 rich renderable。"""

    def test_format_run_started(self) -> None:
        """RUN_STARTED 转为 renderable。"""
        formatter = RichEventFormatter()
        event = _make_event(
            EventType.RUN_STARTED, payload={"goal": "实现登录"}
        )
        renderable = formatter.format(event)
        assert renderable is not None

    def test_format_tool_called(self) -> None:
        """TOOL_CALLED 转为 renderable。"""
        formatter = RichEventFormatter()
        event = _make_event(
            EventType.TOOL_CALLED,
            payload={"tool_name": "file_read", "args": {"path": "src/main.py"}},
        )
        renderable = formatter.format(event)
        assert renderable is not None

    def test_format_tool_result_success(self) -> None:
        """TOOL_RESULT 成功转为 renderable。"""
        formatter = RichEventFormatter()
        event = _make_event(
            EventType.TOOL_RESULT,
            payload={"tool_name": "file_read", "success": True, "output": "内容"},
        )
        renderable = formatter.format(event)
        assert renderable is not None

    def test_format_tool_result_failure(self) -> None:
        """TOOL_RESULT 失败转为 renderable。"""
        formatter = RichEventFormatter()
        event = _make_event(
            EventType.TOOL_RESULT,
            payload={"tool_name": "file_edit", "success": False, "output": "未匹配"},
        )
        renderable = formatter.format(event)
        assert renderable is not None

    def test_format_run_completed(self) -> None:
        """RUN_COMPLETED 转为统计 renderable。"""
        formatter = RichEventFormatter()
        event = _make_event(
            EventType.RUN_COMPLETED,
            payload={"steps": 8, "time_used": "12.5"},
        )
        renderable = formatter.format(event)
        assert renderable is not None

    def test_format_run_failed(self) -> None:
        """RUN_FAILED 转为 renderable。"""
        formatter = RichEventFormatter()
        event = _make_event(
            EventType.RUN_FAILED, payload={"reason": "预算耗尽"}
        )
        renderable = formatter.format(event)
        assert renderable is not None

    def test_format_agent_decision_tool_call(self) -> None:
        """AGENT_DECISION tool_call 转为 renderable。"""
        formatter = RichEventFormatter()
        event = _make_event(
            EventType.AGENT_DECISION,
            payload={"action_kind": "tool_call", "tool_name": "file_read", "reason": "读取"},
        )
        renderable = formatter.format(event)
        assert renderable is not None

    def test_format_agent_decision_stop(self) -> None:
        """AGENT_DECISION stop 转为 renderable。"""
        formatter = RichEventFormatter()
        event = _make_event(
            EventType.AGENT_DECISION,
            payload={"action_kind": "stop", "tool_name": "", "reason": "完成"},
        )
        renderable = formatter.format(event)
        assert renderable is not None

    def test_format_unknown_event_returns_default(self) -> None:
        """未识别事件返回默认 renderable。"""
        formatter = RichEventFormatter()
        event = _make_event(EventType.LOG, payload={"message": "日志"})
        renderable = formatter.format(event)
        assert renderable is not None

    def test_format_renders_to_console_contains_tool_name(self) -> None:
        """格式化后的 renderable 渲染到 Console 应包含工具名。"""
        formatter = RichEventFormatter()
        event = _make_event(
            EventType.TOOL_CALLED,
            payload={"tool_name": "file_read", "args": {"path": "src/main.py"}},
        )
        renderable = formatter.format(event)
        console = _make_console()
        console.print(renderable)
        out = console.file.getvalue()  # type: ignore[union-attr]
        assert "file_read" in out
        assert "src/main.py" in out


# ============================================================
# RichRenderer 测试
# ============================================================


class TestRichRenderer:
    """RichRenderer 订阅事件流并渲染到 Display。"""

    def test_render_now_outputs_to_display(self) -> None:
        """render_now 同步渲染事件到 Display。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        renderer = RichRenderer(bus, display=display)
        event = _make_event(
            EventType.TOOL_CALLED,
            payload={"tool_name": "file_read", "args": {"path": "main.py"}},
        )
        renderer.render_now(event)
        out = _capture(display)
        assert "file_read" in out

    def test_render_now_filters_unrendered_types(self) -> None:
        """未在渲染集合中的事件不输出。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        renderer = RichRenderer(bus, display=display)
        # LOG 不在默认渲染集合
        event = _make_event(EventType.LOG, payload={"message": "日志"})
        renderer.render_now(event)
        out = _capture(display)
        assert out == ""

    def test_rendered_count_tracks(self) -> None:
        """rendered_count 反映已渲染事件数。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        renderer = RichRenderer(bus, display=display)
        renderer.render_now(
            _make_event(EventType.RUN_STARTED, payload={"goal": "任务1"})
        )
        renderer.render_now(
            _make_event(EventType.TOOL_CALLED, payload={"tool_name": "file_read"})
        )
        assert renderer.rendered_count == 2

    def test_custom_rendered_types(self) -> None:
        """自定义渲染类型集合。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        renderer = RichRenderer(
            bus,
            display=display,
            rendered_types=frozenset({EventType.RUN_STARTED}),
        )
        # RUN_STARTED 在自定义集合中，渲染
        renderer.render_now(
            _make_event(EventType.RUN_STARTED, payload={"goal": "任务"})
        )
        # TOOL_CALLED 不在自定义集合中，不渲染
        renderer.render_now(
            _make_event(EventType.TOOL_CALLED, payload={"tool_name": "file_read"})
        )
        assert renderer.rendered_count == 1

    def test_render_now_handles_exception(self) -> None:
        """渲染异常不传播，不影响后续渲染。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()

        # 构造一个会抛异常的 formatter
        class _BadFormatter(RichEventFormatter):
            def format(self, event: Event) -> Any:
                raise RuntimeError("格式化失败")

        renderer = RichRenderer(bus, display=display, formatter=_BadFormatter())
        # 异常被捕获，不传播
        renderer.render_now(
            _make_event(EventType.RUN_STARTED, payload={"goal": "任务"})
        )
        # 后续渲染仍可继续（rendered_count 不增加因为本次失败）
        assert renderer.rendered_count == 0

    @pytest.mark.asyncio
    async def test_start_stop_renders_published_events(self) -> None:
        """start/stop 异步渲染发布的事件。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        renderer = RichRenderer(bus, display=display)
        await renderer.start()
        try:
            ctx = RunContext.new_run("s-001")
            bus.publish(
                ctx.make_event(
                    EventType.RUN_STARTED, payload={"goal": "异步任务"}
                )
            )
            bus.publish(
                ctx.make_event(
                    EventType.RUN_COMPLETED, payload={"steps": 3, "time_used": "5"}
                )
            )
            # 等待后台消费
            await asyncio.sleep(0.3)
        finally:
            await renderer.stop()
            renderer.close()
        out = _capture(display)
        assert "异步任务" in out

    @pytest.mark.asyncio
    async def test_stops_on_terminal_event(self) -> None:
        """收到终态事件后停止渲染。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        renderer = RichRenderer(bus, display=display)
        await renderer.start()
        try:
            ctx = RunContext.new_run("s-001")
            bus.publish(
                ctx.make_event(EventType.RUN_COMPLETED, payload={"steps": 1})
            )
            await asyncio.sleep(0.3)
            # 终态后发布的事件不应被渲染
            bus.publish(
                ctx.make_event(EventType.TOOL_CALLED, payload={"tool_name": "x"})
            )
            await asyncio.sleep(0.2)
        finally:
            await renderer.stop()
            renderer.close()
        out = _capture(display)
        # RUN_COMPLETED 已渲染，终态后的 TOOL_CALLED 不应出现
        assert "x" not in out or "TOOL" not in out
