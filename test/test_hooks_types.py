"""Hooks 类型定义测试用例。

覆盖 src/hooks/types.py 的主要功能：
- HookEvent 枚举 6 个值
- HookConfig dataclass 字段
- HookConfig.matches：matcher="*" 通配；精确匹配；不匹配返回 False
"""

from __future__ import annotations

from src.hooks.types import HookConfig, HookEvent


# ============================================================
# HookEvent 枚举测试
# ============================================================


def test_hook_event_has_six_values() -> None:
    """HookEvent 应包含 6 个事件类型。"""
    assert len(HookEvent) == 6


def test_hook_event_values() -> None:
    """HookEvent 各成员值应符合设计。"""
    assert HookEvent.PRE_TOOL_USE.value == "pre_tool_use"
    assert HookEvent.POST_TOOL_USE.value == "post_tool_use"
    assert HookEvent.SESSION_START.value == "session_start"
    assert HookEvent.SESSION_END.value == "session_end"
    assert HookEvent.TASK_START.value == "task_start"
    assert HookEvent.TASK_END.value == "task_end"


def test_hook_event_lookup_by_value() -> None:
    """应能通过字符串值构造 HookEvent。"""
    assert HookEvent("pre_tool_use") is HookEvent.PRE_TOOL_USE
    assert HookEvent("session_start") is HookEvent.SESSION_START


def test_hook_event_invalid_value_raises() -> None:
    """非法事件值应抛 ValueError。"""
    import pytest

    with pytest.raises(ValueError):
        HookEvent("invalid_event")


# ============================================================
# HookConfig dataclass 测试
# ============================================================


def test_hook_config_fields() -> None:
    """HookConfig 应包含 event / matcher / command / blocking 字段。"""
    config = HookConfig(
        event=HookEvent.PRE_TOOL_USE,
        matcher="file_write",
        command="echo writing",
        blocking=True,
    )

    assert config.event is HookEvent.PRE_TOOL_USE
    assert config.matcher == "file_write"
    assert config.command == "echo writing"
    assert config.blocking is True


def test_hook_config_blocking_defaults_true() -> None:
    """blocking 缺省值应为 True。"""
    config = HookConfig(
        event=HookEvent.POST_TOOL_USE,
        matcher="*",
        command="echo done",
    )

    assert config.blocking is True


def test_hook_config_blocking_false() -> None:
    """应能设置 blocking=False。"""
    config = HookConfig(
        event=HookEvent.PRE_TOOL_USE,
        matcher="file_read",
        command="echo read",
        blocking=False,
    )

    assert config.blocking is False


# ============================================================
# HookConfig.matches 测试
# ============================================================


def test_matches_wildcard_matches_all() -> None:
    """matcher="*" 应匹配任意工具名。"""
    config = HookConfig(
        event=HookEvent.PRE_TOOL_USE,
        matcher="*",
        command="echo",
    )

    assert config.matches("file_write") is True
    assert config.matches("shell_run") is True
    assert config.matches("any_tool") is True


def test_matches_exact_name() -> None:
    """精确匹配时应只匹配同名工具。"""
    config = HookConfig(
        event=HookEvent.PRE_TOOL_USE,
        matcher="file_write",
        command="echo",
    )

    assert config.matches("file_write") is True


def test_matches_different_name_returns_false() -> None:
    """不匹配的工具名应返回 False。"""
    config = HookConfig(
        event=HookEvent.PRE_TOOL_USE,
        matcher="file_write",
        command="echo",
    )

    assert config.matches("file_read") is False
    assert config.matches("shell_run") is False


def test_matches_case_sensitive() -> None:
    """匹配应区分大小写。"""
    config = HookConfig(
        event=HookEvent.PRE_TOOL_USE,
        matcher="File_Write",
        command="echo",
    )

    assert config.matches("File_Write") is True
    assert config.matches("file_write") is False
