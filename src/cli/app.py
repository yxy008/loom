"""交互式命令行入口。

对应 spec SubTask 14.1：实现交互式命令行界面（输入任务、展示过程）。

设计依据：
- CLI 不直接耦合 AgentLoop/Orchestrator 实现，通过 TaskRunner Protocol 注入
- 任务执行通过事件流对外暴露过程：CLI 订阅事件流，实时渲染
- 取消信号统一由 CancelController 管理：Ctrl+C 触发协作式取消
- 命令系统：/exit /quit /cancel /help /status，其余输入视为任务

REPL 流程：
1. 显示提示符，读取用户输入
2. 输入为空 → 继续读取
3. 输入以 / 开头 → 执行命令
4. 否则 → 视为任务，调用 TaskRunner 执行
5. 任务执行中：流式渲染事件 + 响应取消信号
6. 任务结束：输出结果摘要，回到步骤 1

使用示例：
    runner = MyTaskRunner()  # 实现 TaskRunner Protocol
    app = CLIApp(runner=runner)
    asyncio.run(app.run())
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Protocol, runtime_checkable

from src.agent.plan_mode import PlanManager
from src.agent.types import Observation
from src.cli.cancel import CancelController, CancelRequested
from src.cli.display import Display, RichRenderer
from src.cli.input_handler import InputHandler
from src.cli.stream import EventFormatter, StreamingRenderer
from src.contract.types import TaskContract
from src.events.bus import EventBus
from src.events.types import Event, EventType, RunContext
from src.mcp import MCPClient, MCPError, MCPToolDef, MCPToolWrapper
from src.security.permission_mode import PermissionMode, PermissionModeManager
from src.session.types import Session


# ============================================================
# 任务运行器协议
# ============================================================


@dataclass
class RunResult:
    """任务运行结果。

    由 TaskRunner.run 返回，描述任务执行结果。
    CLIApp 用此结果输出最终摘要。

    属性说明：
    - run_id: 运行实例 ID
    - session_id: 会话 ID
    - is_complete: 是否真正完成（契约验收通过）
    - is_cancelled: 是否被取消
    - failure_reason: 失败原因（失败时填写）
    - summary: 结果摘要（如步数、耗时）
    """

    run_id: str
    session_id: str
    is_complete: bool = False
    is_cancelled: bool = False
    failure_reason: str | None = None
    summary: dict[str, Any] = field(default_factory=dict)

    @property
    def is_success(self) -> bool:
        """是否成功完成。"""
        return self.is_complete and not self.is_cancelled

    def status_label(self) -> str:
        """返回状态标签（用于 CLI 输出）。"""
        if self.is_cancelled:
            return "CANCELLED"
        if self.is_complete:
            return "COMPLETED"
        return "FAILED"


@runtime_checkable
class TaskRunner(Protocol):
    """任务运行器协议。

    CLIApp 依赖此协议，不直接耦合 AgentLoop/Orchestrator。
    实现方负责：
    - 构造 TaskContract 与 Session
    - 执行任务并发布事件到 EventBus
    - 响应取消信号（通过 check_cancelled 或 is_cancelled）
    - 返回 RunResult
    """

    async def run(
        self,
        user_input: str,
        bus: EventBus,
        cancel: CancelController,
    ) -> RunResult:
        """执行用户任务。

        Args:
            user_input: 用户原始输入。
            bus: 事件总线，运行器应发布事件到此总线。
            cancel: 取消控制器，运行器应在检查点调用 check_cancelled。

        Returns:
            RunResult 描述执行结果。
        """
        ...


# ============================================================
# CLI 命令枚举
# ============================================================


class CLICommand(Enum):
    """CLI 内置命令。"""

    EXIT = "exit"
    QUIT = "quit"
    CANCEL = "cancel"
    HELP = "help"
    STATUS = "status"
    HISTORY = "history"
    MODEL = "model"
    SKILLS = "skills"
    PLUGINS = "plugins"
    COMPACT = "compact"
    CLEAR = "clear"
    TASKS = "tasks"
    TOOLS = "tools"
    CONFIG = "config"
    CONTEXT = "context"
    PLAN = "plan"
    PERMISSION = "permission"
    MCP = "mcp"
    RESUME = "resume"
    CHECKPOINT = "checkpoint"


# 命令到枚举的映射（含别名）
# 仅匹配命令头（如 /model switch openai 中的 /model），参数由处理函数解析
COMMAND_ALIASES: dict[str, CLICommand] = {
    "/exit": CLICommand.EXIT,
    "/quit": CLICommand.QUIT,
    "/q": CLICommand.QUIT,
    "/cancel": CLICommand.CANCEL,
    "/help": CLICommand.HELP,
    "/h": CLICommand.HELP,
    "/?": CLICommand.HELP,
    "/status": CLICommand.STATUS,
    "/history": CLICommand.HISTORY,
    "/model": CLICommand.MODEL,
    "/skills": CLICommand.SKILLS,
    "/skill": CLICommand.SKILLS,
    "/plugins": CLICommand.PLUGINS,
    "/plugin": CLICommand.PLUGINS,
    "/compact": CLICommand.COMPACT,
    "/clear": CLICommand.CLEAR,
    "/cls": CLICommand.CLEAR,
    "/tasks": CLICommand.TASKS,
    "/tools": CLICommand.TOOLS,
    "/tool": CLICommand.TOOLS,
    "/config": CLICommand.CONFIG,
    "/cfg": CLICommand.CONFIG,
    "/context": CLICommand.CONTEXT,
    "/plan": CLICommand.PLAN,
    "/permission": CLICommand.PERMISSION,
    "/perm": CLICommand.PERMISSION,
    "/mcp": CLICommand.MCP,
    "/resume": CLICommand.RESUME,
    "/checkpoint": CLICommand.CHECKPOINT,
    "/cp": CLICommand.CHECKPOINT,
}


# ============================================================
# CLIApp 主类
# ============================================================


class CLIApp:
    """交互式命令行应用。

    REPL 循环：读取输入 → 解析命令/任务 → 执行 → 渲染输出 → 重复。

    属性说明：
    - runner: 任务运行器
    - bus: 事件总线
    - cancel: 取消控制器
    - renderer: 流式渲染器
    - input_callback: 输入回调（默认懒构造 InputHandler/prompt_toolkit，便于测试注入）
    - output_callback: 输出回调（默认 print，便于测试注入）
    """

    PROMPT = "loom> "
    WELCOME = (
        "Coding Agent Loom CLI\n"
        "输入任务开始执行，输入 /help 查看命令，输入 /exit 退出"
    )

    def __init__(
        self,
        runner: TaskRunner,
        *,
        bus: EventBus | None = None,
        cancel: CancelController | None = None,
        formatter: EventFormatter | None = None,
        input_callback: Callable[[str], str] | None = None,
        output_callback: Callable[[str], None] | None = None,
        project_id: str = "loom",
        plan_manager: PlanManager | None = None,
        permission_mode_manager: PermissionModeManager | None = None,
        display: Display | None = None,
        checkpoint_manager: Any = None,
        session_id: str | None = None,
    ) -> None:
        """初始化 CLI 应用。

        Args:
            runner: 任务运行器。
            bus: 事件总线，None 时创建新实例。
            cancel: 取消控制器，None 时创建新实例。
            formatter: 事件格式化器，None 时使用默认。
            input_callback: 输入回调，None 时懒构造 InputHandler（prompt_toolkit），
                在首次读取输入时初始化，获得历史记录、多行编辑、路径补全等增强体验。
                测试时可注入 lambda 提供假输入，避免触发真实终端交互。
            output_callback: 输出回调，None 时使用 print。
            project_id: 项目标识，用于生成 session_id。
            plan_manager: Plan 模式管理器。None 时创建新实例。
                /plan 命令操作此实例。若 runner 暴露 set_plan_manager
                方法，会自动注入到 runner 的 decider。
            permission_mode_manager: 权限模式管理器。None 时创建新实例。
                /permission 命令操作此实例。
            display: Rich 展示层。非 None 时事件渲染与结果摘要走 Rich 路径
                （Panel/Table/Syntax），None 时回退到纯文本 output_callback。
            checkpoint_manager: 检查点管理器（CheckpointManager）。
                4.2 新增：非 None 时 /resume 和 /checkpoint 命令可用，
                支持对话持久化与恢复。None 时这两个命令提示不可用。
            session_id: 当前会话 ID。用于 /checkpoint 保存与 /resume 查找。
                None 时使用默认 session_id。
        """
        self._runner = runner
        self._bus = bus or EventBus()
        self._cancel = cancel or CancelController()
        self._formatter = formatter or EventFormatter()
        # 输入回调：注入时直接使用；未注入时懒构造 InputHandler（prompt_toolkit）
        # 懒构造避免在测试环境（无真实终端）中构造 PromptSession
        self._input_callback: Callable[[str], str] | None = input_callback
        self._default_handler: InputHandler | None = None
        self._output: Callable[[str], None] = output_callback or print
        self._display = display
        self._project_id = project_id
        # 上次运行结果（供 /status 查询）
        self._last_result: RunResult | None = None
        # 当前会话序列号（用于生成 session_id）
        self._session_seq = 0
        # Plan 模式管理器（/plan 命令操作此实例）
        self._plan_manager: PlanManager = plan_manager or PlanManager()
        # 权限模式管理器（/permission 命令操作此实例）
        self._permission_mode_manager: PermissionModeManager = (
            permission_mode_manager or PermissionModeManager()
        )
        # 4.2 对话持久化：检查点管理器与会话 ID
        self._checkpoint_manager = checkpoint_manager
        self._session_id = session_id
        # 尝试把 plan_manager 注入到 runner 的 decider（若可能）
        self._inject_plan_manager_to_runner()

    # ------------------------------------------------------------
    # 公开属性
    # ------------------------------------------------------------

    @property
    def bus(self) -> EventBus:
        """返回事件总线。"""
        return self._bus

    @property
    def cancel(self) -> CancelController:
        """返回取消控制器。"""
        return self._cancel

    @property
    def last_result(self) -> RunResult | None:
        """返回上次任务运行结果。"""
        return self._last_result

    @property
    def plan_manager(self) -> PlanManager:
        """返回 Plan 模式管理器。"""
        return self._plan_manager

    @property
    def permission_mode_manager(self) -> PermissionModeManager:
        """返回权限模式管理器。"""
        return self._permission_mode_manager

    def _inject_plan_manager_to_runner(self) -> None:
        """尝试把 plan_manager 注入到 runner 的 decider。

        若 runner 暴露 decider 属性，且 decider 暴露 set_plan_manager 方法，
        则注入当前 plan_manager。否则跳过（保持 runner 原有行为）。
        """
        decider = self._get_runner_attr("decider")
        if decider is None:
            return
        setter = getattr(decider, "set_plan_manager", None)
        if callable(setter):
            setter(self._plan_manager)

    # ------------------------------------------------------------
    # REPL 主循环
    # ------------------------------------------------------------

    async def run(self) -> None:
        """启动 REPL 主循环。

        用户输入 /exit 或 /quit 时退出。
        """
        self._output(self.WELCOME)
        # 注册 Ctrl+C 信号处理（主线程）
        self._cancel.register_signal_handler()
        # 初始化 MCP：连接所有已注册的 stdio 服务器、发现工具、注册到 registry
        # MCP 连接失败不阻断启动，只输出警告
        await self._init_mcp()

        try:
            while True:
                try:
                    user_input = await self._input_with_prompt()
                except (EOFError, KeyboardInterrupt):
                    # Ctrl+D 或被中断，退出
                    self._output("")
                    break

                if not user_input.strip():
                    continue

                should_exit = await self._dispatch(user_input)
                if should_exit:
                    break
        finally:
            self._cancel.unregister_signal_handler()
            # 断开所有 MCP 服务器连接，清理子进程
            await self._shutdown_mcp()
            self._output("再见")

    async def run_once(self, user_input: str) -> RunResult:
        """执行单次任务（不走 REPL，便于测试与脚本调用）。

        Args:
            user_input: 用户任务输入。

        Returns:
            RunResult 执行结果。
        """
        result = await self._execute_task(user_input)
        self._last_result = result
        return result

    # ------------------------------------------------------------
    # 输入分发
    # ------------------------------------------------------------

    async def _input_with_prompt(self) -> str:
        """带提示符读取输入。

        优先使用注入的 input_callback；未注入时懒构造 InputHandler
        （prompt_toolkit），获得历史记录、多行编辑、路径补全等增强体验。

        此方法为 async：因为 CLIApp.run 已在事件循环中，InputHandler 必须
        走 prompt_async 路径（同步 prompt 内部会再调 asyncio.run 冲突）。
        注入的 input_callback 仍为同步 callable（测试用 lambda），直接调用。
        """
        if self._input_callback is not None:
            return self._input_callback(self.PROMPT)
        if self._default_handler is None:
            self._default_handler = InputHandler()
        return await self._default_handler.prompt_async(self.PROMPT)

    async def _dispatch(self, user_input: str) -> bool:
        """分发用户输入。

        Returns:
            True 表示应退出 REPL，False 表示继续。
        """
        stripped = user_input.strip()
        if stripped.startswith("/"):
            return await self._handle_command(stripped)
        # 非命令：视为任务
        result = await self._execute_task(stripped)
        self._last_result = result
        self._print_result_summary(result)
        return False

    # ------------------------------------------------------------
    # 命令处理
    # ------------------------------------------------------------

    async def _handle_command(self, command_line: str) -> bool:
        """处理命令。

        支持带参数的命令：/model switch openai、/compact 100 等。
        命令头（第一个 token）映射到 CLICommand，剩余作为参数传入处理函数。

        Returns:
            True 表示应退出 REPL，False 表示继续。
        """
        # 拆分命令头与参数
        parts = command_line.split(maxsplit=1)
        head = parts[0].lower()
        args_str = parts[1] if len(parts) > 1 else ""

        command = COMMAND_ALIASES.get(head)
        if command is None:
            self._output(f"未知命令：{command_line}（输入 /help 查看可用命令）")
            return False

        if command in (CLICommand.EXIT, CLICommand.QUIT):
            return True
        if command is CLICommand.CANCEL:
            self._handle_cancel_command()
            return False
        if command is CLICommand.HELP:
            self._print_help()
            return False
        if command is CLICommand.STATUS:
            self._print_status()
            return False
        if command is CLICommand.HISTORY:
            self._print_history()
            return False
        if command is CLICommand.MODEL:
            self._handle_model_command(args_str)
            return False
        if command is CLICommand.SKILLS:
            self._handle_skills_command(args_str)
            return False
        if command is CLICommand.PLUGINS:
            self._handle_plugins_command(args_str)
            return False
        if command is CLICommand.COMPACT:
            await self._handle_compact_command(args_str)
            return False
        if command is CLICommand.CLEAR:
            self._handle_clear_command(args_str)
            return False
        if command is CLICommand.TASKS:
            self._handle_tasks_command(args_str)
            return False
        if command is CLICommand.TOOLS:
            self._handle_tools_command(args_str)
            return False
        if command is CLICommand.CONFIG:
            self._handle_config_command(args_str)
            return False
        if command is CLICommand.CONTEXT:
            self._handle_context_command(args_str)
            return False
        if command is CLICommand.PLAN:
            self._handle_plan_command(args_str)
            return False
        if command is CLICommand.PERMISSION:
            self._handle_permission_command(args_str)
            return False
        if command is CLICommand.MCP:
            await self._handle_mcp_command(args_str)
            return False
        if command is CLICommand.RESUME:
            await self._handle_resume_command(args_str)
            return False
        if command is CLICommand.CHECKPOINT:
            await self._handle_checkpoint_command(args_str)
            return False
        return False

    def _handle_cancel_command(self) -> None:
        """处理 /cancel 命令。"""
        if not self._cancel.is_cancelled:
            self._cancel.request_cancel(reason="用户通过 /cancel 命令取消")
            self._output("已请求取消当前任务")
        else:
            self._output("任务已在取消中")

    def _print_help(self) -> None:
        """输出帮助信息。"""
        help_text = (
            "可用命令：\n"
            "\n"
            "[会话控制]\n"
            "  /exit, /quit, /q   退出 CLI\n"
            "  /cancel            取消当前任务\n"
            "  /clear, /cls       清空屏幕\n"
            "  /clear history     清除对话历史（ContextWindow）\n"
            "\n"
            "[状态查询]\n"
            "  /status            查看上次任务状态\n"
            "  /history           查看事件历史\n"
            "  /tasks             查看会话任务列表\n"
            "\n"
            "[模型与配置]\n"
            "  /model             查看当前模型配置\n"
            "  /model list        列出已注册的 Provider\n"
            "  /model switch <p>  切换到指定 Provider（如 openai/anthropic/http）\n"
            "  /model role <r>    切换模型角色（primary/secondary）\n"
            "  /config            查看完整运行配置\n"
            "\n"
            "[工具与扩展]\n"
            "  /tools             列出已注册的工具\n"
            "  /tools <name>      查看指定工具的 schema\n"
            "  /skills            列出已加载的 Skills\n"
            "  /skills reload     重新加载 Skills\n"
            "  /plugins           列出已加载的 Plugins\n"
            "\n"
            "[上下文管理]\n"
            "  /compact           压缩当前会话上下文\n"
            "  /compact <n>       保留最近 n 条观察，压缩其余\n"
            "  /context           查看项目级上下文（LOOM.md 内容预览）\n"
            "  /resume [cp_id]    从 checkpoint 恢复对话历史\n"
            "  /checkpoint [label] 手动保存当前对话历史到 checkpoint\n"
            "\n"
            "[Plan 模式与权限]\n"
            "  /plan              切换 Plan 模式开关\n"
            "  /plan on           启用 Plan 模式\n"
            "  /plan off          禁用 Plan 模式\n"
            "  /plan show         查看当前计划\n"
            "  /plan approve      批准当前计划\n"
            "  /plan reject <r>   拒绝当前计划（可附原因）\n"
            "  /plan clear        清除当前计划\n"
            "  /permission        查看当前权限模式\n"
            "  /permission list   列出所有权限模式\n"
            "  /permission set <m> 设置权限模式\n"
            "\n"
            "[MCP 外部工具]\n"
            "  /mcp               列出已注册的 MCP 服务器与工具\n"
            "  /mcp servers       列出所有 MCP 服务器（含连接状态）\n"
            "  /mcp tools         列出所有已发现的 MCP 工具\n"
            "  /mcp connect <name> 连接指定 MCP 服务器\n"
            "  /mcp disconnect <name> 断开指定 MCP 服务器\n"
            "\n"
            "[帮助]\n"
            "  /help, /h, /?      查看帮助\n"
            "\n"
            "其他输入视为任务描述，按回车提交"
        )
        self._output(help_text)

    def _print_status(self) -> None:
        """输出上次任务状态。"""
        if self._last_result is None:
            self._output("暂无任务运行记录")
            return
        result = self._last_result
        lines = [
            f"运行 ID：{result.run_id}",
            f"会话 ID：{result.session_id}",
            f"状态：{result.status_label()}",
        ]
        if result.failure_reason:
            lines.append(f"失败原因：{result.failure_reason}")
        if result.summary:
            for key, value in result.summary.items():
                lines.append(f"{key}：{value}")
        self._output("\n".join(lines))

    def _print_history(self) -> None:
        """输出事件历史摘要。"""
        history = self._bus.history
        if not history:
            self._output("暂无事件历史")
            return
        summary = self._bus.summary()
        lines = [
            f"事件总数：{summary['total_events']}",
            f"已结束的运行：{', '.join(summary['terminated_runs']) or '无'}",
        ]
        by_type = summary["by_type"]
        if by_type:
            type_lines = [f"  {t}: {c}" for t, c in by_type.items()]
            lines.append("按类型统计：")
            lines.extend(type_lines)
        self._output("\n".join(lines))

    def _print_result_summary(self, result: RunResult) -> None:
        """输出任务结果摘要。有 Display 时走 Rich 统计面板，否则纯文本。"""
        if self._display is not None:
            self._render_result_summary_rich(result)
            return
        label = result.status_label()
        lines = [f"=== 任务结束 [{label}] ==="]
        if result.is_cancelled:
            lines.append("任务已被取消")
        elif result.is_complete:
            lines.append("任务已完成")
        elif result.failure_reason:
            lines.append(f"失败原因：{result.failure_reason}")
        if result.summary:
            for key, value in result.summary.items():
                lines.append(f"{key}：{value}")
        self._output("\n".join(lines))

    def _render_result_summary_rich(self, result: RunResult) -> None:
        """用 Rich 展示层渲染任务结果摘要。

        策略：
        - 完成：stats_panel 展示统计
        - 取消：warning 面板
        - 失败：error 面板 + 统计
        """
        display = self._display
        assert display is not None  # 调用方已保证
        if result.is_cancelled:
            display.warning(f"任务已被取消：{result.failure_reason or ''}")
            return
        if result.is_complete:
            stats = dict(result.summary) if result.summary else {}
            display.stats_panel(stats, title="任务完成")
            return
        # 失败
        reason = result.failure_reason or "未知原因"
        display.error(f"任务失败：{reason}")
        if result.summary:
            display.stats_panel(dict(result.summary), title="统计")

    # ------------------------------------------------------------
    # 扩展命令处理（/model /skills /plugins /compact /clear /tasks /tools /config）
    # ------------------------------------------------------------

    def _get_runner_attr(self, attr: str) -> Any:
        """安全获取 runner 上的属性，不存在时返回 None。"""
        return getattr(self._runner, attr, None)

    def _handle_model_command(self, args_str: str) -> None:
        """处理 /model 命令。

        子命令：
        - 无参数：显示当前模型配置
        - list：列出已注册的 Provider
        - switch <provider>：切换 Provider
        - role <primary|secondary>：切换模型角色
        """
        args = args_str.split() if args_str else []
        model_client = self._get_runner_attr("model_client")

        if not args:
            # 显示当前模型配置
            self._print_model_info(model_client)
            return

        sub = args[0].lower()
        if sub == "list":
            self._print_provider_list(model_client)
        elif sub == "switch" and len(args) >= 2:
            self._switch_provider(model_client, args[1])
        elif sub == "role" and len(args) >= 2:
            self._switch_model_role(model_client, args[1])
        else:
            self._output(
                "用法：\n"
                "  /model                查看当前模型\n"
                "  /model list           列出已注册 Provider\n"
                "  /model switch <name>  切换 Provider\n"
                "  /model role <role>    切换模型角色（primary/secondary）"
            )

    def _print_model_info(self, model_client: Any) -> None:
        """输出当前模型配置。"""
        if model_client is None:
            self._output("当前 runner 未暴露 model_client，无法查看模型配置")
            return
        config = getattr(model_client, "config", None)
        if config is None:
            self._output("无法读取模型配置")
            return
        primary = config.primary_model
        secondary = config.secondary_model
        lines = ["[当前模型配置]"]
        lines.append(f"主模型（primary）：")
        lines.append(f"  provider: {primary.provider}")
        lines.append(f"  name:     {primary.name}")
        lines.append(f"  model:    {primary.model}")
        lines.append(f"  base_url: {primary.base_url}")
        # 隐藏完整 API Key，只显示前 8 位
        masked = primary.api_key[:8] + "..." if primary.api_key else "(未设置)"
        lines.append(f"  api_key:  {masked}")
        if secondary is not None:
            lines.append(f"副模型（secondary）：")
            lines.append(f"  provider: {secondary.provider}")
            lines.append(f"  name:     {secondary.name}")
            lines.append(f"  model:    {secondary.model}")
            lines.append(f"  base_url: {secondary.base_url}")
        else:
            lines.append("副模型（secondary）：未配置")
        self._output("\n".join(lines))

    def _print_provider_list(self, model_client: Any) -> None:
        """输出已注册的 Provider 列表。"""
        if model_client is None:
            self._output("当前 runner 未暴露 model_client，无法查看 Provider")
            return
        registry = getattr(model_client, "registry", None) or getattr(
            model_client, "_registry", None
        )
        if registry is None:
            self._output("无法读取 Provider 注册表")
            return
        registered = list(registry.registered)
        if not registered:
            self._output("暂无已注册的 Provider")
            return
        lines = ["[已注册的 Provider]"]
        current_provider = ""
        config = getattr(model_client, "config", None)
        if config is not None:
            current_provider = config.primary_model.provider
        for name in registered:
            marker = " (当前)" if name == current_provider else ""
            lines.append(f"  - {name}{marker}")
        self._output("\n".join(lines))

    def _switch_provider(self, model_client: Any, provider_name: str) -> None:
        """切换主模型的 Provider。

        通过修改 model_client.config.primary_model.provider 实现。
        下次 request 时会使用新的 Provider。
        """
        if model_client is None:
            self._output("当前 runner 未暴露 model_client，无法切换 Provider")
            return
        registry = getattr(model_client, "registry", None) or getattr(
            model_client, "_registry", None
        )
        if registry is None:
            self._output("无法读取 Provider 注册表")
            return
        if not registry.has(provider_name):
            registered = ", ".join(registry.registered)
            self._output(
                f"未注册的 Provider：{provider_name}\n"
                f"已注册：{registered}"
            )
            return
        config = getattr(model_client, "config", None)
        if config is None:
            self._output("无法修改模型配置")
            return
        old = config.primary_model.provider
        config.primary_model.provider = provider_name
        self._output(f"主模型 Provider 已切换：{old} -> {provider_name}")

    def _switch_model_role(self, model_client: Any, role: str) -> None:
        """切换默认模型角色（primary/secondary）。"""
        if model_client is None:
            self._output("当前 runner 未暴露 model_client，无法切换角色")
            return
        role_lower = role.lower()
        if role_lower not in {"primary", "secondary"}:
            self._output(f"非法角色：{role}，合法值为 primary / secondary")
            return
        config = getattr(model_client, "config", None)
        if config is None:
            self._output("无法修改模型配置")
            return
        if role_lower == "secondary" and config.secondary_model is None:
            self._output("未配置副模型，无法切换到 secondary")
            return
        # 通过 decider 修改 model_role
        decider = self._get_runner_attr("decider")
        if decider is not None:
            old = getattr(decider, "model_role", None) or getattr(
                decider, "_model_role", "primary"
            )
            # 优先用公开属性，没有则用私有属性
            if hasattr(decider, "model_role"):
                decider.model_role = role_lower
            else:
                decider._model_role = role_lower  # noqa: SLF001
            self._output(f"模型角色已切换：{old} -> {role_lower}")
        else:
            self._output("无法访问 decider，切换失败")

    def _handle_skills_command(self, args_str: str) -> None:
        """处理 /skills 命令。

        子命令：
        - 无参数：列出已加载的 Skills
        - reload：重新加载 Skills
        """
        args = args_str.split() if args_str else []
        # SkillsLoader 不在 DefaultTaskRunner 中，这里给出占位实现
        if not args:
            self._output(
                "[Skills]\n"
                "当前未注入 SkillsLoader。\n"
                "Skills 通过 src/skills/loader.py 的 SkillsLoader 管理，"
                "可在启动时通过自定义 build_components 注入。"
            )
            return
        sub = args[0].lower()
        if sub == "reload":
            self._output("Skills 重新加载需要 SkillsLoader 实例，当前未注入")
        else:
            self._output(f"未知子命令：{sub}（可用：reload）")

    def _handle_plugins_command(self, args_str: str) -> None:
        """处理 /plugins 命令。"""
        self._output(
            "[Plugins]\n"
            "插件系统当前为占位实现，后续将支持：\n"
            "  - 加载外部工具插件\n"
            "  - 加载自定义 Skill 包\n"
            "  - 加载自定义 Provider\n"
            "当前已注册的工具可通过 /tools 查看。"
        )

    async def _handle_compact_command(self, args_str: str) -> None:
        """处理 /compact 命令。

        手动触发上下文压缩：
        - 从事件历史中重建观察列表（TOOL_RESULT 事件）
        - 应用微压缩清除旧工具结果
        - 观察数量超过阈值时触发全压缩（需注入 ModelClient）
        - 输出压缩前后的观察数量

        Args:
            args_str: 可选参数（保留兼容，当前未使用）。
        """
        # 从事件历史中重建观察列表
        observations = self._reconstruct_observations_from_history()
        before_count = len(observations)

        if before_count == 0:
            self._output("暂无观察历史，无需压缩")
            return

        compactor = self._get_runner_attr("compactor")
        if compactor is None:
            # 未注入 compactor，仅输出当前观察数量
            self._output(
                f"当前观察数量：{before_count}\n"
                "（当前 runner 未注入 compactor，无法执行压缩）"
            )
            return

        # 应用微压缩（原地修改 observations，不改变数量）
        compactor.micro_compact(observations)

        # 判断是否需要全压缩
        full_compacted = False
        if compactor.should_full_compact(observations):
            task_desc = self._extract_task_description_from_history()
            await compactor.full_compact(observations, task_desc)
            full_compacted = True

        after_count = len(observations)

        # 输出压缩结果
        lines = ["[上下文压缩]"]
        lines.append(f"压缩前观察数量：{before_count}")
        lines.append(f"压缩后观察数量：{after_count}")
        if full_compacted:
            removed = before_count - after_count
            lines.append(f"已触发全压缩：移除 {removed} 条旧观察并生成摘要")
        elif before_count != after_count:
            lines.append(f"已移除 {before_count - after_count} 条旧观察")
        else:
            lines.append("观察数量未变化（仅压缩旧工具结果内容）")
        self._output("\n".join(lines))

    def _reconstruct_observations_from_history(self) -> list[Observation]:
        """从事件历史中重建观察列表。

        把 TOOL_RESULT 事件的 payload 还原为 Observation 对象，
        用于 /compact 命令的手动压缩。

        Returns:
            重建的 Observation 列表（按事件发布顺序）。
        """
        observations: list[Observation] = []
        for event in self._bus.history:
            if event.event_type is not EventType.TOOL_RESULT:
                continue
            payload = event.payload or {}
            observations.append(
                Observation(
                    tool_name=str(payload.get("tool_name", "")),
                    success=bool(payload.get("success", False)),
                    output=str(payload.get("output", "")),
                    error=payload.get("error") or None,
                )
            )
        return observations

    def _extract_task_description_from_history(self) -> str:
        """从事件历史中提取任务描述（最近一次 RUN_STARTED 的 intent）。

        Returns:
            任务描述字符串，未找到时返回空字符串。
        """
        for event in reversed(self._bus.history):
            if event.event_type is EventType.RUN_STARTED:
                payload = event.payload or {}
                intent = payload.get("intent") or payload.get("goal")
                if isinstance(intent, str) and intent:
                    return intent
        return ""

    def _handle_clear_command(self, args_str: str = "") -> None:
        """处理 /clear 命令。

        4.2 扩展：支持 /clear history 子命令清除对话历史。
        - /clear：清空屏幕（保持原有行为）
        - /clear history：清除 decider 的对话历史（ContextWindow）

        Args:
            args_str: 参数字符串，支持 "history" 子命令。
        """
        args = args_str.strip().lower() if args_str else ""

        if args == "history":
            # 清除对话历史
            decider = self._get_runner_attr("decider")
            if decider is None:
                self._output("当前 runner 无 decider，无法清除对话历史")
                return
            window = getattr(decider, "context_window", None)
            if window is None:
                self._output("当前 decider 无 context_window，无需清除")
                return
            # 用空窗口替换（保留预算配置）
            from src.context.window import ContextWindow

            old_budget = getattr(window, "char_budget", 8000)
            old_token_budget = getattr(window, "token_budget", None)
            decider.context_window = ContextWindow(
                char_budget=old_budget, token_budget=old_token_budget
            )
            self._output("已清除对话历史")
            return

        # 默认：清空屏幕（保持原有行为）
        # ANSI 转义序列清屏，兼容大多数终端
        # 不使用 end 参数（_output 类型为 Callable[[str], None]）
        self._output("\033[2J\033[H")
        # 兼容 Windows：输出空行作为视觉分隔
        self._output("")

    # ------------------------------------------------------------
    # 4.2 对话持久化命令
    # ------------------------------------------------------------

    async def _handle_resume_command(self, args_str: str) -> None:
        """处理 /resume 命令：从 checkpoint 恢复对话历史。

        用法：
        - /resume {checkpoint_id}：恢复指定 checkpoint 的对话历史
        - /resume：恢复最近 checkpoint 的对话历史

        恢复的对话历史会替换 decider 当前的 context_window。

        Args:
            args_str: checkpoint_id 参数，为空时使用最近 checkpoint。
        """
        if self._checkpoint_manager is None:
            self._output("未配置 checkpoint_manager，/resume 不可用")
            return

        checkpoint_id = args_str.strip()
        if checkpoint_id:
            # 按 ID 加载
            checkpoint = self._checkpoint_manager.load_checkpoint(checkpoint_id)
            if checkpoint is None:
                self._output(f"checkpoint {checkpoint_id} 不存在")
                return
        else:
            # 使用最近 checkpoint
            session_id = self._session_id or ""
            checkpoint = self._checkpoint_manager.latest_checkpoint(session_id)
            if checkpoint is None:
                self._output("没有可恢复的 checkpoint")
                return

        # 恢复对话历史
        window = checkpoint.restore_conversation_window()
        if window is None:
            self._output(
                f"checkpoint {checkpoint.checkpoint_id} 无对话历史"
                "（可能是旧格式 checkpoint）"
            )
            return

        # 替换 decider 的 context_window
        decider = self._get_runner_attr("decider")
        if decider is None:
            self._output("当前 runner 无 decider，无法恢复对话历史")
            return

        decider.context_window = window
        self._output(
            f"已从 checkpoint {checkpoint.checkpoint_id} 恢复对话历史"
            f"（{len(window)} 条消息）"
        )

    async def _handle_checkpoint_command(self, args_str: str) -> None:
        """处理 /checkpoint 命令：手动保存当前对话历史。

        用法：
        - /checkpoint {label}：保存带标签的 checkpoint
        - /checkpoint：保存无标签 checkpoint

        保存 decider 的 context_window 到 checkpoint。

        Args:
            args_str: 标签参数。
        """
        if self._checkpoint_manager is None:
            self._output("未配置 checkpoint_manager，/checkpoint 不可用")
            return

        label = args_str.strip()

        # 获取 decider 的 context_window
        decider = self._get_runner_attr("decider")
        window = None
        if decider is not None:
            window = getattr(decider, "context_window", None)

        # 构造 Session 与 Progress（用于 checkpoint 保存）
        from src.session.progress import Progress
        from src.session.types import Session

        session_id = self._session_id or "s-default"
        session = Session.create(
            session_id=session_id,
            project_id=self._project_id,
            task_intent="",
            workspace_path="",
        )
        progress = Progress(session_id=session_id)

        cp = self._checkpoint_manager.save_checkpoint(
            session,
            progress,
            label=label,
            conversation_window=window,
        )

        msg = f"已保存 checkpoint {cp.checkpoint_id}"
        if label:
            msg += f"（标签：{label}）"
        if window is not None:
            msg += f"，含 {len(window)} 条对话历史"
        self._output(msg)

    def _handle_tasks_command(self, args_str: str) -> None:
        """处理 /tasks 命令：查看会话任务列表。"""
        history = self._bus.history
        run_events = [e for e in history if e.event_type.value.startswith("run_")]
        if not run_events:
            self._output("暂无任务运行记录")
            return
        lines = ["[任务列表]"]
        # 按 run_id 分组
        runs: dict[str, list[Any]] = {}
        for event in run_events:
            run_id = event.run_id
            runs.setdefault(run_id, []).append(event)
        for index, (run_id, events) in enumerate(runs.items(), start=1):
            # 找出 RUN_STARTED 与终态事件
            started = next(
                (e for e in events if e.event_type.value == "run_started"), None
            )
            terminated = next(
                (
                    e
                    for e in events
                    if e.event_type.value
                    in {"run_completed", "run_failed", "run_cancelled"}
                ),
                None,
            )
            status = "RUNNING"
            if terminated is not None:
                status = terminated.event_type.value.split("_")[1].upper()
            intent = ""
            if started is not None:
                payload = started.payload or {}
                intent = payload.get("intent", "")[:60]
            session_id = events[0].session_id
            lines.append(f"  {index}. [{status}] run_id={run_id[:12]}...")
            lines.append(f"     session: {session_id}")
            if intent:
                lines.append(f"     intent:  {intent}")
        self._output("\n".join(lines))

    def _handle_tools_command(self, args_str: str) -> None:
        """处理 /tools 命令。

        子命令：
        - 无参数：列出已注册的工具
        - <name>：查看指定工具的 schema
        """
        tool_registry = self._get_runner_attr("tool_registry")
        if tool_registry is None:
            self._output("当前 runner 未暴露 tool_registry，无法查看工具")
            return
        if not args_str:
            tools = tool_registry.list_tools()
            if not tools:
                self._output("暂无已注册的工具")
                return
            lines = ["[已注册的工具]"]
            for tool in tools:
                name = getattr(tool, "name", "?")
                desc = getattr(tool, "description", "")
                desc_short = desc.split("\n")[0][:50] if desc else ""
                lines.append(f"  - {name}: {desc_short}")
            self._output("\n".join(lines))
            return
        # 查看指定工具 schema
        name = args_str.strip()
        tool = tool_registry.get(name)
        if tool is None:
            self._output(f"未注册的工具：{name}")
            return
        schema = tool.get_schema()
        import json

        lines = [f"[工具 schema] {name}"]
        lines.append(json.dumps(schema, ensure_ascii=False, indent=2))
        self._output("\n".join(lines))

    def _handle_config_command(self, args_str: str) -> None:
        """处理 /config 命令：查看完整运行配置。"""
        model_client = self._get_runner_attr("model_client")
        if model_client is None:
            self._output("当前 runner 未暴露 model_client，无法查看配置")
            return
        config = getattr(model_client, "config", None)
        if config is None:
            self._output("无法读取配置")
            return
        import json

        def _safe(obj: Any) -> Any:
            """把 dataclass 转为 dict，隐藏敏感字段。"""
            if hasattr(obj, "__dataclass_fields__"):
                result = {}
                for field_name in obj.__dataclass_fields__:
                    value = getattr(obj, field_name)
                    if field_name == "api_key" and isinstance(value, str):
                        result[field_name] = value[:8] + "..." if value else "(未设置)"
                    else:
                        result[field_name] = _safe(value)
                return result
            if isinstance(obj, list):
                return [_safe(item) for item in obj]
            if isinstance(obj, dict):
                return {k: _safe(v) for k, v in obj.items()}
            return obj

        config_dict = {
            "primary_model": _safe(config.primary_model),
            "secondary_model": _safe(config.secondary_model) if config.secondary_model else None,
            "retry": _safe(config.retry),
        }
        lines = ["[运行配置]"]
        lines.append(json.dumps(config_dict, ensure_ascii=False, indent=2))
        self._output("\n".join(lines))

    def _handle_context_command(self, args_str: str) -> None:
        """处理 /context 命令：查看项目级上下文（LOOM.md）。

        显示内容：
        - 当前项目上下文文件路径（LOOM.md 或 CLAUDE.md）
        - 上下文内容前 500 字符（超出部分以省略号提示）
        - 如果没有上下文文件，提示用户创建

        Args:
            args_str: 可选参数（保留兼容，当前未使用）。
        """
        project_context = self._get_runner_attr("project_context")
        if project_context is None:
            self._output(
                "当前 runner 未暴露 project_context，无法查看项目级上下文。\n"
                "（DefaultTaskRunner 已内置 project_context 属性，"
                "请确认 runner 是否为 DefaultTaskRunner 实例）"
            )
            return

        # 查找上下文文件
        file_path = project_context.find_context_file()
        if file_path is None:
            self._output(
                "[项目上下文] 未找到项目级上下文文件\n"
                f"  查找目录：{project_context.project_dir}\n"
                f"  候选文件名：{', '.join(project_context.FILE_NAMES)}\n"
                "\n"
                "可在项目根目录创建 LOOM.md，写入项目规范、架构约定、编码规范等。\n"
                "Agent 在每次任务决策时会自动把其内容注入到系统提示中"
                "（类似 Claude Code 的 CLAUDE.md 机制）。"
            )
            return

        # 读取内容并截取前 500 字符
        content = project_context.load_context()
        preview_limit = 500
        if len(content) > preview_limit:
            preview = content[:preview_limit] + "\n...（仅显示前 500 字符，完整内容请查看源文件）"
        else:
            preview = content

        lines = ["[项目上下文]"]
        lines.append(f"文件路径：{file_path}")
        lines.append(f"内容长度：{len(content)} 字符")
        lines.append("")
        lines.append("---- 内容预览 ----")
        lines.append(preview)
        self._output("\n".join(lines))

    # ------------------------------------------------------------
    # Plan 模式命令处理
    # ------------------------------------------------------------

    def _handle_plan_command(self, args_str: str) -> None:
        """处理 /plan 命令。

        子命令：
        - 无参数：切换 Plan 模式开关
        - on：启用 Plan 模式
        - off：禁用 Plan 模式
        - show：查看当前计划
        - approve：批准当前计划
        - reject [reason]：拒绝当前计划
        - clear：清除当前计划
        """
        args = args_str.split(maxsplit=1) if args_str else []
        manager = self._plan_manager

        if not args:
            # 无参数：切换开关
            if manager.is_enabled():
                manager.disable()
                self._output("Plan 模式已关闭")
            else:
                manager.enable()
                self._output("Plan 模式已开启")
            return

        sub = args[0].lower()
        if sub == "on":
            manager.enable()
            self._output("Plan 模式已开启")
        elif sub == "off":
            manager.disable()
            self._output("Plan 模式已关闭")
        elif sub == "show":
            self._print_plan(manager)
        elif sub == "approve":
            if manager.approve():
                self._output("计划已批准，可以开始执行")
            else:
                self._output("无可批准的计划（需先设置计划且状态为 PROPOSED）")
        elif sub == "reject":
            reason = args[1].strip() if len(args) > 1 else "用户拒绝"
            plan = manager.get_plan()
            if plan is None:
                self._output("当前无计划可拒绝")
                return
            manager.reject(reason)
            self._output(f"计划已拒绝，原因：{reason}")
        elif sub == "clear":
            manager.clear()
            self._output("计划已清除")
        else:
            self._output(
                "用法：\n"
                "  /plan              切换 Plan 模式开关\n"
                "  /plan on           启用 Plan 模式\n"
                "  /plan off          禁用 Plan 模式\n"
                "  /plan show         查看当前计划\n"
                "  /plan approve      批准当前计划\n"
                "  /plan reject <r>   拒绝当前计划\n"
                "  /plan clear        清除当前计划"
            )

    def _print_plan(self, manager: PlanManager) -> None:
        """输出当前计划内容。

        Args:
            manager: Plan 模式管理器。
        """
        if not manager.is_enabled():
            self._output("Plan 模式未开启（使用 /plan on 开启）")
            return
        plan = manager.get_plan()
        if plan is None:
            self._output("当前无计划（启用后执行任务时会要求先制定计划）")
            return
        lines = ["[当前计划]"]
        lines.append(plan.to_prompt())
        self._output("\n".join(lines))

    # ------------------------------------------------------------
    # 权限模式命令处理
    # ------------------------------------------------------------

    def _handle_permission_command(self, args_str: str) -> None:
        """处理 /permission 命令。

        子命令：
        - 无参数：显示当前权限模式
        - list：列出所有权限模式
        - set <mode>：设置权限模式
        """
        args = args_str.split() if args_str else []
        manager = self._permission_mode_manager

        if not args:
            # 显示当前模式
            mode = manager.get_mode()
            lines = ["[当前权限模式]"]
            lines.append(f"模式：{mode.value}")
            lines.append(f"描述：{manager.get_description()}")
            self._output("\n".join(lines))
            return

        sub = args[0].lower()
        if sub == "list":
            # 列出所有模式
            lines = ["[所有权限模式]"]
            current = manager.get_mode().value
            for mode_value, desc in PermissionModeManager.list_modes():
                marker = " (当前)" if mode_value == current else ""
                lines.append(f"  - {mode_value}: {desc}{marker}")
            self._output("\n".join(lines))
        elif sub == "set" and len(args) >= 2:
            # 设置模式
            mode_name = args[1].lower()
            mode = self._parse_permission_mode(mode_name)
            if mode is None:
                valid = ", ".join(m.value for m in PermissionMode)
                self._output(
                    f"未知权限模式：{mode_name}\n"
                    f"合法值：{valid}"
                )
                return
            old = manager.get_mode()
            manager.set_mode(mode)
            self._output(
                f"权限模式已切换：{old.value} -> {mode.value}\n"
                f"描述：{manager.get_description()}"
            )
        else:
            self._output(
                "用法：\n"
                "  /permission            查看当前权限模式\n"
                "  /permission list       列出所有权限模式\n"
                "  /permission set <mode> 设置权限模式"
            )

    @staticmethod
    def _parse_permission_mode(name: str) -> PermissionMode | None:
        """把字符串解析为 PermissionMode。

        Args:
            name: 模式名（大小写不敏感）。

        Returns:
            对应的 PermissionMode，无效时返回 None。
        """
        for mode in PermissionMode:
            if mode.value == name or mode.name.lower() == name:
                return mode
        return None

    # ------------------------------------------------------------
    # MCP 服务器与工具管理
    # ------------------------------------------------------------

    def _get_mcp_client(self) -> MCPClient | None:
        """获取当前 runner 暴露的 MCPClient（若已注入到 tool_registry）。

        Returns:
            MCPClient 实例，未配置时返回 None。
        """
        tool_registry = self._get_runner_attr("tool_registry")
        if tool_registry is None:
            return None
        client = getattr(tool_registry, "mcp_client", None)
        return client if isinstance(client, MCPClient) else None

    async def _init_mcp(self) -> None:
        """启动时初始化 MCP：连接所有已注册的 stdio 服务器、发现工具、注册到 registry。

        在 app 的事件循环内执行（asyncio 子进程必须绑定到当前事件循环）。
        单个服务器连接失败只跳过并输出警告，不阻断整体启动。
        工具注册失败（如重名）也只跳过，不影响其他工具。
        """
        client = self._get_mcp_client()
        if client is None:
            return
        # 连接所有已注册服务器
        results = await client.connect_all()
        connected = [name for name, ok in results.items() if ok]
        failed = [name for name, ok in results.items() if not ok]
        if connected:
            self._output(f"[MCP] 已连接 {len(connected)} 个服务器：{', '.join(connected)}")
        if failed:
            self._output(
                f"[MCP 警告] 以下服务器连接失败（已跳过）：{', '.join(failed)}"
            )
        # 发现工具并注册到 registry
        await self._register_mcp_tools(client)
        # 刷新 decider 的工具 schema 列表
        self._refresh_decider_tool_schemas()

    async def _shutdown_mcp(self) -> None:
        """退出时断开所有 MCP 服务器连接，清理子进程。"""
        client = self._get_mcp_client()
        if client is None:
            return
        try:
            await client.disconnect_all()
        except Exception:  # noqa: BLE001
            # 退出清理失败不抛异常
            pass

    async def _register_mcp_tools(self, client: MCPClient) -> None:
        """发现所有已连接服务器的工具，包装为 MCPToolWrapper 注册到 registry。

        单个工具注册失败（如重名）只跳过，不影响其他工具。
        重复注册的工具会被跳过（保持已有同名工具不变）。

        Args:
            client: 已连接服务器的 MCPClient。
        """
        tool_registry = self._get_runner_attr("tool_registry")
        if tool_registry is None:
            return
        try:
            schemas = await client.list_all_tools()
        except Exception:  # noqa: BLE001
            self._output("[MCP 警告] 列出工具失败，跳过工具注册")
            return
        registered = 0
        for schema in schemas:
            try:
                tool_def = MCPToolDef.from_schema(schema)
                # 跳过已注册的同名工具（避免与内置工具冲突）
                if tool_def.name in tool_registry:
                    continue
                wrapper = MCPToolWrapper(tool_def, client)
                tool_registry.register(wrapper)
                registered += 1
            except Exception:  # noqa: BLE001
                # 单个工具注册失败只跳过
                continue
        if registered > 0:
            self._output(f"[MCP] 已注册 {registered} 个 MCP 工具")

    def _refresh_decider_tool_schemas(self) -> None:
        """刷新 decider 的工具 schema 列表。

        MCP 工具注册后，需要让模型感知到新工具。通过私有属性访问刷新
        decider._tool_schemas，与现有代码风格一致。
        """
        tool_registry = self._get_runner_attr("tool_registry")
        if tool_registry is None:
            return
        decider = self._get_runner_attr("decider")
        if decider is None:
            return
        # 通过私有属性访问刷新工具 schema（与现有代码风格一致）
        decider._tool_schemas = tool_registry.get_schemas()  # noqa: SLF001

    async def _handle_mcp_command(self, args_str: str) -> None:
        """处理 /mcp 命令。

        子命令：
        - 无参数：列出所有 MCP 服务器与工具
        - servers：列出所有服务器（含连接状态）
        - tools：列出所有已发现的 MCP 工具
        - connect <name>：连接指定服务器
        - disconnect <name>：断开指定服务器
        """
        client = self._get_mcp_client()
        if client is None:
            self._output("当前 runner 未配置 MCP 客户端（无 .loom/mcp.json 或为空）")
            return

        args = args_str.split() if args_str else []
        if not args:
            # 默认：显示完整状态
            self._print_mcp_status(client)
            return

        sub = args[0].lower()
        if sub == "servers":
            self._print_mcp_servers(client)
        elif sub == "tools":
            await self._print_mcp_tools(client)
        elif sub == "connect" and len(args) >= 2:
            await self._mcp_connect(client, args[1])
        elif sub == "disconnect" and len(args) >= 2:
            await self._mcp_disconnect(client, args[1])
        else:
            self._output(
                "用法：\n"
                "  /mcp               列出 MCP 服务器与工具\n"
                "  /mcp servers       列出所有服务器（含连接状态）\n"
                "  /mcp tools         列出所有已发现的 MCP 工具\n"
                "  /mcp connect <name>    连接指定服务器\n"
                "  /mcp disconnect <name> 断开指定服务器"
            )

    def _print_mcp_status(self, client: MCPClient) -> None:
        """输出 MCP 总体状态（服务器列表 + 工具数量）。"""
        servers = client.list_servers()
        if not servers:
            self._output("[MCP] 未注册任何 MCP 服务器")
            return
        lines = ["[MCP 状态]"]
        for name in servers:
            connected = "[已连接]" if client.is_connected(name) else "[未连接]"
            lines.append(f"  - {name} {connected}")
        # 统计已发现的工具数
        tool_count = len(getattr(client, "_tool_to_server", {}))
        lines.append(f"已发现工具数：{tool_count}")
        self._output("\n".join(lines))

    def _print_mcp_servers(self, client: MCPClient) -> None:
        """输出所有 MCP 服务器列表（含连接状态）。"""
        servers = client.list_servers()
        if not servers:
            self._output("[MCP] 未注册任何 MCP 服务器")
            return
        lines = ["[MCP 服务器列表]"]
        for name in servers:
            connected = "已连接" if client.is_connected(name) else "未连接"
            lines.append(f"  - {name}: {connected}")
        self._output("\n".join(lines))

    async def _print_mcp_tools(self, client: MCPClient) -> None:
        """输出所有已发现的 MCP 工具。"""
        try:
            schemas = await client.list_all_tools()
        except Exception as error:  # noqa: BLE001
            self._output(f"[MCP] 列出工具失败：{type(error).__name__}: {error}")
            return
        if not schemas:
            self._output("[MCP] 暂无已发现的 MCP 工具")
            return
        lines = ["[MCP 工具列表]"]
        for schema in schemas:
            desc_short = schema.description.split("\n")[0][:50] if schema.description else ""
            lines.append(f"  - {schema.name} ({schema.server_name}): {desc_short}")
        self._output("\n".join(lines))

    async def _mcp_connect(self, client: MCPClient, server_name: str) -> None:
        """连接指定的 MCP 服务器，注册其工具到 registry 并刷新 decider。

        Args:
            client: MCPClient 实例。
            server_name: 服务器名。
        """
        if server_name not in client.list_servers():
            self._output(f"[MCP] 未注册的服务器：{server_name}")
            return
        if client.is_connected(server_name):
            self._output(f"[MCP] 服务器 {server_name} 已连接")
            return
        try:
            await client.connect(server_name)
        except MCPError as error:
            self._output(f"[MCP] 连接 {server_name} 失败：{error.message}")
            return
        except Exception as error:  # noqa: BLE001
            self._output(
                f"[MCP] 连接 {server_name} 失败：{type(error).__name__}: {error}"
            )
            return
        # 发现该服务器的工具并注册
        try:
            tools = await client.list_tools(server_name)
        except Exception:  # noqa: BLE001
            self._output(f"[MCP] 已连接 {server_name}，但列出工具失败")
            return
        tool_registry = self._get_runner_attr("tool_registry")
        if tool_registry is not None:
            registered = 0
            for schema in tools:
                try:
                    tool_def = MCPToolDef.from_schema(schema)
                    if tool_def.name in tool_registry:
                        continue
                    tool_registry.register(MCPToolWrapper(tool_def, client))
                    registered += 1
                except Exception:  # noqa: BLE001
                    continue
            self._output(
                f"[MCP] 已连接 {server_name}，注册 {registered} 个工具"
            )
        else:
            self._output(f"[MCP] 已连接 {server_name}")
        # 刷新 decider 工具 schema
        self._refresh_decider_tool_schemas()

    async def _mcp_disconnect(self, client: MCPClient, server_name: str) -> None:
        """断开指定的 MCP 服务器，从 registry 移除其工具并刷新 decider。

        Args:
            client: MCPClient 实例。
            server_name: 服务器名。
        """
        if server_name not in client.list_servers():
            self._output(f"[MCP] 未注册的服务器：{server_name}")
            return
        if not client.is_connected(server_name):
            self._output(f"[MCP] 服务器 {server_name} 未连接")
            return
        # 先从 registry 移除该服务器的工具
        tool_registry = self._get_runner_attr("tool_registry")
        if tool_registry is not None:
            removed = 0
            # 找出该服务器对应的所有工具名
            tool_to_server = getattr(client, "_tool_to_server", {})
            for tool_name, srv in list(tool_to_server.items()):
                if srv == server_name:
                    if tool_registry.unregister(tool_name) is not None:
                        removed += 1
            self._output(f"[MCP] 已从注册表移除 {removed} 个工具")
        # 断开连接
        try:
            await client.disconnect(server_name)
            self._output(f"[MCP] 已断开 {server_name}")
        except MCPError as error:
            self._output(f"[MCP] 断开 {server_name} 失败：{error.message}")
            return
        except Exception as error:  # noqa: BLE001
            self._output(
                f"[MCP] 断开 {server_name} 失败：{type(error).__name__}: {error}"
            )
            return
        # 刷新 decider 工具 schema
        self._refresh_decider_tool_schemas()

    # ------------------------------------------------------------
    # 任务执行
    # ------------------------------------------------------------

    async def _execute_task(self, user_input: str) -> RunResult:
        """执行用户任务。

        流程：
        1. 重置取消状态（为新任务准备）
        2. 创建流式渲染器并启动
        3. 调用 TaskRunner.run 执行任务
        4. 捕获 CancelRequested 异常，转换为 cancelled 结果
        5. 停止渲染器

        Args:
            user_input: 用户任务输入。

        Returns:
            RunResult 执行结果。
        """
        # 重置取消状态（新任务）
        self._cancel.reset()

        # 启动渲染器：有 Display 时走 Rich 路径，否则走纯文本路径
        if self._display is not None:
            renderer: StreamingRenderer | RichRenderer = RichRenderer(
                self._bus, display=self._display
            )
        else:
            renderer = StreamingRenderer(
                self._bus,
                formatter=self._formatter,
                output_callback=self._output,
            )
        await renderer.start()

        try:
            result = await self._runner.run(user_input, self._bus, self._cancel)
            return result
        except CancelRequested as exc:
            # 任务被取消，生成 cancelled 结果
            return RunResult(
                run_id="",
                session_id="",
                is_cancelled=True,
                failure_reason=str(exc),
            )
        except Exception as exc:
            # 任务运行器异常，转为 FAILED 结果
            return RunResult(
                run_id="",
                session_id="",
                failure_reason=f"运行器异常：{exc}",
            )
        finally:
            await renderer.stop()
            renderer.close()

    # ------------------------------------------------------------
    # 会话生成（供 TaskRunner 实现使用）
    # ------------------------------------------------------------

    def next_session_id(self) -> str:
        """生成下一个会话 ID。

        供 TaskRunner 实现调用，保证 session_id 在 CLI 进程内唯一。
        """
        self._session_seq += 1
        return f"{self._project_id}-session-{self._session_seq:04d}"


# ============================================================
# 辅助：构造运行上下文与启动事件
# ============================================================


def start_run(
    session: Session,
    contract: TaskContract,
    bus: EventBus,
) -> RunContext:
    """为新任务创建运行上下文并发布 RUN_STARTED 事件。

    供 TaskRunner 实现在 run 方法开头调用。

    Args:
        session: 任务会话。
        contract: 任务契约。
        bus: 事件总线。

    Returns:
        新的 RunContext，已发布 RUN_STARTED 事件。
    """
    ctx = RunContext.new_run(session_id=session.session_id)
    bus.publish(
        ctx.make_event(
            EventType.RUN_STARTED,
            payload={
                "goal": contract.intent,
                "intent": contract.intent,
                "contract_id": contract.contract_id,
                "session_id": session.session_id,
            },
        )
    )
    return ctx


def finish_run(
    ctx: RunContext,
    bus: EventBus,
    *,
    is_complete: bool,
    failure_reason: str | None = None,
    extra_payload: dict[str, Any] | None = None,
) -> Event:
    """发布运行结束事件。

    根据完成情况发布 RUN_COMPLETED 或 RUN_FAILED。

    Args:
        ctx: 运行上下文。
        bus: 事件总线。
        is_complete: 是否完成。
        failure_reason: 失败原因（失败时填写）。
        extra_payload: 附加载荷。

    Returns:
        发布的终态事件。
    """
    payload: dict[str, Any] = {}
    if extra_payload:
        payload.update(extra_payload)
    if not is_complete and failure_reason:
        payload["reason"] = failure_reason

    event_type = EventType.RUN_COMPLETED if is_complete else EventType.RUN_FAILED
    event = ctx.make_event(event_type, payload=payload)
    bus.publish(event)
    return event
