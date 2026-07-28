"""Agent 编排与行动 Loop 层。

对应 spec 的"主 Agent Loop 闭环" Requirement 与概念导论 T1（运行时闭环）：
- 实现"推理-决策-行动-观察"运行时闭环
- 上一步的环境观察能够改变下一步行动，而不是按固定清单执行
- 预算控制与无进展检测由代码强制执行（T4 独立控制）
- 完成由独立验收决定，不由模型自述

设计依据：
- 上下文窗口不等于任务状态：Loop 从 TaskContract 读取任务目标，
  观察历史独立于模型窗口维护
- 抽取靠模型，治理靠代码：行动决策由模型（Decider）产出，
  预算检查、无进展检测、完成判定由代码执行
- 能用确定性机制表达的约束不写成自然语言：状态转移规则、
  重试上限、升级策略均为代码约束
"""

from src.agent.decider import ModelDecider
from src.agent.loop import AgentLoop
from src.agent.state import AgentState, can_transition, validate_transition
from src.agent.types import (
    Action,
    AgentResult,
    Decider,
    Observation,
    ToolExecutor,
)

__all__ = [
    "Action",
    "AgentLoop",
    "AgentResult",
    "AgentState",
    "Decider",
    "ModelDecider",
    "Observation",
    "ToolExecutor",
    "can_transition",
    "validate_transition",
]
