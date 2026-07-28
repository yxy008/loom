"""SubAgent 生命周期测试用例。

覆盖 src/subagent/subagent.py 的主要功能：
- 创建（CREATED）
- 执行成功（CREATED → RUNNING → COMPLETED）
- 执行失败（CREATED → RUNNING → FAILED）
- AgentLoop 异常处理（异常 → FAILED）
- 外部终止（CREATED/RUNNING → TERMINATED）
- 资源注册与释放
- 状态转移合法性校验
- 幂等 release
"""

from __future__ import annotations

import pytest

from src.agent.loop import AgentLoop
from src.agent.state import AgentState
from src.agent.types import AgentResult
from src.contract.types import (
    AcceptanceCriteria,
    Budget,
    TaskContract,
)
from src.session.types import Session
from src.subagent.subagent import SubAgent
from src.subagent.types import SubAgentStatus


# ============================================================
# 测试辅助：可编程的 MockAgentLoop
# ============================================================


class MockAgentLoop(AgentLoop):
    """可编程的 mock AgentLoop，按预设返回 AgentResult 或抛异常。"""

    def __init__(
        self,
        result: AgentResult | None = None,
        error: Exception | None = None,
    ) -> None:
        """初始化。

        Args:
            result: 预设的 AgentResult。error 优先级更高。
            error: 预设的异常。
        """
        # 不调用 super().__init__，避免依赖 contract/decider 等
        self._result = result
        self._error = error
        self._run_called = False

    async def run(self) -> AgentResult:
        """重写 run，返回预设结果或抛预设异常。"""
        self._run_called = True
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result

    @property
    def run_called(self) -> bool:
        """是否已调用 run。"""
        return self._run_called


def _make_contract(
    *,
    contract_id: str = "c-001",
    acceptance_passed: bool = True,
    acceptance_evidence: str = "测试通过",
) -> TaskContract:
    """构造测试用 TaskContract。"""
    criteria = AcceptanceCriteria(
        description="验收标准 1",
        verifier="test",
        passed=acceptance_passed,
        evidence=acceptance_evidence,
    )
    return TaskContract(
        contract_id=contract_id,
        intent="测试任务",
        acceptance_criteria=[criteria],
        budget=Budget(max_steps=10, max_time_seconds=60.0),
    )


def _make_session(session_id: str = "s-001") -> Session:
    """构造测试用 Session。"""
    return Session.create(
        session_id=session_id,
        project_id="proj-001",
        task_intent="测试任务",
    )


def _make_agent_result(
    *,
    is_complete: bool = True,
    final_state: AgentState = AgentState.DONE,
    failure_reason: str | None = None,
) -> AgentResult:
    """构造测试用 AgentResult。"""
    return AgentResult(
        contract_id="c-001",
        final_state=final_state,
        is_complete=is_complete,
        steps_taken=3,
        time_used=5.5,
        tokens_used=1000,
        failure_reason=failure_reason,
        trace=[{"phase": "plan"}, {"phase": "act"}, {"phase": "observe"}],
    )


# ============================================================
# 创建与属性测试
# ============================================================


def test_subagent_create_defaults() -> None:
    """创建 SubAgent 应进入 CREATED 状态。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result())

    subagent = SubAgent(
        contract=contract,
        session=session,
        agent_loop=loop,
        feature_id="feat-001",
    )

    assert subagent.status is SubAgentStatus.CREATED
    assert subagent.is_terminal is False
    assert subagent.result is None
    assert subagent.feature_id == "feat-001"
    assert subagent.session_id == "s-001"
    assert subagent.contract_id == "c-001"
    assert subagent.subagent_id.startswith("sub-")


def test_subagent_create_with_explicit_id() -> None:
    """显式传入 subagent_id 应被采用。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result())

    subagent = SubAgent(
        contract=contract,
        session=session,
        agent_loop=loop,
        feature_id="feat-001",
        subagent_id="sub-explicit-001",
    )

    assert subagent.subagent_id == "sub-explicit-001"


