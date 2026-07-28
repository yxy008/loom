"""完成前策略门测试用例。

覆盖 src/observability/completion_gate.py 的主要功能：
- CompletionDecision 数据结构与序列化
- CompletionGate 同步检查（check）
- CompletionGate 异步检查（check_async）
- 全部通过 / 部分失败 / 全部失败
- 空契约处理（默认拒绝 / 允许通过）
- must_pass / must_pass_async（未通过抛 CompletionDeniedError）
- 统计信息（check_count / pass_count / fail_count / last_decision）
- reset_stats
"""

from __future__ import annotations

import asyncio

import pytest

from src.contract.types import AcceptanceCriteria, Budget, TaskContract
from src.observability.completion_gate import (
    CompletionDecision,
    CompletionDeniedError,
    CompletionGate,
)
from src.observability.verifier import (
    AcceptanceVerifierImpl,
    VerificationResult,
    VerifierRegistry,
)


# ============================================================
# 测试辅助
# ============================================================


def _make_criteria(
    description: str = "测试标准",
    verifier: str = "manual",
) -> AcceptanceCriteria:
    """构造测试用验收标准。"""
    return AcceptanceCriteria(description=description, verifier=verifier)


def _make_contract(
    *criteria: AcceptanceCriteria,
    contract_id: str = "c-test",
) -> TaskContract:
    """构造测试用契约。"""
    return TaskContract(
        contract_id=contract_id,
        intent="测试任务",
        acceptance_criteria=list(criteria),
        budget=Budget(max_steps=10, max_time_seconds=60.0),
    )


class _MockVerifier:
    """可编程的 mock CriteriaVerifier，按描述决定是否通过。"""

    def __init__(
        self,
        pass_descriptions: set[str] | None = None,
        default_passed: bool = False,
    ) -> None:
        """初始化。

        Args:
            pass_descriptions: 通过的描述集合；None 时用 default_passed。
            default_passed: 默认通过状态。
        """
        self._pass_descs = pass_descriptions
        self._default_passed = default_passed

    async def verify(self, criteria: AcceptanceCriteria) -> VerificationResult:
        if self._pass_descs is not None:
            passed = criteria.description in self._pass_descs
        else:
            passed = self._default_passed
        return VerificationResult(
            criteria_description=criteria.description,
            verifier=criteria.verifier,
            passed=passed,
            evidence="通过" if passed else "未通过",
            failure_reason=None if passed else "未通过",
            duration_seconds=0.01,
        )


def _make_gate(
    pass_descriptions: set[str] | None = None,
    default_passed: bool = False,
    *,
    allow_empty: bool = False,
) -> tuple[CompletionGate, VerifierRegistry]:
    """构造带 mock 验收器的 CompletionGate。"""
    registry = VerifierRegistry()
    registry.register("manual", _MockVerifier(pass_descriptions, default_passed))
    gate = CompletionGate(
        AcceptanceVerifierImpl(registry),
        allow_empty_contract=allow_empty,
    )
    return gate, registry


# ============================================================
# CompletionDecision 数据结构
# ============================================================


def test_decision_defaults() -> None:
    """默认值应为 approved=False，无失败标准。"""
    decision = CompletionDecision(approved=False)
    assert decision.approved is False
    assert decision.reason == ""
    assert decision.failed_criteria == []
    assert decision.results == {}
    assert decision.total_criteria == 0
    assert decision.passed_count == 0


def test_decision_to_dict_contains_all_fields() -> None:
    """to_dict 应包含所有字段。"""
    decision = CompletionDecision(
        approved=True,
        reason="所有标准通过",
        contract_id="c-001",
        total_criteria=2,
        passed_count=2,
        failed_criteria=[],
        checked_at="2026-07-04T00:00:00+00:00",
        duration_seconds=1.5,
    )
    data = decision.to_dict()
    assert data["approved"] is True
    assert data["reason"] == "所有标准通过"
    assert data["contract_id"] == "c-001"
    assert data["total_criteria"] == 2
    assert data["passed_count"] == 2
    assert data["failed_criteria"] == []
    assert data["checked_at"] == "2026-07-04T00:00:00+00:00"
    assert data["duration_seconds"] == 1.5


