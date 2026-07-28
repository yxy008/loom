"""策略门 PolicyGate。

对应 spec SubTask 8.2：高风险动作阻断与审批（T4 独立控制）。

PolicyGate 实现 ToolExecutor 接口，包装底层 ToolExecutor（如 ToolRegistry），
在执行前按以下顺序进行检查：
1. 权限检查（PermissionChecker）：工具白名单、风险等级、路径、shell/网络
2. 策略规则匹配（PolicyRule）：工具级约束、强制审批、显式禁止
3. 审批决策（ApprovalDecider）：IRREVERSIBLE 或规则要求审批时调用

任何检查未通过都转为失败的 Observation，不向上抛异常。
审批通过才放行到底层 executor 执行。

设计依据：
- T4 独立控制：策略门由代码执行，不依赖模型自觉服从
- IRREVERSIBLE 必须审批：默认 require_approval=True
- 审批方解耦：ApprovalDecider 为 Protocol，可注入人工审批或自动策略
"""

from __future__ import annotations

from typing import Any, Protocol

from src.agent.types import Action, Observation
from src.security.permissions import PermissionChecker
from src.security.types import (
    ApprovalDecision,
    ApprovalRequest,
    PolicyRule,
    SecurityError,
)
from src.tools.base import RiskLevel, ToolBase


class ApprovalDecider(Protocol):
    """审批决策器接口。

    实现方根据 ApprovalRequest 决定是否批准动作。
    典型实现：
    - 人工审批：CLI 弹窗确认
    - 自动策略：按规则自动批准（如受信任任务范围内）
    - 拒绝一切：测试或高安全场景

    注意：Protocol 方法可以是 async 或 sync，本接口采用 async 以兼容
    需要等待用户输入的审批场景。
    """

    async def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        """对审批请求作出决策。

        Args:
            request: 审批请求，含工具名、参数、风险等级、理由。

        Returns:
            审批决策。
        """
        ...


class _DenyAllDecider:
    """默认审批决策器：拒绝一切。

    PolicyGate 未注入 ApprovalDecider 时使用此默认实现，
    确保未配置审批方的场景下 IRREVERSIBLE 动作被拒绝（安全默认）。
    """

    async def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        """拒绝所有审批请求。

        Args:
            request: 审批请求。

        Returns:
            拒绝决策。
        """
        return ApprovalDecision(
            approved=False,
            reason="未配置审批方，默认拒绝高风险动作",
            approver="deny-all-default",
        )


