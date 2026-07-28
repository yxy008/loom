"""对话持久化与恢复测试用例。

覆盖 4.2 优化项：
- ContextWindow.to_dict / from_dict 序列化往返（含 category/is_pinned/meta）
- Checkpoint.conversation_state 字段保存对话历史
- Checkpoint.restore_conversation_window 恢复 ContextWindow
- CheckpointManager.save_checkpoint 接受 conversation_window 参数
- CheckpointManager.load_checkpoint 恢复对话历史
- CLI /resume 命令从 checkpoint 恢复对话历史到 decider
- CLI /checkpoint 命令手动保存当前对话历史
- CLI /clear history 子命令清除对话历史

设计依据：
- 向后兼容：旧 checkpoint 无 conversation_state 时返回 None/空
- /resume 需访问 decider.context_window，通过 runner.decider 间接访问
- /clear history 只清对话历史，不清屏幕（/clear 无参仍清屏）
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from src.cli.app import CLIApp, RunResult
from src.context.window import ContextWindow, Message
from src.session.checkpoint import Checkpoint, CheckpointManager
from src.session.progress import Progress
from src.session.types import Session


# ============================================================
# 辅助工厂
# ============================================================


def _make_session(
    session_id: str = "s-001",
    *,
    task_intent: str = "测试任务",
) -> Session:
    """构造测试用 Session。"""
    return Session.create(
        session_id=session_id,
        project_id="p-001",
        task_intent=task_intent,
        workspace_path="/workspace",
    )


def _make_progress(session_id: str = "s-001") -> Progress:
    """构造带项的 Progress。"""
    progress = Progress(session_id=session_id)
    progress.add_item("i-001", "步骤一")
    return progress


def _make_window_with_messages() -> ContextWindow:
    """构造带多种 category 消息的 ContextWindow。"""
    return (
        ContextWindow(char_budget=10000)
        .add_user("初始任务", category="default")
        .add_assistant("调用工具", category="reasoning")
        .add_user("文件内容", category="file_content")
        .add_tool("工具结果", category="tool_result")
        .pin_last()
    )


# ============================================================
# ContextWindow 序列化测试
# ============================================================


class TestContextWindowSerialization:
    """ContextWindow 应支持 to_dict / from_dict 序列化往返。"""

    def test_to_dict_contains_budget_and_messages(self) -> None:
        """to_dict 应包含预算与消息列表。"""
        window = ContextWindow(char_budget=4096).add_user("hello")
        data = window.to_dict()
        assert data["char_budget"] == 4096
        assert data["token_budget"] is None
        assert len(data["messages"]) == 1
        assert data["messages"][0]["role"] == "user"
        assert data["messages"][0]["content"] == "hello"

    def test_to_dict_preserves_category_and_pinned(self) -> None:
        """to_dict 应保留 category 与 is_pinned 字段。"""
        window = _make_window_with_messages()
        data = window.to_dict()
        messages = data["messages"]
        # 第 2 条是 reasoning
        assert messages[1]["category"] == "reasoning"
        # 第 3 条是 file_content
        assert messages[2]["category"] == "file_content"
        # 第 4 条是 tool_result 且 pinned
        assert messages[3]["category"] == "tool_result"
        assert messages[3]["is_pinned"] is True

    def test_to_dict_preserves_meta(self) -> None:
        """to_dict 应保留 meta 字段。"""
        window = ContextWindow().add_tool(
            "结果", meta={"tool_name": "file_read", "call_id": "c1"}
        )
        data = window.to_dict()
        assert data["messages"][0]["meta"]["tool_name"] == "file_read"
        assert data["messages"][0]["meta"]["call_id"] == "c1"

    def test_from_dict_roundtrip(self) -> None:
        """from_dict 应完整还原 to_dict 的内容。"""
        original = _make_window_with_messages()
        data = original.to_dict()
        restored = ContextWindow.from_dict(data)

        assert restored.char_budget == original.char_budget
        assert restored.token_budget == original.token_budget
        assert len(restored) == len(original)
        assert restored.pinned_count == original.pinned_count
        # 消息内容一致
        original_msgs = original.build()
        restored_msgs = restored.build()
        assert original_msgs == restored_msgs

    def test_from_dict_preserves_category(self) -> None:
        """from_dict 应保留 category 字段。"""
        data = {
            "char_budget": 8000,
            "token_budget": None,
            "messages": [
                {"role": "user", "content": "推理", "is_pinned": False,
                 "meta": {}, "category": "reasoning"},
                {"role": "user", "content": "文件", "is_pinned": False,
                 "meta": {}, "category": "file_content"},
            ],
        }
        window = ContextWindow.from_dict(data)
        assert window._messages[0].category == "reasoning"
        assert window._messages[1].category == "file_content"

    def test_from_dict_token_budget_mode(self) -> None:
        """from_dict 应支持 token_budget 模式恢复。"""
        data = {
            "char_budget": 8000,
            "token_budget": 4000,
            "messages": [
                {"role": "user", "content": "hello", "is_pinned": False,
                 "meta": {}, "category": "default"},
            ],
        }
        window = ContextWindow.from_dict(data)
        assert window.token_budget == 4000

    def test_from_dict_empty_messages(self) -> None:
        """from_dict 应支持空消息列表。"""
        data = {"char_budget": 8000, "token_budget": None, "messages": []}
        window = ContextWindow.from_dict(data)
        assert len(window) == 0

    def test_from_dict_missing_category_defaults(self) -> None:
        """from_dict 缺少 category 时应默认 'default'（向后兼容）。"""
        data = {
            "char_budget": 8000,
            "token_budget": None,
            "messages": [
                {"role": "user", "content": "旧消息", "is_pinned": False, "meta": {}},
            ],
        }
        window = ContextWindow.from_dict(data)
        assert window._messages[0].category == "default"


# ============================================================
# Checkpoint conversation_state 字段测试
# ============================================================


class TestCheckpointConversationState:
    """Checkpoint 应支持 conversation_state 字段保存对话历史。"""

    def test_checkpoint_has_conversation_state_field(self) -> None:
        """Checkpoint 应有 conversation_state 字段，默认空 dict。"""
        cp = Checkpoint(
            checkpoint_id="cp-001",
            session_id="s-001",
            timestamp="2026-01-01",
            session_state={},
            progress_state={},
        )
        assert cp.conversation_state == {}

    def test_checkpoint_to_dict_includes_conversation_state(self) -> None:
        """to_dict 应包含 conversation_state。"""
        window = _make_window_with_messages()
        cp = Checkpoint(
            checkpoint_id="cp-001",
            session_id="s-001",
            timestamp="2026-01-01",
            session_state={},
            progress_state={},
            conversation_state=window.to_dict(),
        )
        data = cp.to_dict()
        assert "conversation_state" in data
        assert len(data["conversation_state"]["messages"]) == 4

    def test_checkpoint_from_dict_restores_conversation_state(self) -> None:
        """from_dict 应恢复 conversation_state。"""
        window = _make_window_with_messages()
        original = Checkpoint(
            checkpoint_id="cp-001",
            session_id="s-001",
            timestamp="2026-01-01",
            session_state={},
            progress_state={},
            conversation_state=window.to_dict(),
        )
        restored = Checkpoint.from_dict(original.to_dict())
        assert restored.conversation_state == original.conversation_state

    def test_checkpoint_from_dict_missing_conversation_state_defaults_empty(self) -> None:
        """旧 checkpoint 无 conversation_state 时应默认空 dict（向后兼容）。"""
        data = {
            "checkpoint_id": "cp-001",
            "session_id": "s-001",
            "timestamp": "2026-01-01",
            "session_state": {"meta": {"session_id": "s-001"}, "status": "active",
                              "history": {"entries": []}, "task_intent": "",
                              "workspace_path": ""},
            "progress_state": {"session_id": "s-001", "items": []},
        }
        cp = Checkpoint.from_dict(data)
        assert cp.conversation_state == {}

    def test_restore_conversation_window_returns_window(self) -> None:
        """restore_conversation_window 应返回还原的 ContextWindow。"""
        window = _make_window_with_messages()
        cp = Checkpoint(
            checkpoint_id="cp-001",
            session_id="s-001",
            timestamp="2026-01-01",
            session_state={},
            progress_state={},
            conversation_state=window.to_dict(),
        )
        restored = cp.restore_conversation_window()
        assert restored is not None
        assert len(restored) == len(window)
        assert restored.build() == window.build()

    def test_restore_conversation_window_none_when_empty(self) -> None:
        """conversation_state 为空时 restore_conversation_window 返回 None。"""
        cp = Checkpoint(
            checkpoint_id="cp-001",
            session_id="s-001",
            timestamp="2026-01-01",
            session_state={},
            progress_state={},
        )
        assert cp.restore_conversation_window() is None


# ============================================================
# CheckpointManager 对话持久化测试
# ============================================================


class TestCheckpointManagerConversation:
    """CheckpointManager 应支持保存与恢复对话历史。"""

    def test_save_checkpoint_with_conversation_window(self, tmp_path: Path) -> None:
        """save_checkpoint 接受 conversation_window 参数并序列化。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session()
        progress = _make_progress()
        window = _make_window_with_messages()

        cp = manager.save_checkpoint(
            session, progress, label="step-1",
            conversation_window=window,
        )

        assert cp.conversation_state != {}
        assert len(cp.conversation_state["messages"]) == 4

    def test_save_checkpoint_without_conversation_window(self, tmp_path: Path) -> None:
        """未传 conversation_window 时 conversation_state 为空。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session()
        progress = _make_progress()

        cp = manager.save_checkpoint(session, progress)

        assert cp.conversation_state == {}

    def test_load_checkpoint_restores_conversation_window(self, tmp_path: Path) -> None:
        """load_checkpoint 应能恢复对话历史。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session()
        progress = _make_progress()
        window = _make_window_with_messages()

        cp = manager.save_checkpoint(
            session, progress, conversation_window=window,
        )
        loaded = manager.load_checkpoint(cp.checkpoint_id)

        assert loaded is not None
        restored_window = loaded.restore_conversation_window()
        assert restored_window is not None
        assert restored_window.build() == window.build()
        # category 也应保留
        assert restored_window._messages[1].category == "reasoning"

    def test_load_old_checkpoint_without_conversation_state(self, tmp_path: Path) -> None:
        """加载旧格式 checkpoint（无 conversation_state）应不报错。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session()
        progress = _make_progress()

        cp = manager.save_checkpoint(session, progress)
        loaded = manager.load_checkpoint(cp.checkpoint_id)

        assert loaded is not None
        assert loaded.conversation_state == {}
        assert loaded.restore_conversation_window() is None


# ============================================================
# CLI /resume 命令测试
# ============================================================


class _MockDecider:
    """带 context_window 的 mock decider。"""

    def __init__(self, window: ContextWindow | None = None) -> None:
        self.context_window = window or ContextWindow(char_budget=10000)


class _MockRunnerWithDecider:
    """暴露 decider 属性的 mock runner。"""

    def __init__(self, decider: _MockDecider | None = None) -> None:
        self.decider = decider or _MockDecider()
        self.calls: list[str] = []

    async def run(
        self,
        user_input: str,
        bus: Any,
        cancel: Any,
    ) -> RunResult:
        self.calls.append(user_input)
        return RunResult(
            run_id="run-mock",
            session_id="s-mock",
            is_complete=True,
            summary={},
        )


class TestCLIResumeCommand:
    """CLI /resume 命令应从 checkpoint 恢复对话历史。"""

    def test_resume_restores_conversation_window(self, tmp_path: Path) -> None:
        """/resume 应从 checkpoint 恢复对话历史到 decider。"""
        # 准备：保存一个带对话历史的 checkpoint
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session()
        progress = _make_progress()
        original_window = _make_window_with_messages()
        cp = manager.save_checkpoint(
            session, progress, conversation_window=original_window,
        )

        # 构造 CLIApp，注入 checkpoint_manager 和带 decider 的 runner
        window = ContextWindow(char_budget=10000)
        decider = _MockDecider(window=window)
        runner = _MockRunnerWithDecider(decider=decider)
        outputs: list[str] = []
        app = CLIApp(
            runner=runner,  # type: ignore[arg-type]
            output_callback=lambda s: outputs.append(s),
            checkpoint_manager=manager,
            session_id="s-001",
        )

        asyncio.run(app._handle_command(f"/resume {cp.checkpoint_id}"))

        # decider 的 context_window 应被替换为恢复的窗口
        restored = decider.context_window
        assert len(restored) == len(original_window)
        assert restored.build() == original_window.build()

    def test_resume_without_checkpoint_id_uses_latest(self, tmp_path: Path) -> None:
        """/resume 无参数时应使用最近 checkpoint。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session()
        progress = _make_progress()
        original_window = _make_window_with_messages()
        manager.save_checkpoint(
            session, progress, conversation_window=original_window,
        )

        decider = _MockDecider()
        runner = _MockRunnerWithDecider(decider=decider)
        outputs: list[str] = []
        app = CLIApp(
            runner=runner,  # type: ignore[arg-type]
            output_callback=lambda s: outputs.append(s),
            checkpoint_manager=manager,
            session_id="s-001",
        )

        asyncio.run(app._handle_command("/resume"))

        restored = decider.context_window
        assert len(restored) == len(original_window)

    def test_resume_nonexistent_checkpoint_outputs_error(self, tmp_path: Path) -> None:
        """/resume 不存在的 checkpoint 应输出错误。"""
        manager = CheckpointManager(base_dir=tmp_path)
        decider = _MockDecider()
        runner = _MockRunnerWithDecider(decider=decider)
        outputs: list[str] = []
        app = CLIApp(
            runner=runner,  # type: ignore[arg-type]
            output_callback=lambda s: outputs.append(s),
            checkpoint_manager=manager,
            session_id="s-001",
        )

        asyncio.run(app._handle_command("/resume cp-nonexistent"))

        assert any("不存在" in o or "未找到" in o for o in outputs)

    def test_resume_no_checkpoints_outputs_hint(self, tmp_path: Path) -> None:
        """无 checkpoint 时 /resume 应提示。"""
        manager = CheckpointManager(base_dir=tmp_path)
        decider = _MockDecider()
        runner = _MockRunnerWithDecider(decider=decider)
        outputs: list[str] = []
        app = CLIApp(
            runner=runner,  # type: ignore[arg-type]
            output_callback=lambda s: outputs.append(s),
            checkpoint_manager=manager,
            session_id="s-001",
        )

        asyncio.run(app._handle_command("/resume"))

        assert any("无" in o or "没有" in o for o in outputs)


