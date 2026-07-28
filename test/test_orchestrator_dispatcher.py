"""子任务分发器测试用例。

覆盖 src/orchestrator/dispatcher.py 的主要功能：
- dispatch 单个功能项（成功路径）
- dispatch_all 批量分发
- 分发失败处理（契约生成异常 / AgentLoop 构造异常）
- 子契约派生（继承父升级策略、预算减半）
- 子会话创建（parent_session_id）
- 验收标准来自 feature.acceptance
"""

from __future__ import annotations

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
from src.orchestrator.dispatcher import TaskDispatcher
from src.orchestrator.types import FeatureItem
from src.session.types import Session
from src.subagent.subagent import SubAgent
from src.subagent.types import SubAgentStatus


# ============================================================
# 测试辅助
# ============================================================


class MockAgentLoopFactory:
    """可编程的 mock AgentLoopFactory。"""

    def __init__(self, error: Exception | None = None) -> None:
        self._error = error
        self.created: list[tuple[TaskContract, Session]] = []

    def create(self, contract: TaskContract, session: Session) -> AgentLoop:
        if self._error is not None:
            raise self._error
        self.created.append((contract, session))
        return _StubAgentLoop()


class _StubAgentLoop(AgentLoop):
    """最小可用的 AgentLoop 桩。"""

    def __init__(self) -> None:
        pass

    async def run(self) -> AgentResult:
        # 仅用于测试分发，不真正执行
        return AgentResult(
            contract_id="c-stub",
            final_state=AgentState.DONE,
            is_complete=True,
            steps_taken=0,
            time_used=0.0,
            tokens_used=0,
        )


def _make_parent_contract() -> TaskContract:
    """构造父契约。"""
    return TaskContract(
        contract_id="parent-c-001",
        intent="父任务",
        scope=["src/"],
        acceptance_criteria=[
            AcceptanceCriteria(description="父验收", verifier="test")
        ],
        budget=Budget(
            max_steps=20,
            max_time_seconds=600.0,
            max_cost_tokens=100_000,
            max_no_progress_steps=3,
        ),
        escalation=EscalationPolicy(
            on_budget_exhausted="escalate",
            on_no_progress="replan",
            on_tool_failure="retry",
        ),
    )


def _make_parent_session() -> Session:
    """构造父会话。"""
    return Session.create(
        session_id="parent-s-001",
        project_id="proj-001",
        task_intent="父任务",
        workspace_path="/workspace",
    )


def _make_feature(
    feature_id: str = "feat-001",
    description: str = "实现 API",
    acceptance: str = "API 可独立调用",
    scope: list[str] | None = None,
) -> FeatureItem:
    return FeatureItem(
        feature_id=feature_id,
        description=description,
        acceptance=acceptance,
        scope=scope or ["src/api.py"],
    )


# ============================================================
# 单个分发成功测试
# ============================================================


def test_dispatch_success() -> None:
    """dispatch 成功应返回完整的 DispatchResult。"""
    builder = ContractBuilder()
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(builder, factory)

    feature = _make_feature()
    parent_contract = _make_parent_contract()
    parent_session = _make_parent_session()

    result = dispatcher.dispatch(feature, parent_contract, parent_session)

    assert result.is_dispatched is True
    assert result.feature_id == "feat-001"
    assert result.contract is not None
    assert result.session is not None
    assert result.subagent is not None
    assert result.reason == ""
    assert isinstance(result.subagent, SubAgent)
    assert result.subagent.status is SubAgentStatus.CREATED
    assert result.subagent.feature_id == "feat-001"


def test_dispatch_creates_sub_contract_with_parent_id() -> None:
    """子契约应继承父契约 ID 与升级策略。"""
    builder = ContractBuilder()
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(builder, factory)

    parent_contract = _make_parent_contract()
    result = dispatcher.dispatch(
        _make_feature(), parent_contract, _make_parent_session()
    )

    assert result.contract is not None
    assert result.contract.parent_contract_id == "parent-c-001"
    assert result.contract.is_subtask is True
    assert (
        result.contract.escalation.on_budget_exhausted
        == parent_contract.escalation.on_budget_exhausted
    )


def test_dispatch_sub_contract_budget_halved() -> None:
    """子契约预算应为父契约的一半。"""
    builder = ContractBuilder()
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(builder, factory)

    parent_contract = _make_parent_contract()
    result = dispatcher.dispatch(
        _make_feature(), parent_contract, _make_parent_session()
    )

    sub_budget = result.contract.budget
    assert sub_budget.max_steps == 10  # 20 // 2
    assert sub_budget.max_time_seconds == 300.0  # 600 / 2
    assert sub_budget.max_cost_tokens == 50_000  # 100_000 // 2


def test_dispatch_sub_contract_inherits_escalation() -> None:
    """子契约应继承父契约的升级策略。"""
    builder = ContractBuilder()
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(builder, factory)

    parent_contract = _make_parent_contract()
    result = dispatcher.dispatch(
        _make_feature(), parent_contract, _make_parent_session()
    )

    assert (
        result.contract.escalation.on_no_progress
        == parent_contract.escalation.on_no_progress
    )
    assert (
        result.contract.escalation.on_tool_failure
        == parent_contract.escalation.on_tool_failure
    )