def test_decision_is_full_pass() -> None:
    """is_full_pass 应反映所有标准通过。"""
    full = CompletionDecision(
        approved=True, total_criteria=2, passed_count=2
    )
    assert full.is_full_pass is True

    partial = CompletionDecision(
        approved=False, total_criteria=2, passed_count=1
    )
    assert partial.is_full_pass is False

    empty = CompletionDecision(approved=False, total_criteria=0, passed_count=0)
    assert empty.is_full_pass is False


def test_decision_is_empty_contract() -> None:
    """is_empty_contract 应反映空契约。"""
    empty = CompletionDecision(approved=False, total_criteria=0)
    assert empty.is_empty_contract is True

    non_empty = CompletionDecision(approved=False, total_criteria=1)
    assert non_empty.is_empty_contract is False


# ============================================================
# CompletionGate 同步检查
# ============================================================


def test_check_all_pass() -> None:
    """所有标准通过时应批准完成。"""
    gate, _ = _make_gate(pass_descriptions={"a", "b"})
    c1 = _make_criteria("a")
    c2 = _make_criteria("b")
    contract = _make_contract(c1, c2)

    decision = gate.check(contract)

    assert decision.approved is True
    assert decision.total_criteria == 2
    assert decision.passed_count == 2
    assert decision.failed_criteria == []
    assert decision.is_full_pass is True
    assert decision.contract_id == "c-test"
    # 验收器应已更新契约的 passed
    assert c1.passed is True
    assert c2.passed is True
    assert contract.is_complete is True


def test_check_partial_fail() -> None:
    """部分标准未通过时应拒绝完成。"""
    gate, _ = _make_gate(pass_descriptions={"a"})
    c1 = _make_criteria("a")
    c2 = _make_criteria("b")  # 未在 pass_descriptions 中，未通过
    contract = _make_contract(c1, c2)

    decision = gate.check(contract)

    assert decision.approved is False
    assert decision.passed_count == 1
    assert "b" in decision.failed_criteria
    assert decision.is_full_pass is False
    assert c1.passed is True
    assert c2.passed is False
    assert contract.is_complete is False


def test_check_all_fail() -> None:
    """所有标准未通过时应拒绝完成。"""
    gate, _ = _make_gate(default_passed=False)
    c1 = _make_criteria("a")
    c2 = _make_criteria("b")
    contract = _make_contract(c1, c2)

    decision = gate.check(contract)

    assert decision.approved is False
    assert decision.passed_count == 0
    assert len(decision.failed_criteria) == 2
    assert "a" in decision.failed_criteria
    assert "b" in decision.failed_criteria


def test_check_empty_contract_default_deny() -> None:
    """空契约默认应拒绝完成。"""
    gate, _ = _make_gate(allow_empty=False)
    contract = _make_contract()

    decision = gate.check(contract)

    assert decision.approved is False
    assert decision.is_empty_contract is True
    assert "拒绝" in decision.reason


def test_check_empty_contract_allow() -> None:
    """配置 allow_empty_contract=True 时空契约应通过。"""
    gate, _ = _make_gate(allow_empty=True)
    contract = _make_contract()

    decision = gate.check(contract)

    assert decision.approved is True
    assert decision.is_empty_contract is True
    assert "允许" in decision.reason


def test_check_records_results() -> None:
    """决策应包含所有验收标准的核对结果。"""
    gate, _ = _make_gate(pass_descriptions={"a"})
    c1 = _make_criteria("a")
    c2 = _make_criteria("b")
    contract = _make_contract(c1, c2)

    decision = gate.check(contract)

    assert len(decision.results) == 2
    assert "a" in decision.results
    assert "b" in decision.results
    assert decision.results["a"].passed is True
    assert decision.results["b"].passed is False


