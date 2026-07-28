"""安全层数据结构测试用例。

覆盖 src/security/types.py 的主要功能：
- SecurityError 错误码与消息
- ApprovalRequest 默认值与自定义值
- ApprovalDecision 默认值与自定义值
- PolicyRule 默认值与自定义值
"""

from __future__ import annotations

import pytest

from src.security.types import (
    ApprovalDecision,
    ApprovalRequest,
    PolicyRule,
    SecurityError,
)
from src.tools.base import RiskLevel


# ============================================================
# SecurityError 测试
# ============================================================


def test_security_error_basic() -> None:
    """SecurityError 应携带错误码与消息。"""
    error = SecurityError("risk_exceeded", "风险等级超限")
    assert error.code == "risk_exceeded"
    assert error.message == "风险等级超限"
    assert str(error) == "风险等级超限"


def test_security_error_is_exception() -> None:
    """SecurityError 应是 Exception 子类。"""
    error = SecurityError("test", "测试")
    assert isinstance(error, Exception)


def test_security_error_can_be_raised() -> None:
    """SecurityError 应可被 raise 与捕获。"""
    with pytest.raises(SecurityError) as exc_info:
        raise SecurityError("permission_denied", "权限不足")
    assert exc_info.value.code == "permission_denied"
    assert "权限不足" in str(exc_info.value)


# ============================================================
# ApprovalRequest 测试
# ============================================================


def test_approval_request_defaults() -> None:
    """ApprovalRequest 默认风险等级应为 IRREVERSIBLE。"""
    request = ApprovalRequest(tool_name="shell")
    assert request.tool_name == "shell"
    assert request.args == {}
    assert request.risk_level is RiskLevel.IRREVERSIBLE
    assert request.reason == ""
    assert request.context == {}


def test_approval_request_custom_values() -> None:
    """ApprovalRequest 应支持自定义所有字段。"""
    request = ApprovalRequest(
        tool_name="file_write",
        args={"path": "/tmp/test.txt", "content": "hello"},
        risk_level=RiskLevel.REVERSIBLE,
        reason="需要写入配置文件",
        context={"contract_id": "c-001", "step": 3},
    )
    assert request.tool_name == "file_write"
    assert request.args["path"] == "/tmp/test.txt"
    assert request.risk_level is RiskLevel.REVERSIBLE
    assert request.reason == "需要写入配置文件"
    assert request.context["contract_id"] == "c-001"


# ============================================================
# ApprovalDecision 测试
# ============================================================


def test_approval_decision_defaults() -> None:
    """ApprovalDecision 默认应未批准，approver 为 auto-policy。"""
    decision = ApprovalDecision(approved=False)
    assert decision.approved is False
    assert decision.reason == ""
    assert decision.approver == "auto-policy"


def test_approval_decision_approved() -> None:
    """ApprovalDecision 应支持批准状态与自定义审批方。"""
    decision = ApprovalDecision(
        approved=True,
        reason="受信任任务范围内自动批准",
        approver="auto-trust",
    )
    assert decision.approved is True
    assert decision.approver == "auto-trust"


# ============================================================
# PolicyRule 测试
# ============================================================


def test_policy_rule_defaults() -> None:
    """PolicyRule 默认应允许 IRREVERSIBLE、不强制审批、不禁止。"""
    rule = PolicyRule()
    assert rule.tool_name == ""
    assert rule.max_risk_level is RiskLevel.IRREVERSIBLE
    assert rule.require_approval is False
    assert rule.deny is False
    assert rule.description == ""


def test_policy_rule_deny_rule() -> None:
    """PolicyRule 应支持构造禁止规则。"""
    rule = PolicyRule(
        tool_name="shell",
        deny=True,
        description="禁止执行 shell 命令",
    )
    assert rule.tool_name == "shell"
    assert rule.deny is True
    assert rule.description == "禁止执行 shell 命令"


def test_policy_rule_require_approval() -> None:
    """PolicyRule 应支持构造强制审批规则。"""
    rule = PolicyRule(
        tool_name="file_write",
        require_approval=True,
        max_risk_level=RiskLevel.REVERSIBLE,
    )
    assert rule.require_approval is True
    assert rule.max_risk_level is RiskLevel.REVERSIBLE


def test_policy_rule_match_all_tools() -> None:
    """PolicyRule tool_name 为空时应表示匹配所有工具。"""
    rule = PolicyRule(tool_name="", require_approval=True)
    # tool_name 为空在 PolicyGate._match_rule 中表示通配
    assert rule.tool_name == ""
