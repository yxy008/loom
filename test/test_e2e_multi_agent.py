"""多 Agent 协作端到端测试。

对应 spec SubTask 20.3：多 Agent 协作端到端测试。

覆盖：
- 并发执行多个子 Agent（全部成功）
- 部分失败场景（1 个失败，其他成功）
- 资源释放（所有子 Agent 终态后 release）
- 状态查询（CREATED/RUNNING/COMPLETED/FAILED）
- 目标分解 → 子任务分发 → 并发执行 → 结果汇聚（简化版端到端）
- 子 Agent 生命周期严格性（CREATED → RUNNING → COMPLETED/FAILED）
"""

from __future__ import annotations

from typing import Any

import pytest

from src.agent.loop import AgentLoop
from src.agent.state import AgentState
from src.agent.types import Action, AgentResult, Decider, Observation, ToolExecutor
from src.contract.types import AcceptanceCriteria, TaskContract
from src.observability.completion_gate import CompletionGate
from src.observability.verifier import (
    AcceptanceVerifierImpl,
    ManualVerifier,
    VerifierRegistry,
)
from src.orchestrator.types import (
    AggregationResult,
    DecompositionResult,
    FeatureItem,
)
from src.session.types import Session
from src.subagent.concurrency import ConcurrencyController
from src.subagent.subagent import SubAgent
from src.subagent.types import SubAgentResult, SubAgentStatus


# ============================================================
# Mock Decider：按预设动作序列决策
# ============================================================


class _ScriptedDecider:
    """按预设动作序列决策的 Decider。

    按顺序返回预设的 Action，用完则返回 stop。
    """

    def __init__(self, actions: list[Action]) -> None:
        """初始化。

        Args:
            actions: 预设动作序列。
        """
        self._actions = list(actions)
        self._index = 0

    async def decide(
        self,
        contract: TaskContract,
        observations: list[Observation],
    ) -> Action:
        """按顺序返回预设动作。"""
        if self._index < len(self._actions):
            action = self._actions[self._index]
            self._index += 1
            return action
        return Action(kind="stop", reason="预设动作用完")


# ============================================================
# Mock ToolExecutor：按预设结果返回观察
# ============================================================


class _ScriptedToolExecutor:
    """按预设结果返回观察的 ToolExecutor。"""

    def __init__(self, results: list[Observation]) -> None:
        """初始化。

        Args:
            results: 预设观察结果序列。
        """
        self._results = list(results)
        self._index = 0
        self.executed_actions: list[Action] = []

    async def execute(self, action: Action) -> Observation:
        """按顺序返回预设观察。"""
        self.executed_actions.append(action)
        if self._index < len(self._results):
            obs = self._results[self._index]
            self._index += 1
            return obs
        # 兜底：成功空输出
        return Observation(
            tool_name=action.tool_name or "unknown",
            success=True,
            output="",
        )


# ============================================================
# 辅助工厂
# ============================================================


def _make_contract(
    *,
    contract_id: str = "contract-sub",
    intent: str = "子任务",
    verifier_passed: bool = True,
) -> TaskContract:
    """构造子任务契约。"""
    criteria = [
        AcceptanceCriteria(description="功能已实现", verifier="manual"),
    ]
    if verifier_passed:
        for c in criteria:
            c.mark_passed(evidence="手动验收通过")
    return TaskContract(
        contract_id=contract_id,
        intent=intent,
        scope=["src/"],
        acceptance_criteria=criteria,
    )


def _make_session(session_id: str = "s-sub", parent_id: str = "s-main") -> Session:
    """构造子 Agent 会话。"""
    return Session.create(
        session_id=session_id,
        project_id="loom",
        task_intent="子任务",
        parent_session_id=parent_id,
    )


def _make_subagent(
    *,
    contract: TaskContract | None = None,
    session: Session | None = None,
    actions: list[Action] | None = None,
    observations: list[Observation] | None = None,
    feature_id: str = "feature-1",
    verifier_passed: bool = True,
) -> SubAgent:
    """构造子 Agent。

    默认配置：1 步工具调用成功 + stop，验收通过。
    """
    contract = contract or _make_contract(verifier_passed=verifier_passed)
    session = session or _make_session()

    if actions is None:
        actions = [
            Action(kind="tool_call", tool_name="shell", args={"command": "echo ok"}),
            Action(kind="stop", reason="完成"),
        ]
    if observations is None:
        observations = [
            Observation(tool_name="shell", success=True, output="ok"),
        ]

    decider = _ScriptedDecider(actions)
    executor = _ScriptedToolExecutor(observations)

    # 构造 CompletionGate（若验收通过）
    if verifier_passed:
        registry = VerifierRegistry()
        registry.register("manual", ManualVerifier())
        verifier_impl = AcceptanceVerifierImpl(registry=registry)
        loop = AgentLoop(
            contract=contract,
            decider=decider,
            tool_executor=executor,
            verifier=verifier_impl,
        )
    else:
        loop = AgentLoop(
            contract=contract,
            decider=decider,
            tool_executor=executor,
        )

    return SubAgent(
        contract=contract,
        session=session,
        agent_loop=loop,
        feature_id=feature_id,
    )