def test_dispatch_creates_sub_session_with_parent_id() -> None:
    """子会话应包含 parent_session_id。"""
    builder = ContractBuilder()
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(builder, factory)

    parent_session = _make_parent_session()
    result = dispatcher.dispatch(
        _make_feature(), _make_parent_contract(), parent_session
    )

    assert result.session is not None
    assert result.session.meta.parent_session_id == "parent-s-001"
    assert result.session.project_id == "proj-001"
    assert result.session.workspace_path == "/workspace"


def test_dispatch_records_subsession_event() -> None:
    """分发应在子会话记录 subsession_created 事件。"""
    builder = ContractBuilder()
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(builder, factory)

    result = dispatcher.dispatch(
        _make_feature(), _make_parent_contract(), _make_parent_session()
    )

    event_types = [e.event_type for e in result.session.history.entries]
    assert "subsession_created" in event_types


def test_dispatch_uses_feature_acceptance_as_criteria() -> None:
    """子契约验收标准应来自 feature.acceptance。"""
    builder = ContractBuilder()
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(builder, factory)

    feature = _make_feature(acceptance="API 可独立调用且测试通过")
    result = dispatcher.dispatch(feature, _make_parent_contract(), _make_parent_session())

    assert result.contract is not None
    assert len(result.contract.acceptance_criteria) == 1
    criteria = result.contract.acceptance_criteria[0]
    assert criteria.description == "API 可独立调用且测试通过"
    assert criteria.verifier == "assertion"


def test_dispatch_uses_description_when_no_acceptance() -> None:
    """feature 无 acceptance 时应用 description 兜底。"""
    builder = ContractBuilder()
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(builder, factory)

    feature = _make_feature(description="实现 API", acceptance="")
    result = dispatcher.dispatch(feature, _make_parent_contract(), _make_parent_session())

    criteria = result.contract.acceptance_criteria[0]
    assert criteria.description == "实现 API"


# ============================================================
# 批量分发测试
# ============================================================


def test_dispatch_all_returns_results_in_order() -> None:
    """dispatch_all 应保持顺序返回。"""
    builder = ContractBuilder()
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(builder, factory)

    features = [
        _make_feature("feat-001", "功能 1"),
        _make_feature("feat-002", "功能 2"),
        _make_feature("feat-003", "功能 3"),
    ]

    results = dispatcher.dispatch_all(
        features, _make_parent_contract(), _make_parent_session()
    )

    assert len(results) == 3
    assert [r.feature_id for r in results] == ["feat-001", "feat-002", "feat-003"]
    assert all(r.is_dispatched for r in results)


def test_dispatch_all_empty() -> None:
    """dispatch_all 空列表应返回空。"""
    builder = ContractBuilder()
    factory = MockAgentLoopFactory()
    dispatcher = TaskDispatcher(builder, factory)

    results = dispatcher.dispatch_all(
        [], _make_parent_contract(), _make_parent_session()
    )
    assert results == []


# ============================================================
# 分发失败测试
# ============================================================


def test_dispatch_factory_error_returns_failed_result() -> None:
    """AgentLoopFactory 抛异常应返回未分发的 DispatchResult。"""
    builder = ContractBuilder()
    factory = MockAgentLoopFactory(error=RuntimeError("工厂不可用"))
    dispatcher = TaskDispatcher(builder, factory)

    result = dispatcher.dispatch(
        _make_feature(), _make_parent_contract(), _make_parent_session()
    )

    assert result.is_dispatched is False
    assert result.subagent is None
    assert result.contract is not None  # 契约已生成
    assert result.session is not None  # 会话已创建
    assert "工厂不可用" in result.reason
    assert "RuntimeError" in result.reason


def test_dispatch_all_partial_failure() -> None:
    """批量分发中部分失败应不影响其他。"""
    builder = ContractBuilder()

    class _PartialFactory:
        """按 feature_id 决定成功或失败。"""

        def __init__(self) -> None:
            self.created: list[tuple[TaskContract, Session]] = []

        def create(self, contract: TaskContract, session: Session) -> AgentLoop:
            if "fail" in contract.intent:
                raise RuntimeError("故意失败")
            self.created.append((contract, session))
            return _StubAgentLoop()

    dispatcher = TaskDispatcher(builder, _PartialFactory())

    features = [
        _make_feature("feat-001", "功能 1"),
        _make_feature("feat-002", "fail-功能"),
        _make_feature("feat-003", "功能 3"),
    ]

    results = dispatcher.dispatch_all(
        features, _make_parent_contract(), _make_parent_session()
    )

    assert len(results) == 3
    assert results[0].is_dispatched is True
    assert results[1].is_dispatched is False
    assert "故意失败" in results[1].reason
    assert results[2].is_dispatched is True
