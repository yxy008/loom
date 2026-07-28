"""主 Agent 调度器模块。

对应 spec Task 12：实现主 Agent 调度器。

模块结构：
- types: 调度器数据结构（FeatureItem / DecompositionResult / DispatchResult 等）
- decomposer: 目标分解器（高层目标 → 可验证功能清单）
- dispatcher: 子任务分发器（功能 → 子契约 → 子 Agent）
- aggregator: 结果汇聚器（子 Agent 结果 → Progress 更新）
- orchestrator: 主调度器总入口（串联四个阶段）

设计依据：
- 任务从契约开始：调度器入口接收父契约，子任务派生自父契约
- 完成由证据决定：调度器返回的 is_complete 由 AggregationResult 决定
- 错误不抛给上层：分解/分发/执行失败都转为结构化结果
- 资源可释放：调度结束释放所有子 Agent 资源
"""

from src.orchestrator.aggregator import ResultAggregator
from src.orchestrator.decomposer import (
    DecomposerModelClient,
    GoalDecomposer,
)
from src.orchestrator.dispatcher import (
    AgentLoopFactory,
    TaskDispatcher,
)
from src.orchestrator.orchestrator import Orchestrator
from src.orchestrator.types import (
    AggregationResult,
    DecompositionResult,
    DispatchResult,
    FeatureItem,
    OrchestrationResult,
)

__all__ = [
    "AgentLoopFactory",
    "AggregationResult",
    "DecomposerModelClient",
    "DecompositionResult",
    "DispatchResult",
    "FeatureItem",
    "GoalDecomposer",
    "OrchestrationResult",
    "Orchestrator",
    "ResultAggregator",
    "TaskDispatcher",
]
