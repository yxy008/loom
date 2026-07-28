"""权限模式测试用例。

覆盖 src/security/permission_mode.py 的主要功能：
- PermissionMode 枚举 7 个值
- PermissionModeManager.DEFAULT_MODE == ASK_FOR_WRITES
- set_mode / get_mode
- set_custom_rule
- check：每种模式的 allowed / reason
- should_ask：每种模式
- get_description：返回描述文本
- list_modes：返回 7 个 (value, desc) 元组
- WRITE_TOOLS / DANGEROUS_TOOLS / READONLY_TOOLS 集合内容
"""

from __future__ import annotations

import pytest

from src.security.permission_mode import PermissionMode, PermissionModeManager


# ============================================================
# PermissionMode 枚举测试
# ============================================================


def test_permission_mode_has_seven_values() -> None:
    """PermissionMode 应包含 7 个模式。"""
    assert len(PermissionMode) == 7


def test_permission_mode_values() -> None:
    """PermissionMode 各成员值应符合设计。"""
    assert PermissionMode.ALLOW_ALL.value == "allow_all"
    assert PermissionMode.ASK_FOR_WRITES.value == "ask_for_writes"
    assert PermissionMode.ASK_FOR_BASH.value == "ask_for_bash"
    assert PermissionMode.ASK_FOR_ALL.value == "ask_for_all"
    assert PermissionMode.DENY_ALL.value == "deny_all"
    assert PermissionMode.CUSTOM_RULES.value == "custom_rules"
    assert PermissionMode.PLAN_MODE.value == "plan_mode"


# ============================================================
# 工具集合测试
# ============================================================


def test_write_tools_set() -> None:
    """WRITE_TOOLS 应含写操作工具。"""
    assert "file_write" in PermissionModeManager.WRITE_TOOLS
    assert "file_edit" in PermissionModeManager.WRITE_TOOLS
    assert "shell_run" in PermissionModeManager.WRITE_TOOLS


def test_dangerous_tools_set() -> None:
    """DANGEROUS_TOOLS 应含危险工具。"""
    assert "shell_run" in PermissionModeManager.DANGEROUS_TOOLS


def test_readonly_tools_set() -> None:
    """READONLY_TOOLS 应含只读工具。"""
    assert "file_read" in PermissionModeManager.READONLY_TOOLS
    assert "glob_find" in PermissionModeManager.READONLY_TOOLS
    assert "grep_search" in PermissionModeManager.READONLY_TOOLS
    assert "list_dir" in PermissionModeManager.READONLY_TOOLS
    assert "web_search" in PermissionModeManager.READONLY_TOOLS
    assert "web_fetch" in PermissionModeManager.READONLY_TOOLS
    assert "todo_list" in PermissionModeManager.READONLY_TOOLS
    assert "skill_list" in PermissionModeManager.READONLY_TOOLS


# ============================================================
# 默认模式测试
# ============================================================


def test_default_mode_is_ask_for_writes() -> None:
    """默认模式应为 ASK_FOR_WRITES。"""
    assert PermissionModeManager.DEFAULT_MODE is PermissionMode.ASK_FOR_WRITES


def test_manager_defaults_to_ask_for_writes() -> None:
    """未指定模式时管理器应使用 ASK_FOR_WRITES。"""
    manager = PermissionModeManager()
    assert manager.get_mode() is PermissionMode.ASK_FOR_WRITES


def test_manager_init_with_explicit_mode() -> None:
    """应能用指定模式初始化。"""
    manager = PermissionModeManager(mode=PermissionMode.ALLOW_ALL)
    assert manager.get_mode() is PermissionMode.ALLOW_ALL


# ============================================================
# set_mode / get_mode 测试
# ============================================================


def test_set_mode() -> None:
    """set_mode 应能切换模式。"""
    manager = PermissionModeManager()
    manager.set_mode(PermissionMode.DENY_ALL)
    assert manager.get_mode() is PermissionMode.DENY_ALL

    manager.set_mode(PermissionMode.PLAN_MODE)
    assert manager.get_mode() is PermissionMode.PLAN_MODE


# ============================================================
# set_custom_rule 测试
# ============================================================


def test_set_custom_rule_allows_tool() -> None:
    """set_custom_rule 应能允许指定工具。"""
    manager = PermissionModeManager(mode=PermissionMode.CUSTOM_RULES)
    manager.set_custom_rule("file_read", True)

    allowed, _ = manager.check("file_read", {})
    assert allowed is True


