"""结果汇聚器测试用例。

覆盖 src/orchestrator/aggregator.py 的主要功能：
- aggregate 全部成功
- aggregate 部分成功部分失败
- aggregate 终止的子 Agent
- aggregate 分发失败的项
- aggregate 缺失 ProgressItem 时跳过
- aggregate 空列表
- 统计 succeeded / failed / terminated
- evidence 与 failure_reason 写入 Progress
"""

from __future__ import annotations

from src.contract.types import TaskContract
from src.orchestrator.aggregator import ResultAggregator
from src.orchestrator.types import DispatchResult, FeatureItem
from src.session.progress import Progress, ProgressStatus
from src.session.types import Session
from src.subagent.subagent import SubAgent
from src.subagent.types import SubAgentResult, SubAgentStatus


# ============================================================
# 测试辅助
# ============================================================


def _make_progress(features: list[FeatureItem]) -> Progress:
    """构造包含 features 的 Progress。"""
    progress = Progress(session_id="s-001")
    for f in features:
        progress.add_item(f.feature_id, f.description)
    return progress


def _make_dispatch_result(
    feature_id: str,
    subagent: SubAgent | None = None,
    reason: str = "",
) -> DispatchResult:
    """构造 DispatchResult。"""
    return DispatchResult(
        feature_id=feature_id,
        subagent=subagent,
        reason=reason,
    )


def _make_subagent(subagent_id: str) -> SubAgent:
    """构造一个 CREATED 状态的 SubAgent（仅用于访问 subagent_id）。"""
    contract = TaskContract(contract_id=f"c-{subagent_id}", intent="测试")
    session = Session.create(session_id=f"s-{subagent_id}")
    # 用一个最小 mock loop，aggregator 不会真正执行它
    return SubAgent(
        contract=contract,
        session=session,
        agent_loop=_StubLoop(),
        feature_id="feat-x",
        subagent_id=subagent_id,
    )


class _StubLoop:
    """最小 AgentLoop 桩，仅供 SubAgent 构造使用。"""

    async def run(self):  # type: ignore[no-untyped-def]
        raise RuntimeError("不应被调用")


def _make_sub_result(
    subagent_id: str,
    feature_id: str,
    status: SubAgentStatus,
    *,
    is_complete: bool = False,
    evidence: str = "",
    failure_reason: str | None = None,
) -> SubAgentResult:
    return SubAgentResult(
        subagent_id=subagent_id,
        session_id=f"s-{subagent_id}",
        contract_id=f"c-{subagent_id}",
        feature_id=feature_id,
        status=status,
        is_complete=is_complete,
        evidence=evidence,
        failure_reason=failure_reason,
    )


# ============================================================
# 全部成功测试
# ============================================================


def test_aggregate_all_succeeded() -> None:
    """所有子 Agent COMPLETED 时 aggregation 应全部成功。"""
    features = [
        FeatureItem(feature_id="feat-001", description="功能 1"),
        FeatureItem(feature_id="feat-002", description="功能 2"),
    ]
    progress = _make_progress(features)
    sub1 = _make_subagent("sub-001")
    sub2 = _make_subagent("sub-002")
    dispatches = [
        _make_dispatch_result("feat-001", sub1),
        _make_dispatch_result("feat-002", sub2),
    ]
    sub_results = [
        _make_sub_result(
            "sub-001", "feat-001",
            SubAgentStatus.COMPLETED,
            is_complete=True,
            evidence="测试通过",
        ),
        _make_sub_result(
            "sub-002", "feat-002",
            SubAgentStatus.COMPLETED,
            is_complete=True,
            evidence="lint 通过",
        ),
    ]

    aggregator = ResultAggregator()
    result = aggregator.aggregate(dispatches, sub_results, progress)

    assert result.total == 2
    assert result.succeeded == 2
    assert result.failed == 0
    assert result.terminated == 0
    assert result.is_all_succeeded is True
    assert result.completion_ratio == 1.0


