"""并发控制器测试用例。

覆盖 src/subagent/concurrency.py 的主要功能：
- 初始化（max_concurrent 校验）
- submit / get_subagent / list_subagents / get_status
- run_all 并发执行
- run_one 单个执行
- terminate / terminate_all
- release_all
- summary 统计
- 属性：max_concurrent / pending_count / running_count / terminal_count
"""

from __future__ import annotations

import asyncio

import pytest

from src.agent.loop import AgentLoop
from src.agent.state import AgentState
from src.agent.types import AgentResult
from src.contract.types import Budget, TaskContract
from src.session.types import Session
from src.subagent.concurrency import ConcurrencyController
from src.subagent.subagent import SubAgent
from src.subagent.types import SubAgentStatus


# ============================================================
# 测试辅助
# ============================================================


class MockAgentLoop(AgentLoop):
    """可编程的 mock AgentLoop。"""

    def __init__(
        self,
        result: AgentResult | None = None,
        error: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self._result = result
        self._error = error
        self._delay = delay

    async def run(self) -> AgentResult:
        if self._delay > 0:
            await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


def _make_contract(contract_id: str = "c-001") -> TaskContract:
    return TaskContract(
        contract_id=contract_id,
        intent="测试任务",
        budget=Budget(max_steps=10, max_time_seconds=60.0),
    )


def _make_session(session_id: str = "s-001") -> Session:
    return Session.create(session_id=session_id, project_id="proj-001")


def _make_completed_result(
    contract_id: str = "c-001",
) -> AgentResult:
    return AgentResult(
        contract_id=contract_id,
        final_state=AgentState.DONE,
        is_complete=True,
        steps_taken=1,
        time_used=1.0,
        tokens_used=100,
    )


def _make_failed_result(
    contract_id: str = "c-001",
    failure_reason: str = "执行失败",
) -> AgentResult:
    return AgentResult(
        contract_id=contract_id,
        final_state=AgentState.FAILED,
        is_complete=False,
        steps_taken=1,
        time_used=1.0,
        tokens_used=100,
        failure_reason=failure_reason,
    )


def _make_subagent(
    subagent_id: str,
    loop: MockAgentLoop | None = None,
) -> SubAgent:
    contract = _make_contract(f"c-{subagent_id}")
    session = _make_session(f"s-{subagent_id}")
    if loop is None:
        loop = MockAgentLoop(result=_make_completed_result(f"c-{subagent_id}"))
    return SubAgent(
        contract=contract,
        session=session,
        agent_loop=loop,
        feature_id=f"feat-{subagent_id}",
        subagent_id=subagent_id,
    )


# ============================================================
# 初始化测试
# ============================================================


def test_controller_init_defaults() -> None:
    """默认 max_concurrent 应为 4。"""
    controller = ConcurrencyController()
    assert controller.max_concurrent == 4


def test_controller_init_invalid_max_concurrent() -> None:
    """max_concurrent < 1 应抛 ValueError。"""
    with pytest.raises(ValueError, match="不能小于 1"):
        ConcurrencyController(max_concurrent=0)

    with pytest.raises(ValueError, match="不能小于 1"):
        ConcurrencyController(max_concurrent=-1)


# ============================================================
# 提交与查询测试
# ============================================================


def test_controller_submit() -> None:
    """submit 应添加子 Agent。"""
    controller = ConcurrencyController()
    sub = _make_subagent("sub-001")
    controller.submit(sub)

    assert controller.get_subagent("sub-001") is sub
    assert len(controller.list_subagents()) == 1
    assert controller.get_status() == {"sub-001": SubAgentStatus.CREATED}


def test_controller_submit_duplicate_raises() -> None:
    """重复提交同一 subagent_id 应抛 ValueError。"""
    controller = ConcurrencyController()
    sub = _make_subagent("sub-001")
    controller.submit(sub)

    with pytest.raises(ValueError, match="已提交"):
        controller.submit(sub)


def test_controller_get_subagent_not_found() -> None:
    """get_subagent 不存在的 ID 应返回 None。"""
    controller = ConcurrencyController()
    assert controller.get_subagent("not-exist") is None


def test_controller_pending_count() -> None:
    """pending_count 应统计 CREATED 状态数。"""
    controller = ConcurrencyController()
    controller.submit(_make_subagent("sub-001"))
    controller.submit(_make_subagent("sub-002"))

    assert controller.pending_count == 2
    assert controller.running_count == 0
    assert controller.terminal_count == 0


# ============================================================
# 并发执行测试
# ============================================================


@pytest.mark.asyncio
async def test_controller_run_all_completed() -> None:
    """所有子 Agent 成功完成。"""
    controller = ConcurrencyController()
    sub1 = _make_subagent("sub-001")
    sub2 = _make_subagent("sub-002")
    controller.submit(sub1)
    controller.submit(sub2)

    results = await controller.run_all()

    assert len(results) == 2
    assert all(r.status is SubAgentStatus.COMPLETED for r in results)
    assert controller.terminal_count == 2


@pytest.mark.asyncio
async def test_controller_run_all_mixed_results() -> None:
    """部分成功部分失败。"""
    controller = ConcurrencyController()
    sub_ok = _make_subagent("sub-ok")
    sub_fail = _make_subagent(
        "sub-fail",
        loop=MockAgentLoop(result=_make_failed_result()),
    )
    controller.submit(sub_ok)
    controller.submit(sub_fail)

    results = await controller.run_all()

    statuses = {r.subagent_id: r.status for r in results}
    assert statuses["sub-ok"] is SubAgentStatus.COMPLETED
    assert statuses["sub-fail"] is SubAgentStatus.FAILED


@pytest.mark.asyncio
async def test_controller_run_all_empty() -> None:
    """无子 Agent 时 run_all 应返回空列表。"""
    controller = ConcurrencyController()
    results = await controller.run_all()
    assert results == []


@pytest.mark.asyncio
async def test_controller_run_one() -> None:
    """run_one 应执行单个子 Agent。"""
    controller = ConcurrencyController()
    sub = _make_subagent("sub-001")

    result = await controller.run_one(sub)

    assert result.status is SubAgentStatus.COMPLETED
    assert controller.get_subagent("sub-001") is sub


@pytest.mark.asyncio
async def test_controller_run_one_auto_submit() -> None:
    """run_one 对未提交的子 Agent 应自动提交。"""
    controller = ConcurrencyController()
    sub = _make_subagent("sub-auto")

    result = await controller.run_one(sub)

    assert result.status is SubAgentStatus.COMPLETED
    assert controller.get_subagent("sub-auto") is sub


@pytest.mark.asyncio
async def test_controller_run_all_with_exception() -> None:
    """AgentLoop 异常应被捕获为 FAILED。"""
    controller = ConcurrencyController()
    sub_err = _make_subagent(
        "sub-err",
        loop=MockAgentLoop(error=RuntimeError("模型调用失败")),
    )
    controller.submit(sub_err)

    results = await controller.run_all()

    assert len(results) == 1
    assert results[0].status is SubAgentStatus.FAILED
    assert "RuntimeError" in (results[0].failure_reason or "")


# ============================================================
# 终止测试
# ============================================================


def test_controller_terminate_created() -> None:
    """terminate CREATED 子 Agent 应进入 TERMINATED。"""
    controller = ConcurrencyController()
    sub = _make_subagent("sub-001")
    controller.submit(sub)

    result = controller.terminate("sub-001", "用户取消")

    assert result is not None
    assert result.status is SubAgentStatus.TERMINATED
    assert result.failure_reason == "用户取消"


def test_controller_terminate_not_found() -> None:
    """terminate 不存在的子 Agent 应返回 None。"""
    controller = ConcurrencyController()
    result = controller.terminate("not-exist")
    assert result is None


def test_controller_terminate_all() -> None:
    """terminate_all 应终止所有未终态的子 Agent。"""
    controller = ConcurrencyController()
    controller.submit(_make_subagent("sub-001"))
    controller.submit(_make_subagent("sub-002"))

    results = controller.terminate_all("批量取消")

    assert len(results) == 2
    assert all(r.status is SubAgentStatus.TERMINATED for r in results)


# ============================================================
# 资源释放测试
# ============================================================


@pytest.mark.asyncio
async def test_controller_release_all() -> None:
    """release_all 应释放所有子 Agent 资源。"""
    controller = ConcurrencyController()
    sub1 = _make_subagent("sub-001")
    sub2 = _make_subagent("sub-002")
    controller.submit(sub1)
    controller.submit(sub2)

    await controller.run_all()
    controller.release_all()

    assert controller.get_subagent("sub-001") is None
    assert controller.get_subagent("sub-002") is None
    assert len(controller.list_subagents()) == 0


# ============================================================
# 统计摘要测试
# ============================================================


@pytest.mark.asyncio
async def test_controller_summary() -> None:
    """summary 应返回正确的统计信息。"""
    controller = ConcurrencyController(max_concurrent=2)
    controller.submit(_make_subagent("sub-001"))
    controller.submit(_make_subagent("sub-002"))

    # 执行前
    summary = controller.summary()
    assert summary["total"] == 2
    assert summary["max_concurrent"] == 2
    assert summary["pending"] == 2
    assert summary["running"] == 0
    assert summary["terminal"] == 0

    await controller.run_all()

    # 执行后
    summary = controller.summary()
    assert summary["total"] == 2
    assert summary["terminal"] == 2
    assert summary["status_counts"].get("completed", 0) == 2