def test_set_custom_rule_denies_tool() -> None:
    """set_custom_rule 应能禁止指定工具。"""
    manager = PermissionModeManager(mode=PermissionMode.CUSTOM_RULES)
    manager.set_custom_rule("shell_run", False)

    allowed, _ = manager.check("shell_run", {})
    assert allowed is False


# ============================================================
# check 测试：每种模式
# ============================================================


def test_check_allow_all() -> None:
    """ALLOW_ALL 模式下所有工具应允许。"""
    manager = PermissionModeManager(mode=PermissionMode.ALLOW_ALL)

    for tool in ["file_read", "file_write", "shell_run", "unknown"]:
        allowed, reason = manager.check(tool, {})
        assert allowed is True
        assert "ALLOW_ALL" in reason


def test_check_deny_all() -> None:
    """DENY_ALL 模式下所有工具应拒绝。"""
    manager = PermissionModeManager(mode=PermissionMode.DENY_ALL)

    for tool in ["file_read", "file_write", "shell_run"]:
        allowed, reason = manager.check(tool, {})
        assert allowed is False
        assert "DENY_ALL" in reason


def test_check_ask_for_writes_write_tool_allowed() -> None:
    """ASK_FOR_WRITES 模式下写工具 allowed=True（但需询问）。"""
    manager = PermissionModeManager(mode=PermissionMode.ASK_FOR_WRITES)

    allowed, reason = manager.check("file_write", {})
    assert allowed is True
    assert "写操作" in reason


def test_check_ask_for_writes_read_tool_allowed() -> None:
    """ASK_FOR_WRITES 模式下读工具 allowed=True。"""
    manager = PermissionModeManager(mode=PermissionMode.ASK_FOR_WRITES)

    allowed, reason = manager.check("file_read", {})
    assert allowed is True
    assert "读操作" in reason


def test_check_ask_for_bash_dangerous_tool() -> None:
    """ASK_FOR_BASH 模式下危险工具 allowed=True（需询问）。"""
    manager = PermissionModeManager(mode=PermissionMode.ASK_FOR_BASH)

    allowed, reason = manager.check("shell_run", {})
    assert allowed is True
    assert "Bash" in reason


def test_check_ask_for_bash_non_dangerous_tool() -> None:
    """ASK_FOR_BASH 模式下非危险工具 allowed=True。"""
    manager = PermissionModeManager(mode=PermissionMode.ASK_FOR_BASH)

    allowed, reason = manager.check("file_write", {})
    assert allowed is True
    assert "非 Bash" in reason


def test_check_ask_for_all_allowed() -> None:
    """ASK_FOR_ALL 模式下所有工具 allowed=True（需询问）。"""
    manager = PermissionModeManager(mode=PermissionMode.ASK_FOR_ALL)

    allowed, reason = manager.check("file_write", {})
    assert allowed is True
    assert "ASK_FOR_ALL" in reason


def test_check_custom_rules_configured_allowed() -> None:
    """CUSTOM_RULES 模式下已配置允许的工具 allowed=True。"""
    manager = PermissionModeManager(mode=PermissionMode.CUSTOM_RULES)
    manager.set_custom_rule("file_read", True)

    allowed, reason = manager.check("file_read", {})
    assert allowed is True
    assert "已允许" in reason


def test_check_custom_rules_configured_denied() -> None:
    """CUSTOM_RULES 模式下已配置禁止的工具 allowed=False。"""
    manager = PermissionModeManager(mode=PermissionMode.CUSTOM_RULES)
    manager.set_custom_rule("shell_run", False)

    allowed, reason = manager.check("shell_run", {})
    assert allowed is False
    assert "已禁止" in reason


def test_check_custom_rules_unconfigured_denied_by_default() -> None:
    """CUSTOM_RULES 模式下未配置的工具默认拒绝。"""
    manager = PermissionModeManager(mode=PermissionMode.CUSTOM_RULES)

    allowed, reason = manager.check("file_read", {})
    assert allowed is False
    assert "默认拒绝" in reason


def test_check_plan_mode_readonly_allowed() -> None:
    """PLAN_MODE 模式下只读工具 allowed=True。"""
    manager = PermissionModeManager(mode=PermissionMode.PLAN_MODE)

    allowed, reason = manager.check("file_read", {})
    assert allowed is True
    assert "只读" in reason


def test_check_plan_mode_write_denied() -> None:
    """PLAN_MODE 模式下写工具 allowed=False。"""
    manager = PermissionModeManager(mode=PermissionMode.PLAN_MODE)

    for tool in ["file_write", "file_edit", "shell_run"]:
        allowed, reason = manager.check(tool, {})
        assert allowed is False
        assert "禁止" in reason