# ============================================================
# 执行成功测试
# ============================================================


@pytest.mark.asyncio
async def test_subagent_run_completed() -> None:
    """AgentLoop 返回 is_complete=True 且 DONE 时应进入 COMPLETED。"""
    contract = _make_contract(acceptance_passed=True, acceptance_evidence="测试通过")
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result(is_complete=True))

    subagent = SubAgent(
        contract=contract,
        session=session,
        agent_loop=loop,
        feature_id="feat-001",
    )

    result = await subagent.run()

    assert loop.run_called is True
    assert subagent.status is SubAgentStatus.COMPLETED
    assert subagent.is_terminal is True
    assert result.status is SubAgentStatus.COMPLETED
    assert result.is_complete is True
    assert result.succeeded is True
    assert "测试通过" in result.evidence
    assert result.steps_taken == 3
    assert result.time_used == 5.5
    assert result.failure_reason is None


@pytest.mark.asyncio
async def test_subagent_run_records_session_events() -> None:
    """run 完成后应在 session.history 记录 started 与 completed 事件。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result(is_complete=True))

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    await subagent.run()

    event_types = [entry.event_type for entry in session.history.entries]
    assert "subagent_started" in event_types
    assert "subagent_completed" in event_types


# ============================================================
# 执行失败测试
# ============================================================


@pytest.mark.asyncio
async def test_subagent_run_failed_when_not_complete() -> None:
    """AgentResult.is_complete=False 时应进入 FAILED。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(
        result=_make_agent_result(
            is_complete=False,
            final_state=AgentState.FAILED,
            failure_reason="预算耗尽",
        )
    )

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    result = await subagent.run()

    assert subagent.status is SubAgentStatus.FAILED
    assert result.status is SubAgentStatus.FAILED
    assert result.is_complete is False
    assert result.succeeded is False
    assert result.failure_reason == "预算耗尽"


@pytest.mark.asyncio
async def test_subagent_run_failed_when_state_not_done() -> None:
    """final_state != DONE 时应进入 FAILED，即使 is_complete=True。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(
        result=_make_agent_result(
            is_complete=True, final_state=AgentState.FAILED, failure_reason="状态机异常"
        )
    )

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    result = await subagent.run()

    assert subagent.status is SubAgentStatus.FAILED
    assert result.status is SubAgentStatus.FAILED


@pytest.mark.asyncio
async def test_subagent_run_handles_exception() -> None:
    """AgentLoop 抛异常应转为 FAILED 结果，不向上抛。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(error=RuntimeError("模型调用失败"))

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    result = await subagent.run()

    assert subagent.status is SubAgentStatus.FAILED
    assert result.status is SubAgentStatus.FAILED
    assert result.is_complete is False
    assert "RuntimeError" in (result.failure_reason or "")
    assert "模型调用失败" in (result.failure_reason or "")


@pytest.mark.asyncio
async def test_subagent_run_records_failed_event_on_exception() -> None:
    """异常时应在 session 记录 subagent_failed 事件。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(error=ValueError("参数错误"))

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    await subagent.run()

    event_types = [entry.event_type for entry in session.history.entries]
    assert "subagent_started" in event_types
    assert "subagent_failed" in event_types


# ============================================================
# 重复执行测试
# ============================================================


@pytest.mark.asyncio
async def test_subagent_run_after_terminal_raises() -> None:
    """终态后再次 run 应抛 RuntimeError。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result(is_complete=True))

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    await subagent.run()

    with pytest.raises(RuntimeError, match="已处于终态"):
        await subagent.run()


# ============================================================
# 终止测试
# ============================================================


