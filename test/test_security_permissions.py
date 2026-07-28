"""权限绑定与检查器测试用例。

覆盖 src/security/permissions.py 的主要功能：
- Permission 默认值与工厂方法
- PermissionChecker 工具白名单检查
- PermissionChecker 风险等级检查
- PermissionChecker shell / 网络权限检查
- PermissionChecker 路径白名单与黑名单检查
"""

from __future__ import annotations

import pytest

from src.security.permissions import Permission, PermissionChecker
from src.security.types import SecurityError
from src.tools.base import RiskLevel


# ============================================================
# Permission 默认值与工厂方法测试
# ============================================================


def test_permission_defaults() -> None:
    """Permission 默认应为最小权限（只读、无网络、无 shell）。"""
    perm = Permission()
    assert perm.identity == ""
    assert perm.allowed_paths == []
    assert perm.denied_paths == []
    assert perm.allow_network is False
    assert perm.allow_shell is False
    assert perm.max_risk_level is RiskLevel.REVERSIBLE
    assert perm.allowed_tools is None
    assert perm.denied_tools == []


def test_permission_readonly_factory() -> None:
    """readonly 工厂方法应构造只读权限。"""
    perm = Permission.readonly(identity="task-001")
    assert perm.identity == "task-001"
    assert perm.max_risk_level is RiskLevel.READONLY
    assert perm.allow_network is False
    assert perm.allow_shell is False


def test_permission_full_access_factory() -> None:
    """full_access 工厂方法应构造完全权限。"""
    perm = Permission.full_access(identity="admin")
    assert perm.identity == "admin"
    assert perm.max_risk_level is RiskLevel.IRREVERSIBLE
    assert perm.allow_network is True
    assert perm.allow_shell is True
    assert "**" in perm.allowed_paths


# ============================================================
# PermissionChecker 工具白名单检查测试
# ============================================================


def test_check_tool_allowed_when_none() -> None:
    """allowed_tools 为 None 时应允许所有工具。"""
    checker = PermissionChecker(Permission(allowed_tools=None))
    checker.check_tool("shell")  # 不抛异常
    checker.check_tool("file_read")  # 不抛异常


def test_check_tool_allowed_in_whitelist() -> None:
    """工具在白名单内应通过。"""
    checker = PermissionChecker(
        Permission(allowed_tools=["file_read", "file_write"])
    )
    checker.check_tool("file_read")  # 不抛异常
    checker.check_tool("file_write")  # 不抛异常


def test_check_tool_denied_explicit() -> None:
    """denied_tools 应优先于 allowed_tools 拒绝。"""
    checker = PermissionChecker(
        Permission(
            allowed_tools=["file_read", "shell"],
            denied_tools=["shell"],
        )
    )
    with pytest.raises(SecurityError, match="显式禁止"):
        checker.check_tool("shell")


def test_check_tool_not_in_whitelist() -> None:
    """工具不在白名单内应抛 SecurityError。"""
    checker = PermissionChecker(
        Permission(allowed_tools=["file_read"])
    )
    with pytest.raises(SecurityError, match="不在允许列表"):
        checker.check_tool("shell")


# ============================================================
# PermissionChecker 风险等级检查测试
# ============================================================


def test_check_risk_within_limit() -> None:
    """风险等级在上限内应通过。"""
    checker = PermissionChecker(
        Permission(max_risk_level=RiskLevel.REVERSIBLE)
    )
    checker.check_risk(RiskLevel.READONLY)  # 不抛异常
    checker.check_risk(RiskLevel.REVERSIBLE)  # 不抛异常


def test_check_risk_exceeds_limit() -> None:
    """风险等级超过上限应抛 SecurityError。"""
    checker = PermissionChecker(
        Permission(max_risk_level=RiskLevel.READONLY)
    )
    with pytest.raises(SecurityError, match="风险等级"):
        checker.check_risk(RiskLevel.REVERSIBLE)


