"""主 Agent 调度器：高层目标 → 功能分解 → 子任务分发 → 结果汇聚。

对应 spec Task 12：实现主 Agent 调度器。

Orchestrator 是主调度器的总入口，串联四个阶段：
1. 目标分解（GoalDecomposer）：高层目标 → 可验证功能清单
2. 进度初始化：每个功能项对应一个 ProgressItem
3. 子任务分发（TaskDispatcher）：功能 → 子契约 → 子 Agent
4. 并发执行（ConcurrencyController）：所有子 Agent 并发跑
5. 结果汇聚（ResultAggregator）：子结果 → Progress 更新

设计依据：
- 任务从契约开始：调度器入口接收父契约，子任务派生自父契约
- 完成由证据决定：调度器返回的 is_complete 由 AggregationResult 决定
- 错误不抛给上层：分解/分发/执行失败都转为结构化结果
- 资源可释放：调度结束释放所有子 Agent 资源
"""

from __future__ import annotations

from src.contract.types import TaskContract
from src.orchestrator.aggregator import ResultAggregator
from src.orchestrator.decomposer import GoalDecomposer
from src.orchestrator.dispatcher import TaskDispatcher
from src.orchestrator.types import (
    DecompositionResult,
    DispatchResult,
    OrchestrationResult,
)
from src.session.progress import Progress
from src.session.types import Session
from src.subagent.concurrency import ConcurrencyController
from src.subagent.subagent import SubAgent
from src.subagent.types import SubAgentResult


class Orchestrator:
    """主 Agent 调度器。

    串联目标分解、子任务分发、并发执行、结果汇聚四个阶段。

    使用示例：
        orchestrator = Orchestrator(
            decomposer=GoalDecomposer(),
            dispatcher=TaskDispatcher(builder, factory),
            aggregator=ResultAggregator(),
            max_concurrent=4,
        )
        result = await orchestrator.run(
            goal="实现用户登录功能",
            parent_contract=contract,
            parent_session=session,
        )
        print(result.is_complete, result.aggregation.succeeded)
    """

    def __init__(
        self,
        decomposer: GoalDecomposer,
        dispatcher: TaskDispatcher,
        aggregator: ResultAggregator,
        *,
        max_concurrent: int = 4,
    ) -> None:
        """初始化主调度器。

        Args:
            decomposer: 目标分解器。
            dispatcher: 子任务分发器。
            aggregator: 结果汇聚器。
            max_concurrent: 子 Agent 最大并发数。
        """
        self._decomposer = decomposer
        self._dispatcher = dispatcher
        self._aggregator = aggregator
        self._max_concurrent = max_concurrent

    async def run(
        self,
        goal: str,
        parent_contract: TaskContract,
        parent_session: Session,
        *,
        max_features: int = 5,
    ) -> OrchestrationResult:
        """运行主调度器。

        Args:
            goal: 高层目标。
            parent_contract: 父契约。
            parent_session: 父会话。
            max_features: 最大功能项数量。

        Returns:
            OrchestrationResult，含分解、汇聚结果与完成标志。
        """
        parent_session.record_event(
            "orchestration_started",
            f"主调度器启动，目标：{goal}",
            metadata={"max_features": max_features, "max_concurrent": self._max_concurrent},
        )

        # 阶段 1：目标分解
        decomposition = await self._decompose(goal, max_features)
        if decomposition.is_empty:
            parent_session.record_event(
                "orchestration_failed",
                f"目标分解失败：{decomposition.reason}",
                metadata={"reason": decomposition.reason},
            )
            return OrchestrationResult(
                goal=goal,
                decomposition=decomposition,
                session_id=parent_session.session_id,
                is_complete=False,
                failure_reason=f"目标分解失败：{decomposition.reason}",
            )

        parent_session.record_event(
            "decomposition_completed",
            f"目标分解完成，生成 {len(decomposition.features)} 个功能项",
            metadata={"feature_count": len(decomposition.features)},
        )

        # 阶段 2：初始化 Progress（每个功能项对应一个 ProgressItem）
        progress = self._init_progress(parent_session.session_id, decomposition)

        # 阶段 3：子任务分发
        dispatch_results = self._dispatcher.dispatch_all(
            decomposition.features, parent_contract, parent_session
        )
        dispatched_count = sum(1 for d in dispatch_results if d.is_dispatched)
        parent_session.record_event(
            "dispatch_completed",
            f"子任务分发完成，{dispatched_count}/{len(dispatch_results)} 成功",
            metadata={"dispatched": dispatched_count, "total": len(dispatch_results)},
        )

        # 阶段 4：并发执行子 Agent
        sub_results = await self._execute_subagents(dispatch_results)

        # 阶段 5：结果汇聚
        aggregation = self._aggregator.aggregate(
            dispatch_results, sub_results, progress
        )
        parent_session.record_event(
            "aggregation_completed",
            f"结果汇聚完成，成功 {aggregation.succeeded}/{aggregation.total}",
            metadata={
                "succeeded": aggregation.succeeded,
                "failed": aggregation.failed,
                "terminated": aggregation.terminated,
            },
        )

        is_complete = aggregation.is_all_succeeded
        failure_reason: str | None = None
        if not is_complete:
            failure_reason = (
                f"调度未全部完成：成功 {aggregation.succeeded}/"
                f"{aggregation.total}，失败 {aggregation.failed}，"
                f"终止 {aggregation.terminated}"
            )

        return OrchestrationResult(
            goal=goal,
            decomposition=decomposition,
            aggregation=aggregation,
            session_id=parent_session.session_id,
            is_complete=is_complete,
            failure_reason=failure_reason,
        )

    # ------------------------------------------------------------
    # 阶段实现
    # ------------------------------------------------------------

    async def _decompose(
        self, goal: str, max_features: int
    ) -> DecompositionResult:
        """阶段 1：目标分解。

        Args:
            goal: 高层目标。
            max_features: 最大功能项数量。

        Returns:
            DecompositionResult。
        """
        return await self._decomposer.decompose(goal, max_features=max_features)

    def _init_progress(
        self,
        session_id: str,
        decomposition: DecompositionResult,
    ) -> Progress:
        """阶段 2：初始化 Progress 工件。

        为每个功能项创建对应的 ProgressItem。

        Args:
            session_id: 会话 ID。
            decomposition: 目标分解结果。

        Returns:
            初始化后的 Progress 工件。
        """
        progress = Progress(session_id=session_id)
        for feature in decomposition.features:
            description = (
                f"{feature.description}（验收：{feature.acceptance}）"
                if feature.acceptance
                else feature.description
            )
            progress.add_item(
                feature.feature_id,
                description,
                metadata={"acceptance": feature.acceptance},
            )
        return progress

    async def _execute_subagents(
        self,
        dispatch_results: list[DispatchResult],
    ) -> list[SubAgentResult]:
        """阶段 4：并发执行所有子 Agent。

        分发失败的项不参与执行，但汇聚时会被标记为 failed。

        Args:
            dispatch_results: 分发结果列表。

        Returns:
            SubAgentResult 列表（仅含已分发的子 Agent 结果）。
        """
        # 收集分发成功的子 Agent
        subagents: list[SubAgent] = [
            d.subagent for d in dispatch_results if d.subagent is not None
        ]

        if not subagents:
            return []

        # 用并发控制器执行
        controller = ConcurrencyController(max_concurrent=self._max_concurrent)
        try:
            for subagent in subagents:
                controller.submit(subagent)
            results = await controller.run_all()
        finally:
            # 释放所有子 Agent 资源
            controller.release_all()

        return list(results)
