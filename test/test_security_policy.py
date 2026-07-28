"""策略门 PolicyGate 测试用例。

覆盖 src/security/policy.py 的主要功能：
- PolicyGate 包装 ToolExecutor 实现 ToolExecutor 接口
- READONLY 工具默认放行
- IRREVERSIBLE 工具默认被拒（DenyAllDecider）
- IRREVERSIBLE 工具审批通过后放行
- 权限检查（工具白名单、风险等级、shell、路径）
- 策略规则（deny、require_approval、max_risk_level）
- 风险等级解析（tool_risk_lookup、从 executor 推断、默认 IRREVERSIBLE）

使用 asyncio.run() 避免引入 pytest-asyncio 依赖。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from src.agent.types import Action, Observation
from src.security.permissions import Permission, PermissionChecker
from src.security.policy import PolicyGate
from src.security.types import (
    ApprovalDecision,
    ApprovalRequest,
    PolicyRule,
    SecurityError,
)
from src.tools.base import RiskLevel, ToolBase, ToolResult


# ============================================================
# 测试辅助：mock 执行器与审批方
# ============================================================


class _MockExecutor:
    """模拟工具执行器，记录调用并返回预设结果。"""

    def __init__(
        self,
        result: Observation | None = None,
        tools: dict[str, ToolBase] | None = None,
    ) -> None:
        self._result = result
        self._tools = tools or {}
        self.calls: list[Action] = []

    async def execute(self, action: Action) -> Observation:
        self.calls.append(action)
        if self._result is not None:
            return self._result
        return Observation(
            tool_name=action.tool_name or "",
            success=True,
            output="executed",
        )

    def get(self, name: str) -> ToolBase | None:
        """模拟 ToolRegistry.get 接口，供 PolicyGate 推断风险等级。"""
        return self._tools.get(name)


class _ApproveAllDecider:
    """批准所有审批请求的决策器。"""

    async def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(
            approved=True,
            reason="测试自动批准",
            approver="test-approve-all",
        )


class _DenyAllDecider:
    """拒绝所有审批请求的决策器。"""

    async def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(
            approved=False,
            reason="测试自动拒绝",
            approver="test-deny-all",
        )


class _ErrorDecider:
    """审批时抛异常的决策器，用于测试异常处理。"""

    async def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        raise RuntimeError("审批决策器内部错误")


class _DummyTool(ToolBase):
    """用于测试的虚拟工具，可配置风险等级。"""

    def __init__(self, name: str, risk_level: RiskLevel) -> None:
        self.name = name
        self.risk_level = risk_level
        self.description = f"测试工具 {name}"

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        return ToolResult.success_result(f"{self.name} executed")


def _run(coro: Any) -> Any:
    """同步运行协程，避免 pytest-asyncio 依赖。"""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_closed():
            raise RuntimeError("loop closed")
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


# ============================================================
# PolicyGate 基础放行测试
# ============================================================


def test_policy_gate_readonly_passthrough() -> None:
    """READONLY 工具应直接放行（无需审批）。"""
    executor = _MockExecutor()
    gate = PolicyGate(executor, tool_risk_lookup={"file_read": RiskLevel.READONLY})
    action = Action(kind="tool_call", tool_name="file_read", args={})

    observation = _run(gate.execute(action))

    assert observation.success is True
    assert len(executor.calls) == 1
    assert executor.calls[0].tool_name == "file_read"


def test_policy_gate_reversible_passthrough() -> None:
    """REVERSIBLE 工具应直接放行（无需审批）。"""
    executor = _MockExecutor()
    gate = PolicyGate(
        executor,
        tool_risk_lookup={"file_write": RiskLevel.REVERSIBLE},
    )
    action = Action(kind="tool_call", tool_name="file_write", args={})

    observation = _run(gate.execute(action))

    assert observation.success is True
    assert len(executor.calls) == 1


# ============================================================
# PolicyGate IRREVERSIBLE 审批测试
# ============================================================


def test_policy_gate_irreversible_denied_by_default() -> None:
    """未注入审批方时，IRREVERSIBLE 动作应被默认拒绝。"""
    executor = _MockExecutor()
    gate = PolicyGate(
        executor,
        tool_risk_lookup={"shell": RiskLevel.IRREVERSIBLE},
    )
    action = Action(kind="tool_call", tool_name="shell", args={})

    observation = _run(gate.execute(action))

    assert observation.success is False
    assert "approval_rejected" in (observation.error or "")
    assert len(executor.calls) == 0  # 未放行到底层 executor


def test_policy_gate_irreversible_approved() -> None:
    """IRREVERSIBLE 动作在审批通过后应放行。"""
    executor = _MockExecutor()
    gate = PolicyGate(
        executor,
        tool_risk_lookup={"shell": RiskLevel.IRREVERSIBLE},
        approval_decider=_ApproveAllDecider(),
    )
    action = Action(kind="tool_call", tool_name="shell", args={})

    observation = _run(gate.execute(action))

    assert observation.success is True
    assert len(executor.calls) == 1


def test_policy_gate_irreversible_rejected() -> None:
    """IRREVERSIBLE 动作在审批拒绝后应返回失败。"""
    executor = _MockExecutor()
    gate = PolicyGate(
        executor,
        tool_risk_lookup={"shell": RiskLevel.IRREVERSIBLE},
        approval_decider=_DenyAllDecider(),
    )
    action = Action(kind="tool_call", tool_name="shell", args={})

    observation = _run(gate.execute(action))

    assert observation.success is False
    assert "approval_rejected" in (observation.error or "")
    assert len(executor.calls) == 0


def test_policy_gate_approval_error_handled() -> None:
    """审批决策器抛异常时应被捕获转为失败 Observation。"""
    executor = _MockExecutor()
    gate = PolicyGate(
        executor,
        tool_risk_lookup={"shell": RiskLevel.IRREVERSIBLE},
        approval_decider=_ErrorDecider(),
    )
    action = Action(kind="tool_call", tool_name="shell", args={})

    observation = _run(gate.execute(action))

    assert observation.success is False
    assert "approval_error" in (observation.error or "")
    assert len(executor.calls) == 0


# ============================================================
# PolicyGate 权限检查测试
# ============================================================


def test_policy_gate_permission_blocks_disallowed_tool() -> None:
    """权限检查应拦截不在白名单内的工具。"""
    executor = _MockExecutor()
    checker = PermissionChecker(
        Permission(allowed_tools=["file_read"], max_risk_level=RiskLevel.READONLY)
    )
    gate = PolicyGate(
        executor,
        permission_checker=checker,
        tool_risk_lookup={"shell": RiskLevel.IRREVERSIBLE},
    )
    action = Action(kind="tool_call", tool_name="shell", args={})

    observation = _run(gate.execute(action))

    assert observation.success is False
    assert "permission_denied" in (observation.error or "")
    assert len(executor.calls) == 0


def test_policy_gate_permission_blocks_high_risk() -> None:
    """权限检查应拦截超过风险上限的动作。"""
    executor = _MockExecutor()
    checker = PermissionChecker(
        Permission(max_risk_level=RiskLevel.READONLY)
    )
    gate = PolicyGate(
        executor,
        permission_checker=checker,
        tool_risk_lookup={"file_write": RiskLevel.REVERSIBLE},
    )
    action = Action(kind="tool_call", tool_name="file_write", args={})

    observation = _run(gate.execute(action))

    assert observation.success is False
    assert "risk_exceeded" in (observation.error or "")


def test_policy_gate_permission_blocks_shell() -> None:
    """不允许 shell 时应拦截 shell 工具调用。"""
    executor = _MockExecutor()
    checker = PermissionChecker(
        Permission(allow_shell=False, max_risk_level=RiskLevel.IRREVERSIBLE)
    )
    gate = PolicyGate(
        executor,
        permission_checker=checker,
        tool_risk_lookup={"shell": RiskLevel.IRREVERSIBLE},
        approval_decider=_ApproveAllDecider(),
    )
    action = Action(kind="tool_call", tool_name="shell", args={})

    observation = _run(gate.execute(action))

    assert observation.success is False
    assert "permission_denied" in (observation.error or "")
    assert "shell" in (observation.error or "")


def test_policy_gate_permission_blocks_path() -> None:
    """路径不在白名单时应拦截带路径参数的工具调用。"""
    executor = _MockExecutor()
    checker = PermissionChecker(
        Permission(
            allowed_paths=["/tmp/*"],
            max_risk_level=RiskLevel.REVERSIBLE,
        )
    )
    gate = PolicyGate(
        executor,
        permission_checker=checker,
        tool_risk_lookup={"file_write": RiskLevel.REVERSIBLE},
    )
    action = Action(
        kind="tool_call",
        tool_name="file_write",
        args={"path": "/etc/passwd"},
    )

    observation = _run(gate.execute(action))

    assert observation.success is False
    assert "permission_denied" in (observation.error or "")


def test_policy_gate_permission_allows_path_in_whitelist() -> None:
    """路径在白名单内时应放行。"""
    executor = _MockExecutor()
    checker = PermissionChecker(
        Permission(
            allowed_paths=["/tmp/*"],
            max_risk_level=RiskLevel.REVERSIBLE,
        )
    )
    gate = PolicyGate(
        executor,
        permission_checker=checker,
        tool_risk_lookup={"file_write": RiskLevel.REVERSIBLE},
    )
    action = Action(
        kind="tool_call",
        tool_name="file_write",
        args={"path": "/tmp/test.txt"},
    )

    observation = _run(gate.execute(action))

    assert observation.success is True
    assert len(executor.calls) == 1


# ============================================================
# PolicyGate 策略规则测试
# ============================================================


def test_policy_gate_rule_deny() -> None:
    """deny 规则应直接拒绝工具调用。"""
    executor = _MockExecutor()
    gate = PolicyGate(
        executor,
        rules=[PolicyRule(tool_name="shell", deny=True, description="禁用 shell")],
        tool_risk_lookup={"shell": RiskLevel.IRREVERSIBLE},
        approval_decider=_ApproveAllDecider(),
    )
    action = Action(kind="tool_call", tool_name="shell", args={})

    observation = _run(gate.execute(action))

    assert observation.success is False
    assert "policy_denied" in (observation.error or "")
    assert len(executor.calls) == 0


def test_policy_gate_rule_require_approval() -> None:
    """require_approval 规则应强制 READONLY 工具也需审批。"""
    executor = _MockExecutor()
    gate = PolicyGate(
        executor,
        rules=[
            PolicyRule(
                tool_name="file_read",
                require_approval=True,
            )
        ],
        tool_risk_lookup={"file_read": RiskLevel.READONLY},
        approval_decider=_DenyAllDecider(),
    )
    action = Action(kind="tool_call", tool_name="file_read", args={})

    observation = _run(gate.execute(action))

    assert observation.success is False
    assert "approval_rejected" in (observation.error or "")


def test_policy_gate_rule_max_risk_level() -> None:
    """规则 max_risk_level 应限制工具风险等级。"""
    executor = _MockExecutor()
    gate = PolicyGate(
        executor,
        rules=[
            PolicyRule(
                tool_name="file_write",
                max_risk_level=RiskLevel.READONLY,
            )
        ],
        tool_risk_lookup={"file_write": RiskLevel.REVERSIBLE},
    )
    action = Action(kind="tool_call", tool_name="file_write", args={})

    observation = _run(gate.execute(action))

    assert observation.success is False
    assert "risk_exceeded" in (observation.error or "")


def test_policy_gate_rule_match_all_tools() -> None:
    """tool_name 为空的规则应匹配所有工具。"""
    executor = _MockExecutor()
    gate = PolicyGate(
        executor,
        rules=[PolicyRule(tool_name="", require_approval=True)],
        tool_risk_lookup={"file_read": RiskLevel.READONLY},
        approval_decider=_ApproveAllDecider(),
    )
    action = Action(kind="tool_call", tool_name="file_read", args={})

    observation = _run(gate.execute(action))

    assert observation.success is True
    assert len(executor.calls) == 1


def test_policy_gate_add_rule_chained() -> None:
    """add_rule 应支持链式调用。"""
    executor = _MockExecutor()
    gate = PolicyGate(executor)
    result = gate.add_rule(PolicyRule(tool_name="a")).add_rule(
        PolicyRule(tool_name="b")
    )
    assert result is gate


# ============================================================
# PolicyGate 风险等级解析测试
# ============================================================


def test_policy_gate_resolve_risk_from_tool_registry() -> None:
    """应从 executor 的工具注册表推断风险等级。"""
    tool = _DummyTool("custom_tool", RiskLevel.READONLY)
    executor = _MockExecutor(tools={"custom_tool": tool})
    gate = PolicyGate(executor, approval_decider=_ApproveAllDecider())
    action = Action(kind="tool_call", tool_name="custom_tool", args={})

    observation = _run(gate.execute(action))

    assert observation.success is True
    assert len(executor.calls) == 1


def test_policy_gate_unknown_tool_defaults_irreversible() -> None:
    """未知工具应默认为 IRREVERSIBLE，需审批。"""
    executor = _MockExecutor()
    gate = PolicyGate(executor, approval_decider=_DenyAllDecider())
    action = Action(kind="tool_call", tool_name="unknown_tool", args={})

    observation = _run(gate.execute(action))

    assert observation.success is False
    assert "approval_rejected" in (observation.error or "")


def test_policy_gate_register_tool_risk_overrides_inference() -> None:
    """register_tool_risk 应优先于从 executor 推断。"""
    tool = _DummyTool("custom_tool", RiskLevel.IRREVERSIBLE)
    executor = _MockExecutor(tools={"custom_tool": tool})
    gate = PolicyGate(executor)
    gate.register_tool_risk("custom_tool", RiskLevel.READONLY)
    action = Action(kind="tool_call", tool_name="custom_tool", args={})

    observation = _run(gate.execute(action))

    assert observation.success is True  # READONLY 无需审批


def test_policy_gate_set_permission() -> None:
    """set_permission 应在初始化后设置权限检查器。"""
    executor = _MockExecutor()
    gate = PolicyGate(executor, tool_risk_lookup={"file_read": RiskLevel.READONLY})
    gate.set_permission(
        PermissionChecker(
            Permission(allowed_tools=["file_read"], max_risk_level=RiskLevel.READONLY)
        )
    )
    action = Action(kind="tool_call", tool_name="file_read", args={})

    observation = _run(gate.execute(action))

    assert observation.success is True


# ============================================================
# PolicyGate 元数据测试
# ============================================================


def test_policy_gate_blocked_observation_has_metadata() -> None:
    """被拦截的 Observation 应含 blocked_by=policy_gate 元数据。"""
    executor = _MockExecutor()
    gate = PolicyGate(
        executor,
        rules=[PolicyRule(tool_name="shell", deny=True)],
        tool_risk_lookup={"shell": RiskLevel.IRREVERSIBLE},
    )
    action = Action(kind="tool_call", tool_name="shell", args={})

    observation = _run(gate.execute(action))

    assert observation.metadata.get("blocked_by") == "policy_gate"
    assert "error_code" in observation.metadata
