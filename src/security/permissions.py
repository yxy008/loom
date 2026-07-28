"""最小权限绑定。

对应 spec SubTask 8.3：按任务范围绑定身份、数据范围、网络权限。

设计依据：
- T4 独立控制：权限检查由代码执行，不依赖模型自觉
- 最小权限：每个任务绑定独立 Permission，默认拒绝所有，按需开放
- 任务范围隔离：不同任务的 Permission 互不影响，任务结束释放

Permission 描述"允许做什么"，PermissionChecker 执行具体检查。
PolicyGate 在工具执行前调用 PermissionChecker 进行检查。
"""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass, field

from src.security.types import SecurityError
from src.tools.base import RiskLevel


# 风险等级优先级（数值越大风险越高）
_RISK_PRIORITY: dict[RiskLevel, int] = {
    RiskLevel.READONLY: 0,
    RiskLevel.REVERSIBLE: 1,
    RiskLevel.IRREVERSIBLE: 2,
}


def _normalize_path(path: str) -> str:
    """规范化路径用于比较。

    统一为绝对路径、小写、正斜杠，便于 glob 匹配。

    Args:
        path: 原始路径。

    Returns:
        规范化后的路径。
    """
    absolute = os.path.abspath(path)
    normalized = absolute.replace("\\", "/").lower()
    return normalized


@dataclass
class Permission:
    """任务级权限绑定。

    对应 spec "最小权限绑定"：按任务范围绑定身份、数据范围、网络权限。

    设计原则：
    - 默认最小化：未显式开放的权限默认拒绝
    - 路径白名单：allowed_paths 为空表示禁止访问任何路径
    - 工具白名单：allowed_tools 为 None 表示允许所有已注册工具，
      为空 list 表示禁止任何工具
    - 风险上限：max_risk_level 限制可执行动作的最高风险等级

    属性说明：
    - identity: 任务身份标识（如 contract_id 或 session_id）
    - allowed_paths: 允许访问的路径 glob 模式列表
    - denied_paths: 显式禁止的路径 glob 模式列表（优先级高于 allowed）
    - allow_network: 是否允许网络访问
    - allow_shell: 是否允许 shell 执行
    - max_risk_level: 允许的最大风险等级
    - allowed_tools: 允许的工具名列表（None 表示全部允许）
    - denied_tools: 显式禁止的工具名列表
    """

    identity: str = ""
    allowed_paths: list[str] = field(default_factory=list)
    denied_paths: list[str] = field(default_factory=list)
    allow_network: bool = False
    allow_shell: bool = False
    max_risk_level: RiskLevel = RiskLevel.REVERSIBLE
    allowed_tools: list[str] | None = None
    denied_tools: list[str] = field(default_factory=list)

    @classmethod
    def readonly(cls, identity: str = "") -> "Permission":
        """构造只读权限（默认安全配置）。

        Args:
            identity: 任务身份标识。

        Returns:
            只读权限实例（只允许 READONLY 动作）。
        """
        return cls(
            identity=identity,
            allowed_paths=[],
            allow_network=False,
            allow_shell=False,
            max_risk_level=RiskLevel.READONLY,
            allowed_tools=None,
        )

    @classmethod
    def full_access(cls, identity: str = "") -> "Permission":
        """构造完全权限（仅用于受信任场景）。

        Args:
            identity: 任务身份标识。

        Returns:
            完全权限实例（允许所有风险等级，需配合审批门使用）。
        """
        return cls(
            identity=identity,
            allowed_paths=["**"],
            allow_network=True,
            allow_shell=True,
            max_risk_level=RiskLevel.IRREVERSIBLE,
            allowed_tools=None,
        )


