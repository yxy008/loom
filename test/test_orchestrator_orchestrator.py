"""主调度器端到端测试用例。

覆盖 src/orchestrator/orchestrator.py 的主要功能：
- 完整四阶段流程（分解 → 分发 → 执行 → 汇聚）
- 全部成功场景
- 部分失败场景
- 分解失败场景（空目标）
- 模型不可用回退到启发式
- session 事件记录
- max_concurrent 限制
- is_complete 与 is_all_succeeded 一致性
"""

from __future__ import annotations

from typing import Any

import pytest

from src.agent.loop import AgentLoop
from src.agent.state import AgentState
from src.agent.types import AgentResult
from src.contract.builder import ContractBuilder
from src.contract.types import (
    AcceptanceCriteria,
    Budget,
    EscalationPolicy,
    TaskContract,
)
from src.orchestrator.aggregator import ResultAggregator
from src.orchestrator.decomposer import GoalDecomposer
from src.orchestrator.dispatcher import TaskDispatcher
from src.orchestrator.orchestrator import Orchestrator
from src.session.types import Session


# ============================================================
# 测试辅助
# ============================================================


class MockDecomposerModelClient:
    """可编程的 mock 分解器模型客户端。"""

    def __init__(self, features: list[dict[str, Any]] | None = None) -> None:
        self._features = features or []

    async def decompose(self, goal: str) -> list[dict[str, Any]]:
        return list(self._features)


class MockAgentLoopFactory:
    """可编程的 mock AgentLoopFactory，按 contract_id 决定结果。"""

    def __init__(
        self,
        results: dict[str, AgentResult] | None = None,
        error_on_intent: str | None = None,
    ) -> None:
        self._results = results or {}
        self._error_on_intent = error_on_intent
        self.created_contracts: list[TaskContract] = []

    def create(self, contract: TaskContract, session: Session) -> AgentLoop:
        self.created_contracts.append(contract)
        if self._error_on_intent is not None:
            if self._error_on_intent in contract.intent:
                raise RuntimeError(f"工厂拒绝创建：{contract.intent}")
        return _MockAgentLoop(contract=contract, results=self._results)


class _MockAgentLoop(AgentLoop):
    """根据 contract_id 返回预设 AgentResult 的 mock loop。"""

    def __init__(
        self,
        contract: TaskContract,
        results: dict[str, AgentResult],
    ) -> None:
        self._contract = contract
        self._results = results

    async def run(self) -> AgentResult:
        # 按 contract_id 查找预设结果，未找到时默认成功
        return self._results.get(
            self._contract.contract_id,
            AgentResult(
                contract_id=self._contract.contract_id,
                final_state=AgentState.DONE,
                is_complete=True,
                steps_taken=1,
                time_used=0.5,
                tokens_used=100,
            ),
        )


def _make_parent_contract() -> TaskContract:
    return TaskContract(
        contract_id="parent-c-001",
        intent="父任务",
        acceptance_criteria=[
            AcceptanceCriteria(description="父验收", verifier="test")
        ],
        budget=Budget(max_steps=20, max_time_seconds=600.0),
        escalation=EscalationPolicy(),
    )


def _make_parent_session() -> Session:
    return Session.create(
        session_id="parent-s-001",
        project_id="proj-001",
        task_intent="父任务",
    )


def _make_orchestrator(
    *,
    model_features: list[dict[str, Any]] | None = None,
    agent_results: dict[str, AgentResult] | None = None,
    factory_error_on_intent: str | None = None,
    max_concurrent: int = 4,
) -> Orchestrator:
    """构造配置好的 Orchestrator。"""
    decomposer = GoalDecomposer(
        model_client=MockDecomposerModelClient(features=model_features)
    )
    factory = MockAgentLoopFactory(
        results=agent_results,
        error_on_intent=factory_error_on_intent,
    )
    dispatcher = TaskDispatcher(ContractBuilder(), factory)
    aggregator = ResultAggregator()
    return Orchestrator(
        decomposer=decomposer,
        dispatcher=dispatcher,
        aggregator=aggregator,
        max_concurrent=max_concurrent,
    )


# ============================================================
# 完整流程成功测试
# ============================================================