# ============================================================
# CLI /checkpoint 命令测试
# ============================================================


class TestCLICheckpointCommand:
    """CLI /checkpoint 命令应手动保存当前对话历史。"""

    def test_checkpoint_saves_conversation_window(self, tmp_path: Path) -> None:
        """/checkpoint 应保存 decider 的 context_window。"""
        manager = CheckpointManager(base_dir=tmp_path)
        window = _make_window_with_messages()
        decider = _MockDecider(window=window)
        runner = _MockRunnerWithDecider(decider=decider)
        outputs: list[str] = []
        app = CLIApp(
            runner=runner,  # type: ignore[arg-type]
            output_callback=lambda s: outputs.append(s),
            checkpoint_manager=manager,
            session_id="s-001",
        )

        asyncio.run(app._handle_command("/checkpoint step-1"))

        # 应保存了 checkpoint
        checkpoints = manager.list_checkpoints("s-001")
        assert len(checkpoints) == 1
        assert checkpoints[0].label == "step-1"
        # 对话历史应被保存
        restored = checkpoints[0].restore_conversation_window()
        assert restored is not None
        assert restored.build() == window.build()

    def test_checkpoint_without_label(self, tmp_path: Path) -> None:
        """/checkpoint 无参数也应保存。"""
        manager = CheckpointManager(base_dir=tmp_path)
        window = ContextWindow().add_user("测试")
        decider = _MockDecider(window=window)
        runner = _MockRunnerWithDecider(decider=decider)
        outputs: list[str] = []
        app = CLIApp(
            runner=runner,  # type: ignore[arg-type]
            output_callback=lambda s: outputs.append(s),
            checkpoint_manager=manager,
            session_id="s-001",
        )

        asyncio.run(app._handle_command("/checkpoint"))

        checkpoints = manager.list_checkpoints("s-001")
        assert len(checkpoints) == 1