# ============================================================
# 并发执行测试
# ============================================================


class TestConcurrentSubAgents:
    """并发执行多个子 Agent 测试。"""

    @pytest.mark.asyncio
    async def test_all_succeed(self) -> None:
        """3 个子 Agent 并发执行，全部成功。"""
        subagents = [
            _make_subagent(
                contract=_make_contract(contract_id=f"c-{i}", intent=f"子任务 {i}"),
                session=_make_session(session_id=f"s-{i}"),
                feature_id=f"feature-{i}",
            )
            for i in range(3)
        ]

        controller = ConcurrencyController(max_concurrent=2)
        for sa in subagents:
            controller.submit(sa)

        results = await controller.run_all()

        # 验证结果数量
        assert len(results) == 3
        # 所有子 Agent 应进入 COMPLETED 终态
        for r in results:
            assert r.status is SubAgentStatus.COMPLETED
            assert r.is_complete is True
            assert r.succeeded is True

        # 控制器状态：全部终态
        assert controller.terminal_count == 3
        assert controller.pending_count == 0
        assert controller.running_count == 0

        # 释放资源
        controller.release_all()

    @pytest.mark.asyncio
    async def test_partial_failure(self) -> None:
        """3 个子 Agent，1 个失败（验收未通过），其他成功。"""
        # 子 Agent 0、2 成功，子 Agent 1 失败（验收未通过）
        subagents = [
            _make_subagent(
                contract=_make_contract(
                    contract_id=f"c-{i}",
                    verifier_passed=(i != 1),
                ),
                session=_make_session(session_id=f"s-{i}"),
                feature_id=f"feature-{i}",
                verifier_passed=(i != 1),
            )
            for i in range(3)
        ]

        controller = ConcurrencyController(max_concurrent=3)
        for sa in subagents:
            controller.submit(sa)

        results = await controller.run_all()

        assert len(results) == 3
        # 子 Agent 0、2 成功
        assert results[0].status is SubAgentStatus.COMPLETED
        assert results[0].is_complete is True
        assert results[2].status is SubAgentStatus.COMPLETED
        assert results[2].is_complete is True
        # 子 Agent 1 失败
        assert results[1].status is SubAgentStatus.FAILED
        assert results[1].is_complete is False
        assert results[1].failure_reason is not None

        controller.release_all()

    @pytest.mark.asyncio
    async def test_max_concurrent_limit(self) -> None:
        """最大并发数限制：5 个子 Agent，max_concurrent=2。"""
        subagents = [
            _make_subagent(
                contract=_make_contract(contract_id=f"c-{i}"),
                session=_make_session(session_id=f"s-{i}"),
                feature_id=f"f-{i}",
            )
            for i in range(5)
        ]

        controller = ConcurrencyController(max_concurrent=2)
        for sa in subagents:
            controller.submit(sa)

        # 提交后都在 CREATED 状态
        assert controller.pending_count == 5
        assert controller.max_concurrent == 2

        results = await controller.run_all()

        # 全部完成
        assert len(results) == 5
        assert all(r.status is SubAgentStatus.COMPLETED for r in results)

        controller.release_all()


# ============================================================
# 子 Agent 生命周期测试
# ============================================================