def test_check_risk_irreversible_exceeds_reversible() -> None:
    """IRREVERSIBLE 超过 REVERSIBLE 上限应被拒。"""
    checker = PermissionChecker(
        Permission(max_risk_level=RiskLevel.REVERSIBLE)
    )
    with pytest.raises(SecurityError):
        checker.check_risk(RiskLevel.IRREVERSIBLE)


# ============================================================
# PermissionChecker shell / 网络权限检查测试
# ============================================================


def test_check_shell_allowed() -> None:
    """允许 shell 时应通过。"""
    checker = PermissionChecker(Permission(allow_shell=True))
    checker.check_shell()  # 不抛异常


def test_check_shell_denied() -> None:
    """不允许 shell 时应抛 SecurityError。"""
    checker = PermissionChecker(Permission(allow_shell=False))
    with pytest.raises(SecurityError, match="shell"):
        checker.check_shell()


def test_check_network_allowed() -> None:
    """允许网络时应通过。"""
    checker = PermissionChecker(Permission(allow_network=True))
    checker.check_network()  # 不抛异常


def test_check_network_denied() -> None:
    """不允许网络时应抛 SecurityError。"""
    checker = PermissionChecker(Permission(allow_network=False))
    with pytest.raises(SecurityError, match="网络"):
        checker.check_network()


# ============================================================
# PermissionChecker 路径检查测试
# ============================================================


def test_check_path_empty_whitelist_denies_all() -> None:
    """白名单为空时应拒绝所有路径。"""
    checker = PermissionChecker(Permission(allowed_paths=[]))
    with pytest.raises(SecurityError, match="白名单为空"):
        checker.check_path("/tmp/test.txt")


def test_check_path_in_whitelist() -> None:
    """路径在白名单内应通过。"""
    checker = PermissionChecker(
        Permission(allowed_paths=["/tmp/*", "/home/user/**"])
    )
    checker.check_path("/tmp/test.txt")  # 不抛异常


def test_check_path_not_in_whitelist() -> None:
    """路径不在白名单内应抛 SecurityError。"""
    checker = PermissionChecker(
        Permission(allowed_paths=["/tmp/*"])
    )
    with pytest.raises(SecurityError, match="不在允许范围内"):
        checker.check_path("/etc/passwd")


def test_check_path_denied_overrides_allowed() -> None:
    """denied_paths 应优先于 allowed_paths。"""
    checker = PermissionChecker(
        Permission(
            allowed_paths=["/tmp/*"],
            denied_paths=["/tmp/secret.txt"],
        )
    )
    with pytest.raises(SecurityError, match="显式禁止"):
        checker.check_path("/tmp/secret.txt")


def test_check_path_glob_double_star() -> None:
    """** 模式应匹配子目录下所有路径。"""
    checker = PermissionChecker(
        Permission(allowed_paths=["/home/user/**"])
    )
    checker.check_path("/home/user/docs/file.txt")  # 不抛异常
    checker.check_path("/home/user/projects/src/main.py")  # 不抛异常


def test_check_path_relative_normalized() -> None:
    """相对路径应被规范化为绝对路径后匹配。"""
    checker = PermissionChecker(
        Permission(allowed_paths=["**"])
    )
    checker.check_path("relative/path.txt")  # 不抛异常


def test_check_path_windows_backslash_normalized() -> None:
    """Windows 反斜杠路径应被规范化。"""
    checker = PermissionChecker(
        Permission(allowed_paths=["C:/tmp/**"])
    )
    # Windows 路径反斜杠应被规范化为正斜杠后匹配
    checker.check_path("C:\\tmp\\test.txt")  # 不抛异常


# ============================================================
# PermissionChecker 属性访问测试
# ============================================================


def test_permission_checker_property() -> None:
    """permission 属性应返回绑定的 Permission 对象。"""
    perm = Permission(identity="test-001")
    checker = PermissionChecker(perm)
    assert checker.permission is perm
    assert checker.permission.identity == "test-001"