def test_aggregate_marks_progress_completed_with_evidence() -> None:
    """COMPLETED 时应把 evidence 写入 ProgressItem。"""
    feature = FeatureItem(feature_id="feat-001", description="功能 1")
    progress = _make_progress([feature])
    sub = _make_subagent("sub-001")
    dispatches = [_make_dispatch_result("feat-001", sub)]
    sub_results = [
        _make_sub_result(
            "sub-001", "feat-001",
            SubAgentStatus.COMPLETED,
            is_complete=True,
            evidence="测试通过",
        )
    ]

    aggregator = ResultAggregator()
    aggregator.aggregate(dispatches, sub_results, progress)

    item = progress.get_item("feat-001")
    assert item is not None
    assert item.status is ProgressStatus.COMPLETED
    assert item.evidence == "测试通过"


# ============================================================
# 部分失败测试
# ============================================================


def test_aggregate_mixed_results() -> None:
    """一个成功一个失败时 succeeded=1, failed=1。"""
    features = [
        FeatureItem(feature_id="feat-001", description="功能 1"),
        FeatureItem(feature_id="feat-002", description="功能 2"),
    ]
    progress = _make_progress(features)
    sub1 = _make_subagent("sub-001")
    sub2 = _make_subagent("sub-002")
    dispatches = [
        _make_dispatch_result("feat-001", sub1),
        _make_dispatch_result("feat-002", sub2),
    ]
    sub_results = [
        _make_sub_result(
            "sub-001", "feat-001",
            SubAgentStatus.COMPLETED,
            is_complete=True,
            evidence="ok",
        ),
        _make_sub_result(
            "sub-002", "feat-002",
            SubAgentStatus.FAILED,
            failure_reason="预算耗尽",
        ),
    ]

    aggregator = ResultAggregator()
    result = aggregator.aggregate(dispatches, sub_results, progress)

    assert result.succeeded == 1
    assert result.failed == 1
    assert result.is_all_succeeded is False


def test_aggregate_marks_progress_failed_with_reason() -> None:
    """FAILED 时应把 failure_reason 写入 ProgressItem。"""
    feature = FeatureItem(feature_id="feat-001", description="功能 1")
    progress = _make_progress([feature])
    sub = _make_subagent("sub-001")
    dispatches = [_make_dispatch_result("feat-001", sub)]
    sub_results = [
        _make_sub_result(
            "sub-001", "feat-001",
            SubAgentStatus.FAILED,
            failure_reason="预算耗尽",
        )
    ]

    aggregator = ResultAggregator()
    aggregator.aggregate(dispatches, sub_results, progress)

    item = progress.get_item("feat-001")
    assert item is not None
    assert item.status is ProgressStatus.FAILED
    assert item.evidence == "预算耗尽"


# ============================================================
# 终止测试
# ============================================================


def test_aggregate_terminated() -> None:
    """TERMINATED 状态应计入 terminated 统计。"""
    feature = FeatureItem(feature_id="feat-001", description="功能 1")
    progress = _make_progress([feature])
    sub = _make_subagent("sub-001")
    dispatches = [_make_dispatch_result("feat-001", sub)]
    sub_results = [
        _make_sub_result(
            "sub-001", "feat-001",
            SubAgentStatus.TERMINATED,
            failure_reason="用户取消",
        )
    ]

    aggregator = ResultAggregator()
    result = aggregator.aggregate(dispatches, sub_results, progress)

    assert result.terminated == 1
    assert result.succeeded == 0
    assert result.failed == 0
    item = progress.get_item("feat-001")
    assert item is not None
    assert item.status is ProgressStatus.FAILED  # TERMINATED 也标记为 FAILED
    assert item.evidence == "用户取消"


def test_aggregate_terminated_default_reason() -> None:
    """TERMINATED 无 failure_reason 时使用默认原因。"""
    feature = FeatureItem(feature_id="feat-001", description="功能 1")
    progress = _make_progress([feature])
    sub = _make_subagent("sub-001")
    dispatches = [_make_dispatch_result("feat-001", sub)]
    sub_results = [
        _make_sub_result("sub-001", "feat-001", SubAgentStatus.TERMINATED)
    ]

    aggregator = ResultAggregator()
    aggregator.aggregate(dispatches, sub_results, progress)

    item = progress.get_item("feat-001")
    assert item is not None
    assert item.evidence == "被终止"


# ============================================================
# 分发失败测试
# ============================================================