class TestSubAgentLifecycle:
    """子 Agent 生命周期测试。"""

    @pytest.mark.asyncio
    async def test_created_to_running_to_completed(self) -> None:
        """CREATED → RUNNING → COMPLETED。"""
        subagent = _make_subagent()
        assert subagent.status is SubAgentStatus.CREATED
        assert subagent.is_terminal is False

        result = await subagent.run()

        assert subagent.status is SubAgentStatus.COMPLETED
        assert subagent.is_terminal is True
        assert result.status is SubAgentStatus.COMPLETED
        assert result.is_complete is True

    @pytest.mark.asyncio
    async def test_created_to_running_to_failed(self) -> None:
        """CREATED → RUNNING → FAILED（验收未通过）。"""
        subagent = _make_subagent(verifier_passed=False)
        assert subagent.status is SubAgentStatus.CREATED

        result = await subagent.run()

        assert subagent.status is SubAgentStatus.FAILED
        assert subagent.is_terminal is True
        assert result.status is SubAgentStatus.FAILED
        assert result.is_complete is False

    @pytest.mark.asyncio
    async def test_terminal_cannot_run_again(self) -> None:
        """终态后不能再次执行。"""
        subagent = _make_subagent()
        await subagent.run()
        assert subagent.is_terminal is True

        with pytest.raises(RuntimeError):
            await subagent.run()

    @pytest.mark.asyncio
    async def test_terminate_created_subagent(self) -> None:
        """CREATED 状态直接 TERMINATED（未启动就取消）。"""
        subagent = _make_subagent()
        assert subagent.status is SubAgentStatus.CREATED

        result = subagent.terminate(reason="用户取消")

        assert subagent.status is SubAgentStatus.TERMINATED
        assert result.status is SubAgentStatus.TERMINATED
        assert result.is_complete is False
        assert "用户取消" in (result.failure_reason or "")

    @pytest.mark.asyncio
    async def test_resource_release_idempotent(self) -> None:
        """资源释放幂等：多次调用安全。"""
        subagent = _make_subagent()
        subagent.register_resource("test", {"close": lambda: None})

        await subagent.run()
        subagent.release()
        subagent.release()  # 再次调用不应抛异常

    @pytest.mark.asyncio
    async def test_session_events_recorded(self) -> None:
        """子 Agent 执行过程中记录会话事件。"""
        session = _make_session()
        subagent = _make_subagent(session=session)

        await subagent.run()

        # Session 历史应包含子 Agent 启动与完成事件
        history = session.history.entries
        event_types = [e.event_type for e in history]
        assert "subagent_started" in event_types
        assert "subagent_completed" in event_types


# ============================================================
# 结果汇聚测试
# ============================================================


class TestResultAggregation:
    """结果汇聚测试。"""

    @pytest.mark.asyncio
    async def test_aggregation_all_succeeded(self) -> None:
        """汇聚：全部成功。"""
        subagents = [
            _make_subagent(
                contract=_make_contract(contract_id=f"c-{i}"),
                session=_make_session(session_id=f"s-{i}"),
                feature_id=f"f-{i}",
            )
            for i in range(3)
        ]

        controller = ConcurrencyController(max_concurrent=3)
        for sa in subagents:
            controller.submit(sa)
        results = await controller.run_all()
        controller.release_all()

        # 手动构造 AggregationResult（模拟 ResultAggregator 行为）
        aggregation = AggregationResult(
            total=3,
            succeeded=sum(1 for r in results if r.succeeded),
            failed=sum(1 for r in results if r.status is SubAgentStatus.FAILED),
            terminated=sum(1 for r in results if r.status is SubAgentStatus.TERMINATED),
            results=results,
        )

        assert aggregation.total == 3
        assert aggregation.succeeded == 3
        assert aggregation.failed == 0
        assert aggregation.terminated == 0
        assert aggregation.is_all_succeeded is True
        assert aggregation.completion_ratio == 1.0

    @pytest.mark.asyncio
    async def test_aggregation_partial_failure(self) -> None:
        """汇聚：部分失败。"""
        subagents = [
            _make_subagent(
                contract=_make_contract(contract_id=f"c-{i}", verifier_passed=(i != 1)),
                session=_make_session(session_id=f"s-{i}"),
                feature_id=f"f-{i}",
                verifier_passed=(i != 1),
            )
            for i in range(3)
        ]

        controller = ConcurrencyController(max_concurrent=3)
        for sa in subagents:
            controller.submit(sa)
        results = await controller.run_all()
        controller.release_all()

        aggregation = AggregationResult(
            total=3,
            succeeded=sum(1 for r in results if r.succeeded),
            failed=sum(1 for r in results if r.status is SubAgentStatus.FAILED),
            terminated=sum(1 for r in results if r.status is SubAgentStatus.TERMINATED),
            results=results,
        )

        assert aggregation.total == 3
        assert aggregation.succeeded == 2
        assert aggregation.failed == 1
        assert aggregation.terminated == 0
        assert aggregation.is_all_succeeded is False
        assert aggregation.completion_ratio == 2 / 3


# ============================================================
# 目标分解 + 子任务分发端到端测试
# ============================================================


