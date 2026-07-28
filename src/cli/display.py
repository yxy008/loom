"""Rich 终端统一展示层。

对应 spec 优化项 2.1：引入 Rich 终端渲染。

设计依据：
- Display 封装 rich.console.Console，作为 CLI 的统一展示入口
- RichEventFormatter 把 Event 转为 rich renderable（Panel/Syntax/Table）
- RichRenderer 订阅事件流，用 Display 实时渲染
- 渲染异常被捕获，不影响主流程（与 StreamingRenderer 保持一致）
- 向后兼容：不修改现有 EventFormatter / StreamingRenderer，本模块是并行的新展示层

与 src/cli/stream.py 的关系：
- stream.py 的 EventFormatter 返回纯文本字符串，StreamingRenderer 用 output_callback 输出
- 本模块的 RichEventFormatter 返回 rich renderable，RichRenderer 用 Display.console 输出
- 生产环境（build_components）注入 Display 走 rich 路径；测试注入 output_callback 走纯文本路径
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Protocol

from rich.console import Console, RenderableType
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.spinner import Spinner as RichSpinner
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from src.events.bus import EventBus
from src.events.consumers import QueueConsumer
from src.events.types import Event, EventType, TERMINAL_EVENT_TYPES


# 默认渲染的事件类型（与 stream.py 的 DEFAULT_RENDERED_TYPES 保持一致，但排除 LOG）
DEFAULT_RENDERED_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.RUN_STARTED,
        EventType.RUN_COMPLETED,
        EventType.RUN_FAILED,
        EventType.RUN_CANCELLED,
        EventType.AGENT_DECISION,
        EventType.TOOL_CALLED,
        EventType.TOOL_RESULT,
        EventType.TASK_DECOMPOSED,
        EventType.SUBAGENT_DISPATCHED,
        EventType.SUBAGENT_COMPLETED,
        EventType.PROGRESS_UPDATED,
        # Token 级流式输出：增量追加文本（_render_event 特殊处理 end=""）
        EventType.TOKEN_STREAMED,
        EventType.ERROR,
    }
)


# 工具结果输出的最大展示长度（超过截断）
_MAX_TOOL_OUTPUT_DISPLAY = 500

# spinner 触发事件类型：渲染这些事件后模型开始思考，应启动 spinner
_SPINNER_START_TYPES: frozenset[EventType] = frozenset(
    {EventType.TOOL_RESULT, EventType.RUN_STARTED}
)

# spinner 忽略停止的事件类型：这些事件不停止 spinner
# LOG 事件（compaction 日志）可能在思考期间发生，不应中断 spinner
_SPINNER_IGNORE_STOP_TYPES: frozenset[EventType] = frozenset({EventType.LOG})


class Display:
    """Rich 终端统一展示层，封装 rich.console.Console。

    提供两类方法：
    - 基础输出：info / success / warning / error / print
    - 富文本渲染：markdown / syntax / diff / panel / table
    - 业务语义：tool_call / tool_result / decision / run_started / run_completed / run_failed / stats_panel

    设计原则：
    - 单一 Console 实例，所有输出经此发出，便于测试捕获
    - 方法语义化：调用方表达"渲染什么"，不关心 rich 细节
    - 不抛异常：渲染失败静默处理（与 StreamingRenderer 一致）
    """

    def __init__(self, console: Console | None = None) -> None:
        """初始化展示层。

        Args:
            console: rich Console 实例。None 时创建默认 Console。
                测试时可注入 Console(file=StringIO) 捕获输出。
        """
        self._console = console or Console()

    @property
    def console(self) -> Console:
        """返回内部 Console 实例。"""
        return self._console

    # ------------------------------------------------------------
    # 基础输出
    # ------------------------------------------------------------

    def print(self, *args: Any, **kwargs: Any) -> None:
        """透传到 Console.print，支持任意 rich renderable。"""
        self._console.print(*args, **kwargs)

    def info(self, msg: str) -> None:
        """输出信息（青色）。"""
        self._console.print(msg, style="cyan")

    def success(self, msg: str) -> None:
        """输出成功信息（绿色）。"""
        self._console.print(msg, style="green")

    def warning(self, msg: str) -> None:
        """输出警告（黄色）。"""
        self._console.print(msg, style="yellow")

    def error(self, msg: str) -> None:
        """输出错误（红色）。"""
        self._console.print(msg, style="red")

    # ------------------------------------------------------------
    # 富文本渲染
    # ------------------------------------------------------------

    def markdown(self, text: str) -> None:
        """渲染 Markdown 文本。"""
        self._console.print(Markdown(text))

    def syntax(self, code: str, lexer: str = "python") -> None:
        """渲染语法高亮代码块。

        Args:
            code: 代码文本。
            lexer: lexer 名称（python / javascript / json / diff 等）。
        """
        self._console.print(
            Syntax(code, lexer, theme="monokai", line_numbers=False, word_wrap=True)
        )

    def diff(self, diff_text: str) -> None:
        """渲染 unified diff（增删行着色）。

        Args:
            diff_text: unified diff 格式文本。
        """
        self._console.print(
            Syntax(diff_text, "diff", theme="monokai", line_numbers=False, word_wrap=True)
        )

    def panel(
        self,
        content: RenderableType,
        *,
        title: str = "",
        border_style: str = "blue",
    ) -> None:
        """渲染面板。

        Args:
            content: 面板内容（字符串或 rich renderable）。
            title: 面板标题。
            border_style: 边框颜色（blue/green/red/yellow/cyan/magenta）。
        """
        self._console.print(Panel(content, title=title, border_style=border_style))

    def table(
        self,
        headers: list[str],
        rows: list[list[str]],
        *,
        title: str = "",
    ) -> None:
        """渲染表格。

        Args:
            headers: 表头列表。
            rows: 行数据列表，每行为字符串列表。
            title: 表格标题。
        """
        t = Table(title=title, show_header=True, header_style="bold")
        for h in headers:
            t.add_column(h)
        for row in rows:
            t.add_row(*[str(cell) for cell in row])
        self._console.print(t)

    # ------------------------------------------------------------
    # 业务语义渲染
    # ------------------------------------------------------------

    def tool_call(self, tool_name: str, args: dict) -> None:
        """渲染工具调用（带工具名与参数的面板）。

        Args:
            tool_name: 工具名。
            args: 工具参数 dict。
        """
        args_str = ", ".join(f"{k}={v!r}" for k, v in args.items())
        content = f"[bold]{tool_name}[/bold]({args_str})"
        self._console.print(Panel(content, title="工具调用", border_style="cyan"))

    def tool_result(self, tool_name: str, output: str, success: bool = True) -> None:
        """渲染工具结果（带成功/失败状态的面板）。

        Args:
            tool_name: 工具名。
            output: 工具输出文本（过长截断）。
            success: 是否成功。
        """
        display_output = output
        if len(output) > _MAX_TOOL_OUTPUT_DISPLAY:
            display_output = output[:_MAX_TOOL_OUTPUT_DISPLAY] + "..."
        style = "green" if success else "red"
        status = "成功" if success else "失败"
        title = f"{tool_name} [{status}]"
        self._console.print(
            Panel(display_output or "(无输出)", title=title, border_style=style)
        )

    def decision(self, kind: str, tool_name: str, reason: str) -> None:
        """渲染 Agent 决策。

        Args:
            kind: 决策类型（tool_call / stop / fail）。
            tool_name: 工具名（kind=tool_call 时使用）。
            reason: 决策理由。
        """
        if kind == "tool_call":
            content = f"调用工具 [bold]{tool_name}[/bold]\n理由：{reason}"
            self._console.print(Panel(content, title="决策", border_style="blue"))
        elif kind == "stop":
            content = f"任务完成\n理由：{reason}"
            self._console.print(Panel(content, title="决策", border_style="green"))
        else:  # fail
            content = f"无法完成\n理由：{reason}"
            self._console.print(Panel(content, title="决策", border_style="red"))

    def run_started(self, goal: str) -> None:
        """渲染任务开始。

        Args:
            goal: 任务目标。
        """
        self._console.print(
            Panel(f"开始执行任务：{goal}", title="任务开始", border_style="green")
        )

    def run_completed(self, steps: int, time_used: float, tokens: int = 0) -> None:
        """渲染任务完成统计。

        Args:
            steps: 执行步数。
            time_used: 耗时（秒）。
            tokens: token 用量（0 时不展示）。
        """
        stats: dict[str, str] = {"步数": str(steps), "耗时": f"{time_used}s"}
        if tokens:
            stats["Token"] = str(tokens)
        self.stats_panel(stats, title="任务完成")

    def run_failed(self, reason: str) -> None:
        """渲染任务失败。

        Args:
            reason: 失败原因。
        """
        self._console.print(
            Panel(f"失败原因：{reason}", title="任务失败", border_style="red")
        )

    def stats_panel(self, stats: dict[str, str], *, title: str = "统计") -> None:
        """渲染统计面板（表格形式）。

        Args:
            stats: 统计项 dict，键为指标名，值为指标值。
            title: 面板标题。
        """
        t = Table(title=title, show_header=True, header_style="bold")
        t.add_column("指标")
        t.add_column("值")
        for k, v in stats.items():
            t.add_row(k, str(v))
        self._console.print(t)


class RichEventFormatter:
    """事件格式化器：把 Event 转为 rich renderable。

    每种事件类型对应一个格式化方法，方法返回 rich renderable
    （Panel / Table / Text 等），可被 Console.print 直接消费。
    未识别的事件类型返回通用 Text。
    """

    def format(self, event: Event) -> RenderableType:
        """格式化事件为 rich renderable。"""
        handler = self._handlers.get(event.event_type)
        if handler is not None:
            return handler(self, event)
        return self._format_default(event)

    # ------------------------------------------------------------
    # 各事件类型的格式化方法
    # ------------------------------------------------------------

    def _format_run_started(self, event: Event) -> RenderableType:
        goal = event.payload.get("goal", "") or event.payload.get("intent", "")
        text = f"开始执行任务：{goal}" if goal else "任务开始"
        return Panel(Text(text), title="任务开始", border_style="green")

    def _format_run_completed(self, event: Event) -> RenderableType:
        steps = event.payload.get("steps", "")
        time_used = event.payload.get("time_used", "")
        tokens = event.payload.get("tokens", "")
        t = Table(title="任务完成", show_header=True, header_style="bold")
        t.add_column("指标")
        t.add_column("值")
        if steps != "":
            t.add_row("步数", str(steps))
        if time_used != "":
            t.add_row("耗时", f"{time_used}s")
        if tokens != "" and tokens != 0:
            t.add_row("Token", str(tokens))
        return t

    def _format_run_failed(self, event: Event) -> RenderableType:
        reason = event.payload.get("reason", "未知原因")
        return Panel(Text(f"失败原因：{reason}"), title="任务失败", border_style="red")

    def _format_run_cancelled(self, event: Event) -> RenderableType:
        reason = event.payload.get("reason", "未知原因")
        return Panel(Text(f"取消原因：{reason}"), title="任务取消", border_style="yellow")

    def _format_agent_decision(self, event: Event) -> RenderableType:
        kind = event.payload.get("action_kind", "")
        tool = event.payload.get("tool_name", "")
        reason = event.payload.get("reason", "")
        if kind == "tool_call" and tool:
            content = f"调用工具 {tool}\n理由：{reason}" if reason else f"调用工具 {tool}"
            return Panel(Text(content), title="决策", border_style="blue")
        if kind == "stop":
            content = f"任务完成\n理由：{reason}" if reason else "任务完成"
            return Panel(Text(content), title="决策", border_style="green")
        if kind == "fail":
            content = f"无法完成\n理由：{reason}" if reason else "无法完成"
            return Panel(Text(content), title="决策", border_style="red")
        return Panel(Text(str(kind)), title="决策", border_style="blue")

    def _format_tool_called(self, event: Event) -> RenderableType:
        tool = event.payload.get("tool_name", "?")
        args = event.payload.get("args", {})
        args_str = ", ".join(f"{k}={v!r}" for k, v in args.items())
        content = f"{tool}({args_str})" if args_str else f"{tool}()"
        return Panel(Text(content), title="工具调用", border_style="cyan")

    def _format_tool_result(self, event: Event) -> RenderableType:
        tool = event.payload.get("tool_name", "?")
        success = event.payload.get("success", True)
        output = str(event.payload.get("output", ""))
        if len(output) > _MAX_TOOL_OUTPUT_DISPLAY:
            output = output[:_MAX_TOOL_OUTPUT_DISPLAY] + "..."
        style = "green" if success else "red"
        status = "成功" if success else "失败"
        title = f"{tool} [{status}]"
        return Panel(Text(output) if output else Text("(无输出)"), title=title, border_style=style)

    def _format_task_decomposed(self, event: Event) -> RenderableType:
        goal = event.payload.get("goal", "")
        count = event.payload.get("feature_count", 0)
        return Panel(
            Text(f"目标「{goal}」分解为 {count} 个功能项"),
            title="任务分解",
            border_style="magenta",
        )

    def _format_subagent_dispatched(self, event: Event) -> RenderableType:
        feature = event.payload.get("feature_id", "?")
        desc = event.payload.get("description", "")
        return Panel(
            Text(f"子任务 {feature}: {desc}"),
            title="子任务派发",
            border_style="magenta",
        )

    def _format_subagent_completed(self, event: Event) -> RenderableType:
        feature = event.payload.get("feature_id", "?")
        status = event.payload.get("status", "?")
        complete = event.payload.get("is_complete", False)
        mark = "成功" if complete else "失败"
        return Panel(
            Text(f"{feature} 状态={status} [{mark}]"),
            title="子任务完成",
            border_style="magenta",
        )

    def _format_progress_updated(self, event: Event) -> RenderableType:
        done = event.payload.get("done", "")
        total = event.payload.get("total", "")
        return Text(f"进度：{done}/{total}")

    def _format_token_streamed(self, event: Event) -> RenderableType:
        """格式化 Token 流式事件为纯文本。

        _render_event 对 TOKEN_STREAMED 特殊处理（end="" 增量追加），
        这里只返回原始文本 chunk，不加面板/颜色修饰。

        Args:
            event: TOKEN_STREAMED 事件，payload 含 text 字段。

        Returns:
            含文本 chunk 的 Text 对象。
        """
        return Text(event.payload.get("text", ""))

    def _format_error(self, event: Event) -> RenderableType:
        msg = event.payload.get("message", "")
        return Panel(Text(msg), title="错误", border_style="red")

    def _format_default(self, event: Event) -> RenderableType:
        return Text(f"[{event.event_type.value}] seq={event.sequence}")

    # 处理器表（类构造后绑定）
    _handlers: dict[EventType, Callable[["RichEventFormatter", Event], RenderableType]] = {}


# 初始化处理器表（类定义后填充）
RichEventFormatter._handlers = {
    EventType.RUN_STARTED: RichEventFormatter._format_run_started,
    EventType.RUN_COMPLETED: RichEventFormatter._format_run_completed,
    EventType.RUN_FAILED: RichEventFormatter._format_run_failed,
    EventType.RUN_CANCELLED: RichEventFormatter._format_run_cancelled,
    EventType.AGENT_DECISION: RichEventFormatter._format_agent_decision,
    EventType.TOOL_CALLED: RichEventFormatter._format_tool_called,
    EventType.TOOL_RESULT: RichEventFormatter._format_tool_result,
    EventType.TASK_DECOMPOSED: RichEventFormatter._format_task_decomposed,
    EventType.SUBAGENT_DISPATCHED: RichEventFormatter._format_subagent_dispatched,
    EventType.SUBAGENT_COMPLETED: RichEventFormatter._format_subagent_completed,
    EventType.PROGRESS_UPDATED: RichEventFormatter._format_progress_updated,
    EventType.TOKEN_STREAMED: RichEventFormatter._format_token_streamed,
    EventType.ERROR: RichEventFormatter._format_error,
}


class _SpinnerLike(Protocol):
    """推理等待指示器接口（便于测试注入伪实现）。"""

    @property
    def is_running(self) -> bool:
        """是否正在运行。"""
        ...

    def start(self) -> None:
        """启动指示器（幂等）。"""
        ...

    def stop(self) -> None:
        """停止指示器（幂等）。"""
        ...


class _ThinkingDisplay:
    """动态渲染 spinner + 已耗时秒数。

    Live 刷新时调用 __rich__，每次重新计算 elapsed 秒数并更新 spinner 文本。
    """

    def __init__(self, start_time: float, text: str, spinner_name: str) -> None:
        self._start_time = start_time
        self._base_text = text
        self._spinner = RichSpinner(spinner_name, text=f"{text} 0.0s")

    def __rich__(self) -> RenderableType:
        elapsed = time.monotonic() - self._start_time
        self._spinner.text = f"{self._base_text} {elapsed:.1f}s"
        return self._spinner


class SpinnerController:
    """推理等待指示器：模型思考期间显示 spinner + 已耗时秒数。

    基于 rich.live.Live 实现，transient=True 使 spinner 停止后输出被清除。
    生命周期：start() 启动 → stop() 停止（均幂等）。
    异常安全：start/stop 不抛异常（与 RichRenderer 的渲染异常处理一致）。

    使用示例：
        ctrl = SpinnerController(console)
        ctrl.start()  # 模型开始思考
        # ... 等待模型返回 ...
        ctrl.stop()   # 模型返回，清除 spinner
    """

    def __init__(
        self,
        console: Console,
        *,
        text: str = "Thinking...",
        spinner_name: str = "dots",
    ) -> None:
        """初始化指示器。

        Args:
            console: rich Console 实例（通常来自 Display.console）。
            text: 显示文本前缀（耗时秒数自动追加）。
            spinner_name: rich spinner 样式名（dots / line / arc 等）。
        """
        self._console = console
        self._text = text
        self._spinner_name = spinner_name
        self._live: Live | None = None
        self._start_time: float = 0.0

    @property
    def is_running(self) -> bool:
        """是否正在运行。"""
        return self._live is not None

    def start(self) -> None:
        """启动 spinner（幂等，已在运行则忽略）。

        异常被捕获，不传播（与渲染器异常处理一致）。
        """
        if self._live is not None:
            return
        try:
            self._start_time = time.monotonic()
            self._live = Live(
                _ThinkingDisplay(self._start_time, self._text, self._spinner_name),
                console=self._console,
                refresh_per_second=8,
                transient=True,
            )
            self._live.start()
        except Exception:
            self._live = None

    def stop(self) -> None:
        """停止 spinner（幂等，未运行则忽略）。

        异常被捕获，不传播。停止后 Live 输出被清除（transient=True）。
        """
        if self._live is None:
            return
        try:
            self._live.stop()
        except Exception:
            pass
        finally:
            self._live = None


class RichRenderer:
    """流式渲染器：订阅事件流，用 RichEventFormatter + Display 实时渲染。

    工作流程：
    1. 创建时绑定 EventBus，注入 QueueConsumer
    2. start() 启动后台消费任务，从队列读取事件并格式化输出到 Display
    3. 主流程发布事件，渲染器实时输出
    4. 收到终态事件或调用 stop() 时停止后台任务

    与 stream.py 的 StreamingRenderer 平行，区别：
    - 使用 RichEventFormatter（返回 rich renderable）而非 EventFormatter（返回字符串）
    - 输出到 Display.console 而非 output_callback
    """

    def __init__(
        self,
        bus: EventBus,
        *,
        display: Display | None = None,
        formatter: RichEventFormatter | None = None,
        rendered_types: frozenset[EventType] | None = None,
        queue_maxsize: int = 256,
        enable_spinner: bool = True,
        spinner: _SpinnerLike | None = None,
    ) -> None:
        """初始化 Rich 渲染器。

        Args:
            bus: 事件总线。
            display: 展示层，None 时创建默认 Display。
            formatter: 事件格式化器，None 时使用默认 RichEventFormatter。
            rendered_types: 渲染的事件类型集合，None 时使用默认集合。
            queue_maxsize: 内部队列最大容量。
            enable_spinner: 是否启用推理等待指示器。True 时在模型思考期间
                （TOOL_RESULT / RUN_STARTED 之后）显示 spinner。默认 True。
            spinner: 注入的指示器实例（用于测试）。None 且 enable_spinner=True 时
                创建默认 SpinnerController。
        """
        self._bus = bus
        self._display = display or Display()
        self._formatter = formatter or RichEventFormatter()
        self._rendered_types = rendered_types or DEFAULT_RENDERED_TYPES
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=queue_maxsize)
        self._consumer = QueueConsumer(self._queue)
        self._unsubscribe: Callable[[], None] | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopped = asyncio.Event()
        self._rendered_count = 0
        # 推理等待指示器
        if enable_spinner:
            self._spinner: _SpinnerLike | None = (
                spinner if spinner is not None else SpinnerController(self._display.console)
            )
        else:
            self._spinner = None

    # ------------------------------------------------------------
    # 公开属性
    # ------------------------------------------------------------

    @property
    def display(self) -> Display:
        """返回关联的展示层。"""
        return self._display

    @property
    def formatter(self) -> RichEventFormatter:
        """返回事件格式化器。"""
        return self._formatter

    @property
    def rendered_count(self) -> int:
        """返回已渲染的事件数。"""
        return self._rendered_count

    def is_running(self) -> bool:
        """是否正在运行（后台任务未结束）。"""
        return self._task is not None and not self._task.done()

    # ------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------

    async def start(self) -> None:
        """启动后台渲染任务。幂等。"""
        if self._task is not None:
            return
        if self._unsubscribe is None:
            self._unsubscribe = self._bus.subscribe(self._consumer.consume)
        self._stopped.clear()
        self._task = asyncio.create_task(self._render_loop())

    async def stop(self) -> None:
        """停止后台渲染任务并等待结束。幂等。"""
        if self._task is None:
            return
        self._stopped.set()
        # 先停止 spinner（避免 Live 线程与渲染循环竞争输出）
        if self._spinner is not None and self._spinner.is_running:
            self._spinner.stop()
        try:
            await asyncio.wait_for(self._task, timeout=2.0)
        except asyncio.TimeoutError:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        except asyncio.CancelledError:
            pass
        finally:
            self._task = None

    def close(self) -> None:
        """关闭渲染器：注销订阅。"""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    # ------------------------------------------------------------
    # 后台渲染循环
    # ------------------------------------------------------------

    async def _render_loop(self) -> None:
        """后台渲染循环：从队列读取事件并输出。

        spinner 逻辑：
        - 收到事件时先停止 spinner（模型已返回结果）
        - 渲染事件后，若事件类型属于 _SPINNER_START_TYPES 则启动 spinner（模型开始思考）
        - LOG 事件不停止 spinner（compaction 日志可能在思考期间发生）
        """
        while True:
            if self._stopped.is_set() and self._queue.empty():
                break
            try:
                event = await asyncio.wait_for(self._queue.get(), timeout=0.1)
            except asyncio.TimeoutError:
                if self._stopped.is_set():
                    break
                continue
            except asyncio.CancelledError:
                break

            # 收到事件：先停止 spinner（LOG 事件除外）
            if (
                self._spinner is not None
                and self._spinner.is_running
                and event.event_type not in _SPINNER_IGNORE_STOP_TYPES
            ):
                self._spinner.stop()

            self._render_event(event)

            if event.event_type in TERMINAL_EVENT_TYPES:
                break

            # 渲染后：若事件类型触发 spinner 则启动（模型开始思考）
            if (
                self._spinner is not None
                and event.event_type in _SPINNER_START_TYPES
            ):
                self._spinner.start()

    def _render_event(self, event: Event) -> None:
        """渲染单个事件。

        不在渲染集合中的事件跳过。渲染异常被捕获，避免影响主流程。

        TOKEN_STREAMED 特殊处理：增量追加文本 chunk，使用 end="" 不换行，
        使连续多个 chunk 拼接成完整文本输出（与 _format_token_streamed 配合）。
        """
        # TOKEN_STREAMED 特殊处理：增量追加文本，不换行
        if event.event_type == EventType.TOKEN_STREAMED:
            text = event.payload.get("text", "")
            if text:
                try:
                    self._display.console.print(text, end="")
                    self._rendered_count += 1
                except Exception:
                    # 渲染异常不影响主流程
                    pass
            return
        if event.event_type not in self._rendered_types:
            return
        try:
            renderable = self._formatter.format(event)
            self._display.console.print(renderable)
            self._rendered_count += 1
        except Exception:
            # 渲染异常不影响主流程
            pass

    # ------------------------------------------------------------
    # 同步渲染（用于测试与离线回放）
    # ------------------------------------------------------------

    def render_now(self, event: Event) -> None:
        """同步渲染单个事件（不经队列）。

        用于测试与离线回放，不依赖后台任务。

        Args:
            event: 待渲染的事件。
        """
        self._render_event(event)