# ============================================================
# CompletionGate 异步检查
# ============================================================


@pytest.mark.asyncio
async def test_check_async_all_pass() -> None:
    """异步检查：所有标准通过时应批准完成。"""
    gate, _ = _make_gate(pass_descriptions={"a", "b"})
    c1 = _make_criteria("a")
    c2 = _make_criteria("b")
    contract = _make_contract(c1, c2)

    decision = await gate.check_async(contract)

    assert decision.approved is True
    assert decision.passed_count == 2
    assert c1.passed is True
    assert c2.passed is True


@pytest.mark.asyncio
async def test_check_async_partial_fail() -> None:
    """异步检查：部分标准未通过时应拒绝完成。"""
    gate, _ = _make_gate(pass_descriptions={"a"})
    c1 = _make_criteria("a")
    c2 = _make_criteria("b")
    contract = _make_contract(c1, c2)

    decision = await gate.check_async(contract)

    assert decision.approved is False
    assert "b" in decision.failed_criteria


@pytest.mark.asyncio
async def test_check_async_empty_contract_default_deny() -> None:
    """异步检查：空契约默认应拒绝完成。"""
    gate, _ = _make_gate(allow_empty=False)
    contract = _make_contract()

    decision = await gate.check_async(contract)

    assert decision.approved is False


@pytest.mark.asyncio
async def test_check_async_empty_contract_allow() -> None:
    """异步检查：allow_empty=True 时空契约应通过。"""
    gate, _ = _make_gate(allow_empty=True)
    contract = _make_contract()

    decision = await gate.check_async(contract)

    assert decision.approved is True


# ============================================================
# must_pass / must_pass_async
# ============================================================


def test_must_pass_raises_when_not_approved() -> None:
    """未通过时 must_pass 应抛 CompletionDeniedError。"""
    gate, _ = _make_gate(default_passed=False)
    c1 = _make_criteria("a")
    contract = _make_contract(c1)

    with pytest.raises(CompletionDeniedError) as exc_info:
        gate.must_pass(contract)

    decision = exc_info.value.decision
    assert decision.approved is False
    assert "a" in decision.failed_criteria
    # 异常信息含失败原因
    assert "a" in str(exc_info.value)


def test_must_pass_no_raise_when_approved() -> None:
    """通过时 must_pass 不抛异常。"""
    gate, _ = _make_gate(pass_descriptions={"a"})
    c1 = _make_criteria("a")
    contract = _make_contract(c1)

    # 不抛异常即视为通过
    gate.must_pass(contract)


@pytest.mark.asyncio
async def test_must_pass_async_raises_when_not_approved() -> None:
    """异步版本：未通过时 must_pass_async 应抛异常。"""
    gate, _ = _make_gate(default_passed=False)
    c1 = _make_criteria("a")
    contract = _make_contract(c1)

    with pytest.raises(CompletionDeniedError):
        await gate.must_pass_async(contract)


@pytest.mark.asyncio
async def test_must_pass_async_no_raise_when_approved() -> None:
    """异步版本：通过时 must_pass_async 不抛异常。"""
    gate, _ = _make_gate(pass_descriptions={"a"})
    c1 = _make_criteria("a")
    contract = _make_contract(c1)

    await gate.must_pass_async(contract)


def test_completion_denied_error_carries_decision() -> None:
    """CompletionDeniedError 应携带决策对象。"""
    gate, _ = _make_gate(default_passed=False)
    c1 = _make_criteria("a")
    contract = _make_contract(c1)

    try:
        gate.must_pass(contract)
        assert False, "应抛异常"
    except CompletionDeniedError as error:
        assert isinstance(error.decision, CompletionDecision)
        assert error.decision.approved is False


# ============================================================
# 统计信息
# ============================================================