class TestDecompositionAndDispatch:
    """目标分解与子任务分发端到端测试。"""

    @pytest.mark.asyncio
    async def test_full_orchestration_pipeline(self) -> None:
        """完整调度流水线：分解 → 分发 → 并发执行 → 汇聚。"""
        # 阶段 1：模拟目标分解（构造 DecompositionResult）
        features = [
            FeatureItem(
                feature_id=f"f-{i}",
                description=f"功能点 {i}",
                acceptance=f"功能点 {i} 可独立运行",
            )
            for i in range(3)
        ]
        decomposition = DecompositionResult(
            goal="实现一个完整功能",
            features=features,
        )
        assert decomposition.is_empty is False
        assert len(decomposition.features) == 3

        # 阶段 2：为每个功能项构造子 Agent（模拟分发）
        subagents = [
            _make_subagent(
                contract=_make_contract(
                    contract_id=f"c-{f.feature_id}",
                    intent=f.description,
                ),
                session=_make_session(session_id=f"s-{f.feature_id}"),
                feature_id=f.feature_id,
            )
            for f in decomposition.features
        ]
        assert len(subagents) == 3

        # 阶段 3：并发执行
        controller = ConcurrencyController(max_concurrent=2)
        for sa in subagents:
            controller.submit(sa)
        results = await controller.run_all()
        controller.release_all()

        # 阶段 4：汇聚结果
        aggregation = AggregationResult(
            total=len(results),
            succeeded=sum(1 for r in results if r.succeeded),
            failed=sum(1 for r in results if r.status is SubAgentStatus.FAILED),
            terminated=sum(1 for r in results if r.status is SubAgentStatus.TERMINATED),
            results=results,
        )

        # 验证完整流水线
        assert aggregation.total == 3
        assert aggregation.succeeded == 3
        assert aggregation.is_all_succeeded is True

        # 每个子 Agent 的 feature_id 与分解结果对应
        feature_ids = {r.feature_id for r in results}
        assert feature_ids == {"f-0", "f-1", "f-2"}

    @pytest.mark.asyncio
    async def test_empty_decomposition(self) -> None:
        """空分解结果：无子 Agent，汇聚为空。"""
        decomposition = DecompositionResult(
            goal="无法分解的目标",
            features=[],
            reason="目标过于模糊",
        )
        assert decomposition.is_empty is True

        # 无子 Agent，run_all 返回空列表
        controller = ConcurrencyController(max_concurrent=2)
        results = await controller.run_all()
        assert results == []

        aggregation = AggregationResult(
            total=0,
            succeeded=0,
            failed=0,
            terminated=0,
            results=results,
        )
        assert aggregation.is_all_succeeded is False  # total=0 时不视为全部成功
        assert aggregation.completion_ratio == 0.0


# ============================================================
# 错误隔离测试
# ============================================================


class TestErrorIsolation:
    """错误隔离测试：单个子 Agent 失败不影响其他。"""

    @pytest.mark.asyncio
    async def test_one_failure_does_not_block_others(self) -> None:
        """1 个子 Agent 失败，其他子 Agent 仍正常完成。"""
        # 子 Agent 1 会失败（验收未通过）
        subagents = [
            _make_subagent(
                contract=_make_contract(
                    contract_id=f"c-{i}",
                    verifier_passed=(i != 1),
                ),
                session=_make_session(session_id=f"s-{i}"),
                feature_id=f"f-{i}",
                verifier_passed=(i != 1),
            )
            for i in range(3)
        ]

        controller = ConcurrencyController(max_concurrent=3)
        for sa in subagents:
            controller.submit(sa)

        results = await controller.run_all()
        controller.release_all()

        # 子 Agent 0、2 成功（不受子 Agent 1 失败影响）
        assert results[0].succeeded is True
        assert results[2].succeeded is True
        # 子 Agent 1 失败
        assert results[1].status is SubAgentStatus.FAILED
        assert results[1].is_complete is False

    @pytest.mark.asyncio
    async def test_subagent_exception_does_not_propagate(self) -> None:
        """子 Agent 内部异常不向上抛（转为 FAILED 结果）。"""
        # 构造一个会抛异常的 Decider
        class _ExceptionDecider:
            async def decide(
                self, contract: TaskContract, observations: list[Observation]
            ) -> Action:
                raise RuntimeError("决策器异常")

        contract = _make_contract()
        session = _make_session()
        loop = AgentLoop(
            contract=contract,
            decider=_ExceptionDecider(),  # type: ignore[arg-type]
            tool_executor=_ScriptedToolExecutor([]),
        )
        subagent = SubAgent(
            contract=contract,
            session=session,
            agent_loop=loop,
            feature_id="f-exception",
        )

        # 执行不应抛异常
        result = await subagent.run()

        # 异常转为 FAILED 结果
        assert result.status is SubAgentStatus.FAILED
        assert result.is_complete is False
        assert "决策器异常" in (result.failure_reason or "")
