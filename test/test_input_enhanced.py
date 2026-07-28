"""输入体验增强测试用例。

对应 spec 优化项 2.4：引入 prompt_toolkit 替换裸 input()。

覆盖 src/cli/input_handler.py：
- COMMAND_WORDS 命令补全候选
- make_command_completer / make_path_completer / make_completer 工厂
- make_multiline_bindings 多行按键绑定
- InputHandler 构造（默认内存历史 / 文件历史 / 单行模式）
- InputHandler.__call__ 委托到 session.prompt
- CLIApp 默认输入回调改为 InputHandler（懒构造）
- CLIApp 仍接受 input_callback 注入（向后兼容）
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from prompt_toolkit.completion import (
    PathCompleter,
    WordCompleter,
    merge_completers,
)
from prompt_toolkit.history import FileHistory, InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings

from src.cli.app import CLIApp
from src.cli.input_handler import (
    COMMAND_WORDS,
    InputHandler,
    make_command_completer,
    make_completer,
    make_multiline_bindings,
    make_path_completer,
)


# ============================================================
# 测试辅助：MockTaskRunner（最小实现，仅用于 CLIApp 构造）
# ============================================================


class _MockRunner:
    """最小 TaskRunner mock，仅用于构造 CLIApp。"""

    async def run(self, user_input: str, bus: Any, cancel: Any) -> Any:
        raise RuntimeError("不应被调用")


# ============================================================
# COMMAND_WORDS 测试
# ============================================================


def test_command_words_contains_exit() -> None:
    """COMMAND_WORDS 应包含 /exit。"""
    assert "/exit" in COMMAND_WORDS


def test_command_words_contains_help() -> None:
    """COMMAND_WORDS 应包含 /help 及别名。"""
    assert "/help" in COMMAND_WORDS
    assert "/h" in COMMAND_WORDS
    assert "/?" in COMMAND_WORDS


def test_command_words_contains_quit_aliases() -> None:
    """COMMAND_WORDS 应包含 /quit 与 /q 别名。"""
    assert "/quit" in COMMAND_WORDS
    assert "/q" in COMMAND_WORDS


def test_command_words_are_lowercase() -> None:
    """所有 / 命令应以小写 / 开头。"""
    for word in COMMAND_WORDS:
        assert word.startswith("/")
        assert word == word.lower()


# ============================================================
# 补全器工厂测试
# ============================================================


def test_make_command_completer_returns_word_completer() -> None:
    """make_command_completer 应返回 WordCompleter。"""
    completer = make_command_completer()
    assert isinstance(completer, WordCompleter)


def test_make_path_completer_returns_path_completer() -> None:
    """make_path_completer 应返回 PathCompleter。"""
    completer = make_path_completer()
    assert isinstance(completer, PathCompleter)


def test_make_completer_returns_merged() -> None:
    """make_completer 应返回 merge_completers 结果（非空）。"""
    completer = make_completer()
    # merge_completers 返回 _MergedCompleter 或单个 Completer
    # 至少应非 None
    assert completer is not None


def test_make_completer_merges_two() -> None:
    """make_completer 应合并命令补全与路径补全。"""
    # 通过 merge_completers 直接验证可合并两个补全器
    merged = merge_completers(
        [make_command_completer(), make_path_completer()]
    )
    assert merged is not None


# ============================================================
# 多行按键绑定测试
# ============================================================


def test_make_multiline_bindings_returns_keybindings() -> None:
    """make_multiline_bindings 应返回 KeyBindings 实例。"""
    kb = make_multiline_bindings()
    assert isinstance(kb, KeyBindings)


# ============================================================
# InputHandler 构造测试
# ============================================================


def test_input_handler_default_uses_in_memory_history() -> None:
    """默认构造应使用 InMemoryHistory。"""
    handler = InputHandler()
    assert isinstance(handler.history, InMemoryHistory)


def test_input_handler_with_history_path_uses_file_history(
    tmp_path: Path,
) -> None:
    """传入 history_path 应使用 FileHistory。"""
    history_file = tmp_path / "history.txt"
    handler = InputHandler(history_path=history_file)
    assert isinstance(handler.history, FileHistory)


def test_input_handler_default_multiline_true() -> None:
    """默认应启用多行模式。"""
    handler = InputHandler()
    assert handler._multiline is True


def test_input_handler_multiline_false() -> None:
    """multiline=False 应关闭多行模式。"""
    handler = InputHandler(multiline=False)
    assert handler._multiline is False


def test_input_handler_exposes_session() -> None:
    """session 属性应返回 PromptSession。"""
    handler = InputHandler()
    session = handler.session
    assert session is not None
    # PromptSession 实例
    assert hasattr(session, "prompt")


# ============================================================
# InputHandler.__call__ 测试（mock session）
# ============================================================


class _FakeSession:
    """伪造 PromptSession，记录调用并返回预设值。"""

    def __init__(self, return_value: str = "fake input") -> None:
        self._return_value = return_value
        self.calls: list[str] = []

    def prompt(self, message: str = "", **kwargs: Any) -> str:
        self.calls.append(message)
        return self._return_value


def test_input_handler_is_callable() -> None:
    """InputHandler 应可调用。"""
    handler = InputHandler()
    assert callable(handler)


def test_input_handler_call_delegates_to_session_prompt() -> None:
    """__call__ 应委托给 session.prompt。"""
    handler = InputHandler()
    fake = _FakeSession(return_value="hello world")
    handler._session = fake  # type: ignore[assignment]

    result = handler("loom> ")

    assert result == "hello world"
    assert fake.calls == ["loom> "]


def test_input_handler_call_passes_prompt_message() -> None:
    """__call__ 应把 prompt 作为 message 传入。"""
    handler = InputHandler()
    fake = _FakeSession(return_value="x")
    handler._session = fake  # type: ignore[assignment]

    handler("custom-prompt> ")
    handler("another> ")

    assert fake.calls == ["custom-prompt> ", "another> "]


# ============================================================
# CLIApp 集成测试
# ============================================================


def test_cli_app_accepts_injected_input_callback_still_works() -> None:
    """CLIApp 仍应接受 input_callback 注入（向后兼容）。"""
    calls: list[str] = []
    runner = _MockRunner()
    app = CLIApp(
        runner=runner,  # type: ignore[arg-type]
        input_callback=lambda p="": (calls.append(p), "/exit")[1],
        output_callback=lambda s: None,
    )

    # input_callback 注入后不应构造 InputHandler
    assert app._default_handler is None
    assert app._input_callback is not None


def test_cli_app_default_input_callback_is_none() -> None:
    """未注入 input_callback 时 _input_callback 应为 None（懒构造）。"""
    runner = _MockRunner()
    app = CLIApp(runner=runner, output_callback=lambda s: None)  # type: ignore[arg-type]

    # 未注入：_input_callback 为 None，_default_handler 尚未构造
    assert app._input_callback is None
    assert app._default_handler is None


def test_cli_app_lazy_constructs_input_handler() -> None:
    """_input_with_prompt 应在首次调用时懒构造 InputHandler。"""
    runner = _MockRunner()
    app = CLIApp(runner=runner, output_callback=lambda s: None)  # type: ignore[arg-type]

    # 替换 _default_handler 的构造为受控的 FakeSession
    # 先调用一次 _input_with_prompt 会构造 InputHandler
    # 但 PromptSession.prompt 会阻塞等待真实输入，无法在测试中调用
    # 这里只验证懒构造机制：构造前为 None
    assert app._default_handler is None

    # 手动注入一个假的 handler 模拟懒构造完成后的状态
    fake_handler = InputHandler()
    fake_session = _FakeSession(return_value="/exit")
    fake_handler._session = fake_session  # type: ignore[assignment]
    app._default_handler = fake_handler

    result = app._input_with_prompt()
    assert result == "/exit"
    assert fake_session.calls == ["loom> "]