class PermissionChecker:
    """权限检查器。

    封装对 Permission 的具体检查逻辑，供 PolicyGate 调用。
    每个检查方法在权限不足时抛 SecurityError，由 PolicyGate 捕获转为 Observation。

    设计原则：
    - 检查由代码执行，不依赖模型自觉（T4）
    - 显式拒绝优先于允许（denied_paths 优先于 allowed_paths）
    - 路径匹配使用 glob 模式，支持通配符
    """

    def __init__(self, permission: Permission) -> None:
        """初始化权限检查器。

        Args:
            permission: 绑定的任务权限。
        """
        self._permission = permission

    @property
    def permission(self) -> Permission:
        """返回绑定的权限对象。"""
        return self._permission

    # ------------------------------------------------------------
    # 工具级检查
    # ------------------------------------------------------------

    def check_tool(self, tool_name: str) -> None:
        """检查工具是否允许使用。

        校验顺序：
        1. denied_tools 优先（显式禁止）
        2. allowed_tools 白名单（None 表示全部允许）

        Args:
            tool_name: 工具名。

        Raises:
            SecurityError: 工具被禁止时。
        """
        if tool_name in self._permission.denied_tools:
            raise SecurityError(
                "permission_denied",
                f"工具 '{tool_name}' 被显式禁止使用",
            )
        allowed = self._permission.allowed_tools
        if allowed is not None and tool_name not in allowed:
            raise SecurityError(
                "permission_denied",
                f"工具 '{tool_name}' 不在允许列表内",
            )

    def check_risk(self, risk_level: RiskLevel) -> None:
        """检查风险等级是否在允许范围内。

        Args:
            risk_level: 待检查的风险等级。

        Raises:
            SecurityError: 风险等级超过上限时。
        """
        max_priority = _RISK_PRIORITY[self._permission.max_risk_level]
        actual_priority = _RISK_PRIORITY[risk_level]
        if actual_priority > max_priority:
            raise SecurityError(
                "risk_exceeded",
                f"风险等级 {risk_level.value} 超过允许上限 "
                f"{self._permission.max_risk_level.value}",
            )

    def check_shell(self) -> None:
        """检查是否允许 shell 执行。

        Raises:
            SecurityError: 不允许 shell 时。
        """
        if not self._permission.allow_shell:
            raise SecurityError(
                "permission_denied",
                "当前任务权限不允许执行 shell 命令",
            )

    def check_network(self) -> None:
        """检查是否允许网络访问。

        Raises:
            SecurityError: 不允许网络时。
        """
        if not self._permission.allow_network:
            raise SecurityError(
                "permission_denied",
                "当前任务权限不允许网络访问",
            )

    # ------------------------------------------------------------
    # 路径检查
    # ------------------------------------------------------------

    def check_path(self, path: str) -> None:
        """检查路径是否在允许访问范围内。

        校验顺序：
        1. denied_paths 优先（显式禁止）
        2. allowed_paths 白名单匹配（支持 glob）

        Args:
            path: 待检查的路径。

        Raises:
            SecurityError: 路径被禁止或不在白名单时。
        """
        normalized = _normalize_path(path)

        # 1. 显式禁止优先
        for pattern in self._permission.denied_paths:
            if self._match_path(normalized, pattern):
                raise SecurityError(
                    "permission_denied",
                    f"路径 '{path}' 被显式禁止访问",
                )

        # 2. 白名单匹配
        if not self._permission.allowed_paths:
            raise SecurityError(
                "permission_denied",
                f"路径 '{path}' 不在允许范围内（白名单为空）",
            )

        for pattern in self._permission.allowed_paths:
            if self._match_path(normalized, pattern):
                return

        raise SecurityError(
            "permission_denied",
            f"路径 '{path}' 不在允许范围内",
        )

    @staticmethod
    def _match_path(normalized_path: str, pattern: str) -> bool:
        """匹配路径与 glob 模式。

        Args:
            normalized_path: 已规范化的路径。
            pattern: glob 模式（会被规范化）。

        Returns:
            是否匹配。
        """
        normalized_pattern = _normalize_path(pattern)
        if fnmatch.fnmatch(normalized_path, normalized_pattern):
            return True
        # 支持目录前缀匹配：pattern 以 ** 结尾时，匹配其下所有子路径
        if normalized_pattern.endswith("**"):
            prefix = normalized_pattern.rstrip("*").rstrip("/")
            if normalized_path.startswith(prefix):
                return True
        return False