def test_stats_initial_zero() -> None:
    """初始统计应为 0。"""
    gate, _ = _make_gate()
    assert gate.check_count == 0
    assert gate.pass_count == 0
    assert gate.fail_count == 0
    assert gate.last_decision is None


def test_stats_increment_on_check() -> None:
    """check 应递增 check_count 与 pass/fail_count。"""
    gate, _ = _make_gate(pass_descriptions={"a"})
    c1 = _make_criteria("a")
    contract_pass = _make_contract(c1)

    gate.check(contract_pass)
    assert gate.check_count == 1
    assert gate.pass_count == 1
    assert gate.fail_count == 0

    # 第二次：未通过
    c2 = _make_criteria("b")
    contract_fail = _make_contract(c2)
    gate.check(contract_fail)
    assert gate.check_count == 2
    assert gate.pass_count == 1
    assert gate.fail_count == 1


def test_last_decision_updated() -> None:
    """last_decision 应反映最近一次检查。"""
    gate, _ = _make_gate(default_passed=False)
    c1 = _make_criteria("a")
    contract = _make_contract(c1)

    decision = gate.check(contract)
    assert gate.last_decision is decision


def test_reset_stats() -> None:
    """reset_stats 应清零计数，不影响 last_decision。"""
    gate, _ = _make_gate(default_passed=False)
    c1 = _make_criteria("a")
    contract = _make_contract(c1)
    gate.check(contract)

    gate.reset_stats()
    assert gate.check_count == 0
    assert gate.pass_count == 0
    assert gate.fail_count == 0
    # last_decision 保留
    assert gate.last_decision is not None


# ============================================================
# 属性与配置
# ============================================================


def test_verifier_property_returns_internal() -> None:
    """verifier 属性应返回内部 AcceptanceVerifierImpl。"""
    gate, _ = _make_gate()
    assert isinstance(gate.verifier, AcceptanceVerifierImpl)


def test_allow_empty_contract_property() -> None:
    """allow_empty_contract 属性应反映配置。"""
    gate_deny, _ = _make_gate(allow_empty=False)
    assert gate_deny.allow_empty_contract is False

    gate_allow, _ = _make_gate(allow_empty=True)
    assert gate_allow.allow_empty_contract is True


# ============================================================
# 端到端：与真实 verifier 类型协作
# ============================================================


@pytest.mark.asyncio
async def test_e2e_with_manual_verifier() -> None:
    """端到端：与 ManualVerifier 协作。"""
    from src.observability.verifier import ManualVerifier

    registry = VerifierRegistry()
    manual = ManualVerifier()
    registry.register("manual", manual)
    gate = CompletionGate(AcceptanceVerifierImpl(registry))

    c1 = _make_criteria("人工确认1", verifier="manual")
    c2 = _make_criteria("人工确认2", verifier="manual")
    contract = _make_contract(c1, c2)

    # 未确认 → 拒绝
    decision = gate.check(contract)
    assert decision.approved is False

    # 确认一条 → 仍拒绝
    manual.mark_passed("人工确认1")
    decision = gate.check(contract)
    assert decision.approved is False
    assert "人工确认2" in decision.failed_criteria

    # 全部确认 → 通过
    manual.mark_passed("人工确认2")
    decision = await gate.check_async(contract)
    assert decision.approved is True


# ============================================================
# 错误处理
# ============================================================


def test_check_handles_verifier_exception() -> None:
    """验收器抛异常时应转为未通过。"""
    class _RaisingVerifier:
        async def verify(self, criteria: AcceptanceCriteria) -> VerificationResult:
            raise RuntimeError("验收器异常")

    registry = VerifierRegistry()
    registry.register("manual", _RaisingVerifier())
    gate = CompletionGate(AcceptanceVerifierImpl(registry))

    c1 = _make_criteria("a")
    contract = _make_contract(c1)

    decision = gate.check(contract)
    assert decision.approved is False
    assert "a" in decision.failed_criteria
