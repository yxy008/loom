"""任务契约层。

对应 spec 的"任务契约对象" Requirement：
把任务目标外部化为可验证的契约对象，包含意图、范围、验收证据、预算和升级条件，
而不是只依赖一段 Prompt。

设计依据：
- 任务从契约开始：用户提交任务后，系统先生成契约，再启动 Agent Loop
- 完成由证据决定：验收标准由独立验收机制判定，不由模型自述
- 上下文窗口不等于任务状态：契约是任务状态的权威来源之一
"""

from src.contract.builder import ContractBuilder
from src.contract.types import (
    AcceptanceCriteria,
    Budget,
    EscalationPolicy,
    TaskContract,
)

__all__ = [
    "AcceptanceCriteria",
    "Budget",
    "ContractBuilder",
    "EscalationPolicy",
    "TaskContract",
]