# ============================================================
# CLI /clear history 子命令测试
# ============================================================


class TestCLIClearHistoryCommand:
    """CLI /clear history 应清除对话历史。"""

    def test_clear_history_clears_context_window(self) -> None:
        """/clear history 应清空 decider 的 context_window。"""
        window = _make_window_with_messages()
        decider = _MockDecider(window=window)
        runner = _MockRunnerWithDecider(decider=decider)
        outputs: list[str] = []
        app = CLIApp(
            runner=runner,  # type: ignore[arg-type]
            output_callback=lambda s: outputs.append(s),
        )

        asyncio.run(app._handle_command("/clear history"))

        # context_window 应被清空
        assert len(decider.context_window) == 0
        assert any("对话历史" in o for o in outputs)

    def test_clear_without_args_still_clears_screen(self) -> None:
        """/clear 无参数时仍清屏（保持原有行为）。"""
        window = _make_window_with_messages()
        decider = _MockDecider(window=window)
        runner = _MockRunnerWithDecider(decider=decider)
        outputs: list[str] = []
        app = CLIApp(
            runner=runner,  # type: ignore[arg-type]
            output_callback=lambda s: outputs.append(s),
        )

        asyncio.run(app._handle_command("/clear"))

        # /clear 无参不清对话历史，只清屏
        assert len(decider.context_window) == 4  # 保持不变

    def test_clear_history_without_decider_no_error(self) -> None:
        """decider 不存在时 /clear history 不应报错。"""
        runner = _MockRunnerWithDecider(decider=None)  # type: ignore[arg-type]
        outputs: list[str] = []
        app = CLIApp(
            runner=runner,  # type: ignore[arg-type]
            output_callback=lambda s: outputs.append(s),
        )

        # 不应抛异常
        asyncio.run(app._handle_command("/clear history"))
