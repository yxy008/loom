"""结果汇聚器：子 Agent 结果 → Progress 更新。

对应 spec SubTask 12.3：实现结果汇聚与进度更新。

ResultAggregator 把多个子 Agent 的执行结果汇聚为统一的进度状态：
- 按 SubAgentResult.status 更新对应的 ProgressItem
- COMPLETED → mark_completed（带证据）
- FAILED → mark_failed（带原因）
- TERMINATED → mark_failed（带原因）
- 统计成功/失败/终止数量
- 返回 AggregationResult

设计依据：
- 完成由证据决定：ProgressItem.evidence 来自 SubAgentResult.evidence
- 上下文窗口不等于任务状态：进度独立持久化到 Progress 工件
- 错误不抛给上层：所有结果都被汇聚，不抛异常
"""

from __future__ import annotations

from src.orchestrator.types import AggregationResult, DispatchResult
from src.session.progress import Progress
from src.subagent.types import SubAgentResult, SubAgentStatus


class ResultAggregator:
    """结果汇聚器。

    把子 Agent 执行结果汇聚到 Progress 工件。

    使用示例：
        aggregator = ResultAggregator()
        # 先在 Progress 中为每个 feature 创建 ProgressItem
        progress.add_item("feat-001", "实现 API")
        # 子 Agent 执行完后汇聚
        result = aggregator.aggregate(dispatch_results, sub_results, progress)
        print(result.succeeded, result.failed)
    """

    def aggregate(
        self,
        dispatch_results: list[DispatchResult],
        sub_results: list[SubAgentResult],
        progress: Progress,
    ) -> AggregationResult:
        """汇聚子 Agent 结果到 Progress。

        按 feature_id 匹配 ProgressItem 与 SubAgentResult：
        - 找到匹配：按 SubAgentResult.status 更新 ProgressItem
        - 未找到：跳过（不阻塞汇聚）

        Args:
            dispatch_results: 分发结果列表（含 feature_id 与 subagent）。
            sub_results: 子 Agent 执行结果列表。
            progress: 待更新的 Progress 工件。

        Returns:
            AggregationResult，含统计与更新后的 Progress。
        """
        # 建立 feature_id → subagent_id 映射
        feature_to_subagent: dict[str, str] = {}
        for dispatch in dispatch_results:
            if dispatch.subagent is not None:
                feature_to_subagent[dispatch.feature_id] = dispatch.subagent.subagent_id

        # 建立 subagent_id → SubAgentResult 映射
        result_by_subagent: dict[str, SubAgentResult] = {
            r.subagent_id: r for r in sub_results
        }

        # 按 dispatch_results 顺序更新 Progress
        succeeded = 0
        failed = 0
        terminated = 0

        for dispatch in dispatch_results:
            feature_id = dispatch.feature_id
            subagent_id = feature_to_subagent.get(feature_id)
            if subagent_id is None:
                # 分发失败的项：标记为 failed
                self._mark_failed_by_reason(
                    progress, feature_id, dispatch.reason or "分发失败"
                )
                failed += 1
                continue

            result = result_by_subagent.get(subagent_id)
            if result is None:
                # 无执行结果（不应发生）：标记为 failed
                self._mark_failed_by_reason(
                    progress, feature_id, "未找到执行结果"
                )
                failed += 1
                continue

            # 按状态更新 ProgressItem
            if result.status is SubAgentStatus.COMPLETED:
                self._mark_completed(progress, feature_id, result.evidence)
                succeeded += 1
            elif result.status is SubAgentStatus.FAILED:
                self._mark_failed_by_reason(
                    progress, feature_id, result.failure_reason or "执行失败"
                )
                failed += 1
            elif result.status is SubAgentStatus.TERMINATED:
                self._mark_failed_by_reason(
                    progress, feature_id, result.failure_reason or "被终止"
                )
                terminated += 1

        return AggregationResult(
            total=len(dispatch_results),
            succeeded=succeeded,
            failed=failed,
            terminated=terminated,
            results=list(sub_results),
            progress=progress,
        )

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    @staticmethod
    def _mark_completed(progress: Progress, feature_id: str, evidence: str) -> None:
        """标记功能项为已完成。

        若 ProgressItem 不存在则跳过（不抛异常）。

        Args:
            progress: Progress 工件。
            feature_id: 功能项 ID。
            evidence: 完成证据。
        """
        if progress.get_item(feature_id) is None:
            return
        try:
            progress.mark_completed(feature_id, evidence=evidence)
        except KeyError:
            # 不存在则跳过
            pass

    @staticmethod
    def _mark_failed_by_reason(
        progress: Progress, feature_id: str, reason: str
    ) -> None:
        """标记功能项为失败。

        若 ProgressItem 不存在则跳过（不抛异常）。

        Args:
            progress: Progress 工件。
            feature_id: 功能项 ID。
            reason: 失败原因。
        """
        if progress.get_item(feature_id) is None:
            return
        try:
            progress.mark_failed(feature_id, evidence=reason)
        except KeyError:
            # 不存在则跳过
            pass
