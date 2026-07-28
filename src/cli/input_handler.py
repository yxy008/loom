"""prompt_toolkit 封装的输入处理器。

对应 spec 优化项 2.4：输入体验增强。

设计依据：
- 封装 prompt_toolkit.PromptSession，提供现代 REPL 输入体验
- 上下箭头浏览历史记录（可选持久化到文件）
- 多行编辑：Shift+Enter 插入换行，Enter 提交（自定义按键绑定）
- Ctrl+C 抛出 KeyboardInterrupt（与 input() 一致，由 CLIApp.run 捕获）
- Ctrl+D 抛出 EOFError（与 input() 一致）
- 路径补全 + / 命令补全（merge_completers 合并）
- 可调用对象：handler(prompt) -> str，兼容 CLIApp.input_callback 注入机制

与 src/cli/app.py 的关系：
- CLIApp.__init__ 的 input_callback 默认值由 input 改为 InputHandler()
- 测试仍可通过 input_callback=lambda ... 注入假输入，无需真实终端
- 生产环境在真实终端运行，PromptSession 直接接管输入
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import (
    PathCompleter,
    WordCompleter,
    merge_completers,
)
from prompt_toolkit.history import FileHistory, InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings


# / 命令补全候选（与 app.py 的 COMMAND_ALIASES 保持一致）
COMMAND_WORDS: list[str] = [
    "/exit",
    "/quit",
    "/q",
    "/cancel",
    "/help",
    "/h",
    "/?",
    "/status",
    "/history",
    "/model",
    "/skills",
    "/skill",
    "/plugins",
    "/plugin",
    "/compact",
    "/clear",
    "/cls",
    "/tasks",
    "/tools",
    "/tool",
    "/config",
    "/cfg",
    "/context",
    "/plan",
    "/permission",
    "/perm",
    "/mcp",
]


def make_command_completer() -> WordCompleter:
    """构造 / 命令补全器。

    Returns:
        WordCompleter，匹配 COMMAND_WORDS，大小写不敏感。
    """
    return WordCompleter(COMMAND_WORDS, ignore_case=True)


def make_path_completer() -> PathCompleter:
    """构造路径补全器。

    Returns:
        PathCompleter，支持 ~ 展开，同时补全文件与目录。
    """
    return PathCompleter(only_directories=False, expanduser=True)


def make_completer() -> Any:
    """构造合并的补全器：/ 命令补全 + 路径补全。

    Returns:
        merge_completers 的结果，prompt_toolkit 会在光标处尝试所有补全器。
    """
    return merge_completers(
        [make_command_completer(), make_path_completer()]
    )


def make_multiline_bindings() -> KeyBindings:
    """构造多行编辑按键绑定。

    - Enter 提交输入（覆盖 multiline 模式下默认的换行行为）
    - Shift+Enter 插入换行（多行编辑）

    注意：终端对 Shift+Enter 的识别能力不一，部分终端可能无法区分
    Shift+Enter 与 Enter，此时 Shift+Enter 退化为提交行为。

    某些 Windows 终端下 prompt_toolkit 无法解析 "s-enter" 键名，
    此时降级为不注册 Shift+Enter 绑定（Enter 仍可提交），避免初始化失败。

    Returns:
        KeyBindings，注册了 enter（提交）与 s-enter（换行）绑定。
    """
    kb = KeyBindings()

    # Enter 提交输入：multiline=True 时 prompt_toolkit 默认 Enter 换行，
    # 这里覆盖为提交，确保用户按 Enter 能立即执行任务/命令
    @kb.add("enter")
    def _submit(event: Any) -> None:
        """Enter 提交当前输入。"""
        event.current_buffer.validate_and_handle()

    # Shift+Enter 插入换行（多行编辑）
    try:
        kb.add("s-enter")(_make_insert_newline_handler())
    except ValueError:
        # 当前终端/prompt_toolkit 版本不支持 s-enter，降级：无多行编辑
        pass

    return kb


def _make_insert_newline_handler() -> Callable[[Any], None]:
    """返回 Shift+Enter 插入换行的处理函数。"""

    def _insert_newline(event: Any) -> None:
        """Shift+Enter 插入换行符。"""
        event.current_buffer.insert_text("\n")

    return _insert_newline


class InputHandler:
    """prompt_toolkit 封装的输入处理器。

    提供现代 REPL 输入体验：
    - 上下箭头浏览历史记录（history_path 非 None 时持久化到文件）
    - Shift+Enter 插入换行（多行编辑），Enter 提交
    - Ctrl+C 抛出 KeyboardInterrupt（与 input() 一致）
    - Ctrl+D 抛出 EOFError（与 input() 一致）
    - 路径补全 + / 命令补全

    可调用对象：handler(prompt: str) -> str，兼容 CLIApp.input_callback 注入。
    测试时可直接替换为 lambda，无需真实终端。

    属性说明：
    - session: 内部 PromptSession 实例，暴露给测试与高级用法
    - history: 历史记录对象（FileHistory 或 InMemoryHistory）
    """

    def __init__(
        self,
        *,
        history_path: Path | None = None,
        multiline: bool = True,
    ) -> None:
        """初始化输入处理器。

        Args:
            history_path: 历史记录持久化路径。None 时使用内存历史（进程退出后丢失）。
                生产环境建议传入 ~/.loom_history 之类的路径以跨会话保留。
            multiline: 是否启用多行编辑。True 时 Shift+Enter 插入换行、
                Enter 提交（默认）。False 时 Enter 直接提交（单行模式）。
        """
        if history_path is not None:
            history: Any = FileHistory(str(history_path))
        else:
            history = InMemoryHistory()

        self._history = history
        self._multiline = multiline
        self._session: PromptSession[str] = PromptSession(
            history=history,
            completer=make_completer(),
            multiline=multiline,
            key_bindings=make_multiline_bindings() if multiline else None,
        )

    @property
    def session(self) -> PromptSession[str]:
        """返回内部 PromptSession 实例。"""
        return self._session

    @property
    def history(self) -> Any:
        """返回历史记录对象。"""
        return self._history

    def __call__(self, prompt: str) -> str:
        """读取用户输入（同步入口）。

        注意：此方法内部调用 prompt_toolkit 的同步 prompt()，后者会通过
        asyncio.run() 启动事件循环。若调用方已处于事件循环中（如 async REPL），
        会触发 "asyncio.run() cannot be called from a running event loop" 错误。
        此类场景应改用 prompt_async()。

        Args:
            prompt: 提示符文本（如 "loom> "）。

        Returns:
            用户输入的字符串。

        Raises:
            KeyboardInterrupt: 用户按下 Ctrl+C。
            EOFError: 用户按下 Ctrl+D。
        """
        return self._session.prompt(message=prompt)

    async def prompt_async(self, prompt: str) -> str:
        """读取用户输入（异步入口，适用于已有事件循环的场景）。

        在 async REPL（如 CLIApp.run 通过 asyncio.run 启动）中，调用方已处于
        事件循环内，此时不能用同步的 __call__（其内部 asyncio.run 会冲突），
        必须用此异步版本，直接 await PromptSession.prompt_async。

        Args:
            prompt: 提示符文本（如 "loom> "）。

        Returns:
            用户输入的字符串。

        Raises:
            KeyboardInterrupt: 用户按下 Ctrl+C。
            EOFError: 用户按下 Ctrl+D。
        """
        return await self._session.prompt_async(message=prompt)