# ============================================================
# should_ask 测试：每种模式
# ============================================================


def test_should_ask_allow_all_always_false() -> None:
    """ALLOW_ALL 模式 should_ask 始终 False。"""
    manager = PermissionModeManager(mode=PermissionMode.ALLOW_ALL)

    assert manager.should_ask("file_write") is False
    assert manager.should_ask("file_read") is False


def test_should_ask_deny_all_always_false() -> None:
    """DENY_ALL 模式 should_ask 始终 False。"""
    manager = PermissionModeManager(mode=PermissionMode.DENY_ALL)

    assert manager.should_ask("file_write") is False


def test_should_ask_ask_for_writes_only_write_tools() -> None:
    """ASK_FOR_WRITES 模式仅写工具需询问。"""
    manager = PermissionModeManager(mode=PermissionMode.ASK_FOR_WRITES)

    assert manager.should_ask("file_write") is True
    assert manager.should_ask("file_edit") is True
    assert manager.should_ask("shell_run") is True
    assert manager.should_ask("file_read") is False


def test_should_ask_ask_for_bash_only_dangerous() -> None:
    """ASK_FOR_BASH 模式仅危险工具需询问。"""
    manager = PermissionModeManager(mode=PermissionMode.ASK_FOR_BASH)

    assert manager.should_ask("shell_run") is True
    assert manager.should_ask("file_write") is False
    assert manager.should_ask("file_read") is False


def test_should_ask_ask_for_all_always_true() -> None:
    """ASK_FOR_ALL 模式所有工具都需询问。"""
    manager = PermissionModeManager(mode=PermissionMode.ASK_FOR_ALL)

    assert manager.should_ask("file_write") is True
    assert manager.should_ask("file_read") is True
    assert manager.should_ask("shell_run") is True


def test_should_ask_custom_rules_always_false() -> None:
    """CUSTOM_RULES 模式 should_ask 始终 False。"""
    manager = PermissionModeManager(mode=PermissionMode.CUSTOM_RULES)
    manager.set_custom_rule("file_read", True)

    assert manager.should_ask("file_read") is False
    assert manager.should_ask("file_write") is False


def test_should_ask_plan_mode_always_false() -> None:
    """PLAN_MODE 模式 should_ask 始终 False。"""
    manager = PermissionModeManager(mode=PermissionMode.PLAN_MODE)

    assert manager.should_ask("file_read") is False
    assert manager.should_ask("file_write") is False


# ============================================================
# get_description 测试
# ============================================================


def test_get_description_returns_text() -> None:
    """get_description 应返回描述文本。"""
    manager = PermissionModeManager(mode=PermissionMode.ALLOW_ALL)
    desc = manager.get_description()

    assert isinstance(desc, str)
    assert len(desc) > 0
    assert "全部允许" in desc


def test_get_description_for_each_mode() -> None:
    """每种模式都应有描述文本。"""
    for mode in PermissionMode:
        manager = PermissionModeManager(mode=mode)
        desc = manager.get_description()
        assert isinstance(desc, str)
        assert len(desc) > 0


def test_get_description_ask_for_writes() -> None:
    """ASK_FOR_WRITES 描述应含写入操作。"""
    manager = PermissionModeManager(mode=PermissionMode.ASK_FOR_WRITES)
    assert "写入" in manager.get_description()


def test_get_description_plan_mode() -> None:
    """PLAN_MODE 描述应含只读。"""
    manager = PermissionModeManager(mode=PermissionMode.PLAN_MODE)
    assert "只读" in manager.get_description()


# ============================================================
# list_modes 测试
# ============================================================


def test_list_modes_returns_seven_entries() -> None:
    """list_modes 应返回 7 个模式。"""
    modes = PermissionModeManager.list_modes()

    assert len(modes) == 7


def test_list_modes_entries_are_value_desc_tuples() -> None:
    """list_modes 每项应为 (value, desc) 元组。"""
    modes = PermissionModeManager.list_modes()

    for entry in modes:
        assert isinstance(entry, tuple)
        assert len(entry) == 2
        assert isinstance(entry[0], str)
        assert isinstance(entry[1], str)


def test_list_modes_contains_all_mode_values() -> None:
    """list_modes 应包含所有模式值。"""
    modes = PermissionModeManager.list_modes()
    values = [entry[0] for entry in modes]

    for mode in PermissionMode:
        assert mode.value in values


def test_list_modes_descriptions_nonempty() -> None:
    """list_modes 每个描述应非空。"""
    modes = PermissionModeManager.list_modes()

    for _value, desc in modes:
        assert len(desc) > 0
