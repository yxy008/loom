"""安全层数据结构。

对应 spec SubTask 8.1 / 8.2：风险等级引用、审批请求与决策、策略规则。

设计依据：
- RiskLevel 枚举复用 src.tools.base.RiskLevel，避免重复定义
- ApprovalRequest 携带足够上下文供审批决策器判断
- PolicyRule 描述工具级策略（最大风险等级、是否需审批、是否禁用）
- SecurityError 为安全层统一错误，携带错误码便于归因
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.tools.base import RiskLevel


# ============================================================
# 安全层错误
# ============================================================


class SecurityError(Exception):
    """安全层错误基类。

    携带错误码便于归因。PolicyGate 捕获后转为失败的 Observation。
    """

    def __init__(self, code: str, message: str) -> None:
        """初始化安全错误。

        Args:
            code: 错误码（如 risk_exceeded、permission_denied、approval_rejected）。
            message: 错误描述。
        """
        self.code = code
        self.message = message
        super().__init__(message)


# ============================================================
# 审批请求与决策
# ============================================================


@dataclass
class ApprovalRequest:
    """审批请求。

    当 PolicyGate 拦截到需要审批的动作（IRREVERSIBLE 或规则要求）时，
    构造此对象交给 ApprovalDecider 决策。

    属性说明：
    - tool_name: 待执行的工具名
    - args: 工具参数（供审批方判断具体影响）
    - risk_level: 动作风险等级
    - reason: 工具调用的理由（来自 Action.reason）
    - context: 附加上下文（如任务契约 ID、调用位置）
    """

    tool_name: str
    args: dict[str, Any] = field(default_factory=dict)
    risk_level: RiskLevel = RiskLevel.IRREVERSIBLE
    reason: str = ""
    context: dict[str, Any] = field(default_factory=dict)


@dataclass
class ApprovalDecision:
    """审批决策。

    ApprovalDecider 根据 ApprovalRequest 返回此对象。

    属性说明：
    - approved: 是否批准
    - reason: 决策理由（用于 trace 与归因）
    - approver: 审批方标识（如 human、auto-policy、user-session）
    """

    approved: bool
    reason: str = ""
    approver: str = "auto-policy"


# ============================================================
# 策略规则
# ============================================================


@dataclass
class PolicyRule:
    """策略规则。

    描述单个工具或工具模式的策略约束。
    PolicyGate 在执行前按规则列表逐条匹配。

    属性说明：
    - tool_name: 工具名（精确匹配，空字符串表示匹配所有工具）
    - max_risk_level: 该工具允许的最大风险等级
    - require_approval: 是否强制需要审批（True 时即使 READONLY 也要审批）
    - deny: 是否完全禁止（True 时直接拒绝，不进入审批）
    - description: 规则描述（用于 trace 与可读性）
    """

    tool_name: str = ""
    max_risk_level: RiskLevel = RiskLevel.IRREVERSIBLE
    require_approval: bool = False
    deny: bool = False
    description: str = ""