def test_subagent_terminate_from_created() -> None:
    """CREATED 状态可直接终止为 TERMINATED。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result())

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    result = subagent.terminate("用户取消")

    assert subagent.status is SubAgentStatus.TERMINATED
    assert subagent.is_terminal is True
    assert result.status is SubAgentStatus.TERMINATED
    assert result.is_complete is False
    assert result.failure_reason == "用户取消"


def test_subagent_terminate_returns_existing_result_when_terminal() -> None:
    """已终态时 terminate 应返回现有结果。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result(is_complete=True))

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    # 同步执行：直接构造终态（用 terminate 进入 TERMINATED）
    first_result = subagent.terminate("第一次终止")
    second_result = subagent.terminate("第二次终止")

    assert first_result.status is SubAgentStatus.TERMINATED
    assert second_result.status is SubAgentStatus.TERMINATED
    # 第二次返回的是已有结果
    assert second_result is first_result


def test_subagent_terminate_default_reason() -> None:
    """未提供 reason 时使用默认原因。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result())

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    result = subagent.terminate()

    assert result.failure_reason == "被外部终止"


# ============================================================
# 资源管理测试
# ============================================================


class _FakeResource:
    """模拟可关闭的资源。"""

    def __init__(self) -> None:
        self.closed = False
        self.close_count = 0

    def close(self) -> None:
        """关闭资源。"""
        self.closed = True
        self.close_count += 1


def test_subagent_register_and_get_resource() -> None:
    """register_resource / get_resource 应正确存取。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result())

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    resource = _FakeResource()
    subagent.register_resource("queue", resource)

    assert subagent.get_resource("queue") is resource
    assert subagent.get_resource("not_exist") is None


def test_subagent_release_closes_resources() -> None:
    """release 应调用资源的 close 方法。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result())

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    resource = _FakeResource()
    subagent.register_resource("queue", resource)

    subagent.release()

    assert resource.closed is True
    assert resource.close_count == 1


def test_subagent_release_idempotent() -> None:
    """多次调用 release 应安全（幂等）。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result())

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    resource = _FakeResource()
    subagent.register_resource("queue", resource)

    subagent.release()
    subagent.release()
    subagent.release()

    assert resource.close_count == 1


def test_subagent_release_handles_resource_close_error() -> None:
    """资源 close 抛异常不应阻塞其他资源释放。"""
    contract = _make_contract()
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result())

    class _BadResource:
        def close(self) -> None:
            raise RuntimeError("关闭失败")

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    bad = _BadResource()
    good = _FakeResource()
    subagent.register_resource("bad", bad)
    subagent.register_resource("good", good)

    # 不应抛异常
    subagent.release()
    assert good.closed is True


# ============================================================
# 证据收集测试
# ============================================================


@pytest.mark.asyncio
async def test_subagent_collect_evidence_from_passed_criteria() -> None:
    """完成的子 Agent 应从契约验收标准收集证据。"""
    criteria1 = AcceptanceCriteria(
        description="单元测试通过",
        verifier="test",
        passed=True,
        evidence="5 个测试通过",
    )
    criteria2 = AcceptanceCriteria(
        description="lint 通过",
        verifier="lint",
        passed=True,
        evidence="无 lint 错误",
    )
    contract = TaskContract(
        contract_id="c-002",
        intent="测试任务",
        acceptance_criteria=[criteria1, criteria2],
        budget=Budget(),
    )
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result(is_complete=True))

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    result = await subagent.run()

    assert "单元测试通过" in result.evidence
    assert "5 个测试通过" in result.evidence
    assert "lint 通过" in result.evidence
    assert "无 lint 错误" in result.evidence


@pytest.mark.asyncio
async def test_subagent_collect_evidence_fallback_to_trace() -> None:
    """无验收证据时应回退到 trace 末尾摘要。"""
    contract = TaskContract(
        contract_id="c-003",
        intent="测试任务",
        acceptance_criteria=[],  # 无验收标准
        budget=Budget(),
    )
    session = _make_session()
    loop = MockAgentLoop(result=_make_agent_result(is_complete=True))

    subagent = SubAgent(
        contract=contract, session=session, agent_loop=loop, feature_id="feat-001"
    )
    result = await subagent.run()

    # 无验收证据时回退到 trace
    assert "observe" in result.evidence or "无显式证据" in result.evidence
