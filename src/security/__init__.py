"""安全与权限模块。

对应 spec Task 8：权限与风险分级。

包含三个核心组件：
- permissions: 最小权限绑定（按任务范围绑定身份、数据范围、网络权限）
- policy: 策略门（高风险动作阻断与审批，T4 独立控制）
- types: 审批请求、审批决策、策略规则等数据结构

设计依据：
- T4 独立控制：策略门在工具执行前由代码拦截，不依赖模型自觉
- 风险分级：readonly / reversible / irreversible，IRREVERSIBLE 必须审批
- 最小权限：每个任务绑定独立权限，任务结束权限释放
"""

from src.security.permissions import Permission, PermissionChecker
from src.security.policy import ApprovalDecider, PolicyGate
from src.security.types import (
    ApprovalDecision,
    ApprovalRequest,
    PolicyRule,
    SecurityError,
)

__all__ = [
    "ApprovalDecider",
    "ApprovalDecision",
    "ApprovalRequest",
    "Permission",
    "PermissionChecker",
    "PolicyGate",
    "PolicyRule",
    "SecurityError",
]