class PolicyGate:
    """策略门。

    包装底层 ToolExecutor，在执行前进行安全检查。
    实现 ToolExecutor 接口，可直接替换 ToolRegistry 注入 AgentLoop。

    检查顺序（任一失败即返回失败 Observation）：
    1. 权限检查：工具白名单、风险等级、shell/网络、路径
    2. 策略规则匹配：显式禁止、强制审批
    3. 审批决策：IRREVERSIBLE 或规则要求时调用 ApprovalDecider

    设计原则：
    - 默认安全：未注入 ApprovalDecider 时 IRREVERSIBLE 动作被拒绝
    - 检查由代码执行：不依赖模型自觉（T4）
    - 错误不抛上层：所有拦截转为失败的 Observation
    """

    def __init__(
        self,
        executor: Any,
        *,
        permission_checker: PermissionChecker | None = None,
        rules: list[PolicyRule] | None = None,
        approval_decider: ApprovalDecider | None = None,
        tool_risk_lookup: dict[str, RiskLevel] | None = None,
    ) -> None:
        """初始化策略门。

        Args:
            executor: 底层工具执行器（需实现 async execute(Action) -> Observation）。
            permission_checker: 权限检查器，None 表示不做权限检查（不推荐）。
            rules: 策略规则列表，按顺序匹配。
            approval_decider: 审批决策器，None 时使用拒绝一切的默认实现。
            tool_risk_lookup: 工具名到风险等级的映射，None 时从 executor 推断。
        """
        self._executor = executor
        self._permission_checker = permission_checker
        self._rules = rules or []
        self._approval_decider: ApprovalDecider = approval_decider or _DenyAllDecider()
        self._tool_risk_lookup = tool_risk_lookup or {}

    # ------------------------------------------------------------
    # 配置方法
    # ------------------------------------------------------------

    def add_rule(self, rule: PolicyRule) -> "PolicyGate":
        """添加策略规则。

        Args:
            rule: 策略规则。

        Returns:
            self，支持链式调用。
        """
        self._rules.append(rule)
        return self

    def set_permission(self, permission_checker: PermissionChecker) -> None:
        """设置权限检查器。

        Args:
            permission_checker: 权限检查器实例。
        """
        self._permission_checker = permission_checker

    def register_tool_risk(self, tool_name: str, risk_level: RiskLevel) -> None:
        """注册工具风险等级。

        用于无法从 executor 推断风险等级的场景（如 MCP 工具）。

        Args:
            tool_name: 工具名。
            risk_level: 风险等级。
        """
        self._tool_risk_lookup[tool_name] = risk_level

    # ------------------------------------------------------------
    # ToolExecutor 接口实现
    # ------------------------------------------------------------

    async def execute(self, action: Action) -> Observation:
        """执行带安全检查的工具调用。

        检查顺序：
        1. 解析工具风险等级
        2. 权限检查（工具白名单、风险等级、路径、shell/网络）
        3. 策略规则匹配（显式禁止、强制审批）
        4. 审批决策（IRREVERSIBLE 或规则要求时）
        5. 放行到底层 executor

        所有拦截转为失败的 Observation，不向上抛异常。

        Args:
            action: 工具调用 Action。

        Returns:
            Observation，含 success / output / error / metadata。
        """
        tool_name = action.tool_name or ""

        # 1. 解析风险等级
        risk_level = self._resolve_risk_level(tool_name)

        # 2. 权限检查
        if self._permission_checker is not None:
            try:
                self._permission_checker.check_tool(tool_name)
                self._permission_checker.check_risk(risk_level)
                self._check_action_specific_permissions(action, risk_level)
            except SecurityError as error:
                return self._error_to_observation(error, tool_name)

        # 3. 策略规则匹配
        matched_rule = self._match_rule(tool_name)
        if matched_rule is not None:
            if matched_rule.deny:
                return self._error_to_observation(
                    SecurityError(
                        "policy_denied",
                        f"工具 '{tool_name}' 被策略规则禁止: "
                        f"{matched_rule.description or '无描述'}",
                    ),
                    tool_name,
                )
            if matched_rule.max_risk_level is not RiskLevel.IRREVERSIBLE:
                # 规则限制了最大风险等级
                max_priority = _risk_priority(matched_rule.max_risk_level)
                if _risk_priority(risk_level) > max_priority:
                    return self._error_to_observation(
                        SecurityError(
                            "risk_exceeded",
                            f"工具 '{tool_name}' 风险等级 {risk_level.value} "
                            f"超过规则上限 {matched_rule.max_risk_level.value}",
                        ),
                        tool_name,
                    )

        # 4. 审批决策
        need_approval = risk_level is RiskLevel.IRREVERSIBLE
        if matched_rule is not None and matched_rule.require_approval:
            need_approval = True

        if need_approval:
            request = ApprovalRequest(
                tool_name=tool_name,
                args=action.args,
                risk_level=risk_level,
                reason=action.reason,
            )
            try:
                decision = await self._approval_decider.decide(request)
            except Exception as error:  # noqa: BLE001
                wrapped = SecurityError(
                    "approval_error",
                    f"审批决策器异常: {type(error).__name__}: {error}",
                )
                return self._error_to_observation(wrapped, tool_name)

            if not decision.approved:
                return self._error_to_observation(
                    SecurityError(
                        "approval_rejected",
                        f"动作未获审批: {decision.reason}",
                    ),
                    tool_name,
                )
            # 审批通过，记录 approver 到 metadata 后放行

        # 5. 放行到底层 executor
        return await self._executor.execute(action)

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _resolve_risk_level(self, tool_name: str) -> RiskLevel:
        """解析工具的风险等级。

        优先级：
        1. tool_risk_lookup 显式注册
        2. 从 executor 的工具注册表推断（若 executor 是 ToolRegistry）
        3. 默认 IRREVERSIBLE（安全默认）

        Args:
            tool_name: 工具名。

        Returns:
            风险等级。
        """
        if tool_name in self._tool_risk_lookup:
            return self._tool_risk_lookup[tool_name]

        # 尝试从 executor 推断（ToolRegistry 有 get 方法）
        getter = getattr(self._executor, "get", None)
        if callable(getter):
            tool = getter(tool_name)
            if isinstance(tool, ToolBase):
                return tool.risk_level

        # 安全默认：未知工具视为不可逆
        return RiskLevel.IRREVERSIBLE

    def _match_rule(self, tool_name: str) -> PolicyRule | None:
        """匹配首个适用的策略规则。

        Args:
            tool_name: 工具名。

        Returns:
            首个匹配的规则，无匹配时返回 None。
        """
        for rule in self._rules:
            if rule.tool_name and rule.tool_name != tool_name:
                continue
            return rule
        return None

    def _check_action_specific_permissions(
        self, action: Action, risk_level: RiskLevel
    ) -> None:
        """检查动作特定的权限（路径、shell、网络）。

        根据 action 的具体参数调用对应的权限检查。
        无法判断具体影响的动作跳过（由风险等级检查兜底）。

        Args:
            action: 工具调用 Action。
            risk_level: 已解析的风险等级。

        Raises:
            SecurityError: 权限不足时。
        """
        assert self._permission_checker is not None
        args = action.args

        # shell 类工具检查 shell 权限
        if action.tool_name in ("shell", "bash", "sh", "cmd"):
            self._permission_checker.check_shell()

        # 网络类工具检查网络权限
        if action.tool_name in ("http_request", "fetch", "web_search"):
            self._permission_checker.check_network()

        # 带路径参数的工具检查路径权限
        for path_key in ("path", "file_path", "file", "filename"):
            if path_key in args and isinstance(args[path_key], str):
                self._permission_checker.check_path(args[path_key])

    @staticmethod
    def _error_to_observation(
        error: SecurityError, tool_name: str
    ) -> Observation:
        """把 SecurityError 转为失败的 Observation。

        Args:
            error: 安全错误。
            tool_name: 工具名。

        Returns:
            失败的 Observation。
        """
        return Observation(
            tool_name=tool_name,
            success=False,
            output="",
            error=f"[{error.code}] {error.message}",
            metadata={"error_code": error.code, "blocked_by": "policy_gate"},
        )


def _risk_priority(level: RiskLevel) -> int:
    """返回风险等级的优先级数值。

    Args:
        level: 风险等级。

    Returns:
        优先级数值，越大风险越高。
    """
    return {RiskLevel.READONLY: 0, RiskLevel.REVERSIBLE: 1, RiskLevel.IRREVERSIBLE: 2}[
        level
    ]