def test_aggregate_dispatch_failure_counts_as_failed() -> None:
    """分发失败的项（subagent=None）应计入 failed。"""
    feature = FeatureItem(feature_id="feat-001", description="功能 1")
    progress = _make_progress([feature])
    dispatches = [
        _make_dispatch_result("feat-001", subagent=None, reason="契约生成失败"),
    ]
    sub_results: list[SubAgentResult] = []

    aggregator = ResultAggregator()
    result = aggregator.aggregate(dispatches, sub_results, progress)

    assert result.failed == 1
    assert result.succeeded == 0
    item = progress.get_item("feat-001")
    assert item is not None
    assert item.status is ProgressStatus.FAILED
    assert item.evidence == "契约生成失败"


# ============================================================
# ProgressItem 缺失测试
# ============================================================


def test_aggregate_skips_missing_progress_item() -> None:
    """Progress 中不存在对应 feature_id 时应跳过，不抛异常。"""
    progress = Progress(session_id="s-001")  # 空 Progress
    sub = _make_subagent("sub-001")
    dispatches = [_make_dispatch_result("feat-001", sub)]
    sub_results = [
        _make_sub_result(
            "sub-001", "feat-001",
            SubAgentStatus.COMPLETED,
            is_complete=True,
            evidence="ok",
        )
    ]

    aggregator = ResultAggregator()
    # 不应抛异常
    result = aggregator.aggregate(dispatches, sub_results, progress)

    assert result.succeeded == 1  # 仍统计为成功
    assert progress.get_item("feat-001") is None  # 但 Progress 未更新


# ============================================================
# 空列表测试
# ============================================================


def test_aggregate_empty_lists() -> None:
    """空输入应返回空聚合结果。"""
    progress = Progress(session_id="s-001")

    aggregator = ResultAggregator()
    result = aggregator.aggregate([], [], progress)

    assert result.total == 0
    assert result.succeeded == 0
    assert result.failed == 0
    assert result.terminated == 0
    assert result.is_all_succeeded is False  # total=0 时为 False


# ============================================================
# 结果列表保留测试
# ============================================================


def test_aggregate_preserves_sub_results() -> None:
    """聚合结果应保留所有 SubAgentResult。"""
    feature = FeatureItem(feature_id="feat-001", description="功能 1")
    progress = _make_progress([feature])
    sub = _make_subagent("sub-001")
    dispatches = [_make_dispatch_result("feat-001", sub)]
    sub_results = [
        _make_sub_result(
            "sub-001", "feat-001",
            SubAgentStatus.COMPLETED,
            is_complete=True,
        )
    ]

    aggregator = ResultAggregator()
    result = aggregator.aggregate(dispatches, sub_results, progress)

    assert result.results == sub_results


# ============================================================
# 多项混合测试
# ============================================================


def test_aggregate_complex_mix() -> None:
    """多项混合（成功+失败+终止+分发失败）应正确统计。"""
    features = [
        FeatureItem(feature_id="feat-001", description="功能 1"),
        FeatureItem(feature_id="feat-002", description="功能 2"),
        FeatureItem(feature_id="feat-003", description="功能 3"),
        FeatureItem(feature_id="feat-004", description="功能 4"),
    ]
    progress = _make_progress(features)
    sub1 = _make_subagent("sub-001")
    sub2 = _make_subagent("sub-002")
    sub3 = _make_subagent("sub-003")
    dispatches = [
        _make_dispatch_result("feat-001", sub1),
        _make_dispatch_result("feat-002", sub2),
        _make_dispatch_result("feat-003", sub3),
        _make_dispatch_result("feat-004", subagent=None, reason="分发失败"),
    ]
    sub_results = [
        _make_sub_result(
            "sub-001", "feat-001",
            SubAgentStatus.COMPLETED,
            is_complete=True,
            evidence="ok",
        ),
        _make_sub_result(
            "sub-002", "feat-002",
            SubAgentStatus.FAILED,
            failure_reason="执行失败",
        ),
        _make_sub_result(
            "sub-003", "feat-003",
            SubAgentStatus.TERMINATED,
            failure_reason="超时",
        ),
    ]

    aggregator = ResultAggregator()
    result = aggregator.aggregate(dispatches, sub_results, progress)

    assert result.total == 4
    assert result.succeeded == 1
    assert result.failed == 2  # FAILED + 分发失败
    assert result.terminated == 1
    assert result.is_all_succeeded is False
    assert result.completion_ratio == 0.25