@pytest.mark.asyncio
async def test_orchestrator_full_success() -> None:
    """完整流程：分解 → 分发 → 执行 → 汇聚，全部成功。"""
    orchestrator = _make_orchestrator(
        model_features=[
            {"description": "实现 API", "acceptance": "API 可调用"},
            {"description": "实现测试", "acceptance": "测试通过"},
        ],
        max_concurrent=2,
    )

    result = await orchestrator.run(
        goal="实现用户登录",
        parent_contract=_make_parent_contract(),
        parent_session=_make_parent_session(),
    )

    assert result.is_complete is True
    assert result.failure_reason is None
    assert result.aggregation is not None
    assert result.aggregation.total == 2
    assert result.aggregation.succeeded == 2
    assert result.aggregation.is_all_succeeded is True
    assert result.decomposition.is_empty is False
    assert len(result.decomposition.features) == 2


@pytest.mark.asyncio
async def test_orchestrator_records_session_events() -> None:
    """完整流程应在父会话记录关键事件。"""
    orchestrator = _make_orchestrator(
        model_features=[
            {"description": "实现 API", "acceptance": "API 可调用"},
        ],
    )
    parent_session = _make_parent_session()

    await orchestrator.run(
        goal="实现登录",
        parent_contract=_make_parent_contract(),
        parent_session=parent_session,
    )

    event_types = [e.event_type for e in parent_session.history.entries]
    assert "orchestration_started" in event_types
    assert "decomposition_completed" in event_types
    assert "dispatch_completed" in event_types
    assert "aggregation_completed" in event_types


# ============================================================
# 部分失败测试
# ============================================================


@pytest.mark.asyncio
async def test_orchestrator_partial_failure() -> None:
    """部分子 Agent 失败时 is_complete 应为 False。"""
    # 第一个功能项让 AgentLoop 返回失败
    # 由于 contract_id 是动态生成的，我们用 error_on_intent 让第一个失败
    orchestrator = _make_orchestrator(
        model_features=[
            {"description": "fail-功能", "acceptance": "失败验收"},
            {"description": "正常功能", "acceptance": "成功验收"},
        ],
        factory_error_on_intent="fail-功能",
    )

    result = await orchestrator.run(
        goal="目标",
        parent_contract=_make_parent_contract(),
        parent_session=_make_parent_session(),
    )

    # 第一个分发失败，第二个成功 → is_complete=False
    assert result.is_complete is False
    assert result.aggregation is not None
    assert result.aggregation.total == 2
    assert result.aggregation.succeeded == 1
    assert result.aggregation.failed == 1
    assert result.failure_reason is not None


# ============================================================
# 分解失败测试
# ============================================================


@pytest.mark.asyncio
async def test_orchestrator_empty_goal_returns_incomplete() -> None:
    """空目标应在分解阶段返回未完成结果。"""
    orchestrator = _make_orchestrator()

    result = await orchestrator.run(
        goal="",
        parent_contract=_make_parent_contract(),
        parent_session=_make_parent_session(),
    )

    assert result.is_complete is False
    assert result.aggregation is None
    assert result.decomposition.is_empty is True
    assert "目标分解失败" in (result.failure_reason or "")


@pytest.mark.asyncio
async def test_orchestrator_empty_goal_records_failure_event() -> None:
    """分解失败应在父会话记录 orchestration_failed 事件。"""
    orchestrator = _make_orchestrator()
    parent_session = _make_parent_session()

    await orchestrator.run(
        goal="   ",
        parent_contract=_make_parent_contract(),
        parent_session=parent_session,
    )

    event_types = [e.event_type for e in parent_session.history.entries]
    assert "orchestration_failed" in event_types


# ============================================================
# 模型不可用回退测试
# ============================================================


@pytest.mark.asyncio
async def test_orchestrator_falls_back_to_heuristic() -> None:
    """无 ModelClient 时应使用启发式分解，仍能完成全流程。"""
    decomposer = GoalDecomposer()  # 无 ModelClient
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(ContractBuilder(), factory)
    aggregator = ResultAggregator()
    orchestrator = Orchestrator(
        decomposer=decomposer,
        dispatcher=dispatcher,
        aggregator=aggregator,
        max_concurrent=4,
    )

    result = await orchestrator.run(
        goal="实现功能",
        parent_contract=_make_parent_contract(),
        parent_session=_make_parent_session(),
    )

    # 启发式生成 3 个功能项
    assert len(result.decomposition.features) == 3
    assert result.aggregation is not None
    assert result.aggregation.total == 3
    assert result.aggregation.succeeded == 3
    assert result.is_complete is True


# ============================================================
# max_features 限制测试
# ============================================================


@pytest.mark.asyncio
async def test_orchestrator_max_features_limits_decomposition() -> None:
    """max_features 应限制分解的功能项数量。"""
    orchestrator = _make_orchestrator(
        model_features=[
            {"description": f"功能 {i}", "acceptance": f"验收 {i}"}
            for i in range(5)
        ],
    )

    result = await orchestrator.run(
        goal="目标",
        parent_contract=_make_parent_contract(),
        parent_session=_make_parent_session(),
        max_features=2,
    )

    assert len(result.decomposition.features) == 2
    assert result.aggregation is not None
    assert result.aggregation.total == 2


# ============================================================
# 进度初始化测试
# ============================================================


@pytest.mark.asyncio
async def test_orchestrator_initializes_progress_with_features() -> None:
    """应初始化 Progress，每个功能项对应一个 ProgressItem。"""
    orchestrator = _make_orchestrator(
        model_features=[
            {"description": "功能 1", "acceptance": "验收 1"},
            {"description": "功能 2", "acceptance": "验收 2"},
        ],
    )

    result = await orchestrator.run(
        goal="目标",
        parent_contract=_make_parent_contract(),
        parent_session=_make_parent_session(),
    )

    # 汇聚后 Progress 应包含已更新的项
    assert result.aggregation is not None
    assert result.aggregation.progress is not None
    progress = result.aggregation.progress
    assert len(progress.all_items()) == 2
    # 全部成功 → 全部 COMPLETED
    assert all(item.is_done() for item in progress.all_items())


@pytest.mark.asyncio
async def test_orchestrator_progress_contains_acceptance_metadata() -> None:
    """ProgressItem 的 description 应包含 acceptance 信息。"""
    orchestrator = _make_orchestrator(
        model_features=[
            {"description": "功能 1", "acceptance": "可测试验收"},
        ],
    )

    result = await orchestrator.run(
        goal="目标",
        parent_contract=_make_parent_contract(),
        parent_session=_make_parent_session(),
    )

    progress = result.aggregation.progress
    item = progress.get_item(result.decomposition.features[0].feature_id)
    assert item is not None
    assert "可测试验收" in item.description
    assert item.metadata.get("acceptance") == "可测试验收"


# ============================================================
# session_id 一致性测试
# ============================================================


@pytest.mark.asyncio
async def test_orchestrator_result_session_id_matches_parent() -> None:
    """OrchestrationResult.session_id 应等于父会话 ID。"""
    orchestrator = _make_orchestrator(
        model_features=[
            {"description": "功能 1", "acceptance": "验收 1"},
        ],
    )
    parent_session = _make_parent_session()

    result = await orchestrator.run(
        goal="目标",
        parent_contract=_make_parent_contract(),
        parent_session=parent_session,
    )

    assert result.session_id == parent_session.session_id


# ============================================================
# 并发执行测试
# ============================================================


@pytest.mark.asyncio
async def test_orchestrator_max_concurrent_limits_execution() -> None:
    """max_concurrent 应限制并发数（不抛异常即可）。"""
    # 用启发式分解得到 3 个功能项
    decomposer = GoalDecomposer()
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(ContractBuilder(), factory)
    aggregator = ResultAggregator()
    orchestrator = Orchestrator(
        decomposer=decomposer,
        dispatcher=dispatcher,
        aggregator=aggregator,
        max_concurrent=2,  # 限制 2 个并发
    )

    result = await orchestrator.run(
        goal="目标",
        parent_contract=_make_parent_contract(),
        parent_session=_make_parent_session(),
    )

    # 3 个子 Agent，并发上限 2，仍能全部完成
    assert result.aggregation is not None
    assert result.aggregation.total == 3
    assert result.aggregation.succeeded == 3
    assert result.is_complete is True


# ============================================================
# 子 Agent 失败导致整体失败测试
# ============================================================


@pytest.mark.asyncio
async def test_orchestrator_failed_subagent_makes_result_incomplete() -> None:
    """任一子 Agent 失败时整体 is_complete 应为 False。"""
    # 用启发式分解，让第一个功能项的 AgentLoop 返回失败结果
    # 但 contract_id 是动态生成的，难以预知
    # 改用：让 AgentLoopFactory 对包含特定关键词的 intent 抛异常
    orchestrator = _make_orchestrator(
        model_features=[
            {"description": "fail-功能", "acceptance": "失败验收"},  # 工厂会拒绝
            {"description": "正常功能", "acceptance": "成功验收"},
        ],
        factory_error_on_intent="fail-功能",
    )

    result = await orchestrator.run(
        goal="目标",
        parent_contract=_make_parent_contract(),
        parent_session=_make_parent_session(),
    )

    assert result.is_complete is False
    assert result.aggregation is not None
    assert result.aggregation.failed == 1
    assert result.aggregation.succeeded == 1
    assert "失败" in (result.failure_reason or "")
