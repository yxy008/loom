"""TaskContract 数据结构测试用例。

覆盖 src/contract/types.py：
- AcceptanceCriteria 默认值与状态变更
- Budget 预算检查（步数/时间/token/no-progress）
- EscalationPolicy 策略值校验
- TaskContract 完成判定、子任务标识、摘要
"""

from __future__ import annotations

import pytest

from src.contract.types import (
    AcceptanceCriteria,
    Budget,
    EscalationPolicy,
    TaskContract,
)


# ============================================================
# AcceptanceCriteria 测试
# ============================================================


def test_acceptance_criteria_defaults() -> None:
    """AcceptanceCriteria 默认 verifier 应为 manual，passed 为 False。"""
    criteria = AcceptanceCriteria(description="所有测试通过")
    assert criteria.description == "所有测试通过"
    assert criteria.verifier == "manual"
    assert criteria.passed is False
    assert criteria.evidence is None


def test_acceptance_criteria_custom_verifier() -> None:
    """应支持指定 verifier 类型。"""
    criteria = AcceptanceCriteria(
        description="无回归测试失败", verifier="test"
    )
    assert criteria.verifier == "test"


def test_acceptance_criteria_mark_passed_records_evidence() -> None:
    """mark_passed 应更新 passed 并记录证据。"""
    criteria = AcceptanceCriteria(description="测试通过")
    criteria.mark_passed(evidence="pytest exit_code=0")
    assert criteria.passed is True
    assert criteria.evidence == "pytest exit_code=0"


def test_acceptance_criteria_mark_passed_without_evidence() -> None:
    """mark_passed 不传证据时不覆盖已有证据。"""
    criteria = AcceptanceCriteria(description="测试通过", evidence="旧证据")
    criteria.mark_passed()
    assert criteria.passed is True
    assert criteria.evidence == "旧证据"


def test_acceptance_criteria_mark_failed_records_reason() -> None:
    """mark_failed 应清除 passed 并记录原因。"""
    criteria = AcceptanceCriteria(description="测试通过", verifier="test")
    criteria.mark_passed(evidence="ok")
    criteria.mark_failed(reason="2 tests failed")
    assert criteria.passed is False
    assert criteria.evidence == "2 tests failed"


# ============================================================
# Budget 测试
# ============================================================


def test_budget_defaults() -> None:
    """Budget 应提供合理的默认上限。"""
    budget = Budget()
    assert budget.max_steps == 100
    assert budget.max_time_seconds == 1200.0
    assert budget.max_cost_tokens == 200_000
    assert budget.max_no_progress_steps == 8
    assert budget.max_premature_stops == 10


def test_budget_check_exhausted_not_exhausted() -> None:
    """所有指标在阈值内时不应判为耗尽。"""
    budget = Budget()
    exhausted, reason = budget.check_exhausted(
        steps_used=5,
        time_used=100.0,
        tokens_used=1000,
        no_progress_steps=1,
    )
    assert exhausted is False
    assert reason == ""


def test_budget_check_exhausted_by_steps() -> None:
    """步数达到上限应判为耗尽。"""
    budget = Budget(max_steps=10)
    exhausted, reason = budget.check_exhausted(
        steps_used=10,
        time_used=1.0,
        tokens_used=0,
        no_progress_steps=0,
    )
    assert exhausted is True
    assert "步数预算耗尽" in reason
    assert "10/10" in reason


def test_budget_check_exhausted_by_time() -> None:
    """时间达到上限应判为耗尽。"""
    budget = Budget(max_time_seconds=60.0)
    exhausted, reason = budget.check_exhausted(
        steps_used=1,
        time_used=60.0,
        tokens_used=0,
        no_progress_steps=0,
    )
    assert exhausted is True
    assert "时间预算耗尽" in reason


def test_budget_check_exhausted_by_tokens() -> None:
    """token 达到上限应判为耗尽。"""
    budget = Budget(max_cost_tokens=5000)
    exhausted, reason = budget.check_exhausted(
        steps_used=1,
        time_used=1.0,
        tokens_used=5000,
        no_progress_steps=0,
    )
    assert exhausted is True
    assert "token 预算耗尽" in reason


def test_budget_check_exhausted_by_no_progress() -> None:
    """无进展步数超限应判为耗尽。"""
    budget = Budget(max_no_progress_steps=3)
    exhausted, reason = budget.check_exhausted(
        steps_used=1,
        time_used=1.0,
        tokens_used=0,
        no_progress_steps=3,
    )
    assert exhausted is True
    assert "无进展步数超限" in reason


# ============================================================
# EscalationPolicy 测试
# ============================================================


def test_escalation_policy_defaults() -> None:
    """EscalationPolicy 应提供合理的默认策略。"""
    policy = EscalationPolicy()
    assert policy.on_budget_exhausted == "fail"
    assert policy.on_no_progress == "replan"
    assert policy.on_tool_failure == "retry"
    assert policy.max_tool_retries == 2


def test_escalation_policy_accepts_valid_values() -> None:
    """应接受所有合法策略值。"""
    policy = EscalationPolicy(
        on_budget_exhausted="escalate",
        on_no_progress="fail",
        on_tool_failure="escalate",
        max_tool_retries=5,
    )
    assert policy.on_budget_exhausted == "escalate"
    assert policy.on_no_progress == "fail"
    assert policy.on_tool_failure == "escalate"
    assert policy.max_tool_retries == 5


def test_escalation_policy_rejects_invalid_budget_strategy() -> None:
    """on_budget_exhausted 非法值应抛 ValueError。"""
    with pytest.raises(ValueError, match="on_budget_exhausted"):
        EscalationPolicy(on_budget_exhausted="retry")


def test_escalation_policy_rejects_invalid_no_progress_strategy() -> None:
    """on_no_progress 非法值应抛 ValueError。"""
    with pytest.raises(ValueError, match="on_no_progress"):
        EscalationPolicy(on_no_progress="wait")


def test_escalation_policy_rejects_invalid_tool_strategy() -> None:
    """on_tool_failure 非法值应抛 ValueError。"""
    with pytest.raises(ValueError, match="on_tool_failure"):
        EscalationPolicy(on_tool_failure="ignore")


def test_escalation_policy_rejects_negative_retries() -> None:
    """max_tool_retries 为负应抛 ValueError。"""
    with pytest.raises(ValueError, match="max_tool_retries"):
        EscalationPolicy(max_tool_retries=-1)


# ============================================================
# TaskContract 测试
# ============================================================


def test_task_contract_defaults() -> None:
    """TaskContract 应自动填充 created_at，默认非子任务。"""
    contract = TaskContract(
        contract_id="c1",
        intent="修测试",
    )
    assert contract.contract_id == "c1"
    assert contract.intent == "修测试"
    assert contract.scope == []
    assert contract.acceptance_criteria == []
    assert contract.created_at != ""  # 应自动填充
    assert contract.parent_contract_id is None
    assert contract.is_subtask is False


def test_task_contract_is_complete_false_without_criteria() -> None:
    """无验收标准的契约不应判为完成（避免空契约误判）。"""
    contract = TaskContract(contract_id="c1", intent="任务")
    assert contract.is_complete is False


def test_task_contract_is_complete_false_with_unpassed_criteria() -> None:
    """有未通过的验收标准时不应判为完成。"""
    contract = TaskContract(
        contract_id="c1",
        intent="任务",
        acceptance_criteria=[
            AcceptanceCriteria(description="条件1"),
            AcceptanceCriteria(description="条件2"),
        ],
    )
    assert contract.is_complete is False


def test_task_contract_is_complete_true_when_all_passed() -> None:
    """所有验收标准通过才判为完成。"""
    contract = TaskContract(
        contract_id="c1",
        intent="任务",
        acceptance_criteria=[
            AcceptanceCriteria(description="条件1"),
            AcceptanceCriteria(description="条件2"),
        ],
    )
    for criteria in contract.acceptance_criteria:
        criteria.mark_passed()
    assert contract.is_complete is True


def test_task_contract_is_complete_false_when_partial_passed() -> None:
    """部分通过仍判为未完成（完成由证据决定，不允许部分完成）。"""
    contract = TaskContract(
        contract_id="c1",
        intent="任务",
        acceptance_criteria=[
            AcceptanceCriteria(description="条件1"),
            AcceptanceCriteria(description="条件2"),
        ],
    )
    contract.acceptance_criteria[0].mark_passed()
    assert contract.is_complete is False


def test_task_contract_is_subtask_true_with_parent() -> None:
    """设置 parent_contract_id 后应识别为子任务。"""
    contract = TaskContract(
        contract_id="c1",
        intent="子任务",
        parent_contract_id="parent_c0",
    )
    assert contract.is_subtask is True
    assert contract.parent_contract_id == "parent_c0"


def test_task_contract_add_criteria() -> None:
    """add_criteria 应追加验收标准。"""
    contract = TaskContract(contract_id="c1", intent="任务")
    contract.add_criteria(AcceptanceCriteria(description="新条件"))
    assert len(contract.acceptance_criteria) == 1
    assert contract.acceptance_criteria[0].description == "新条件"


def test_task_contract_summary_contains_key_fields() -> None:
    """summary 应包含契约关键字段，便于日志与事件流。"""
    contract = TaskContract(
        contract_id="c1",
        intent="修测试",
        scope=["src/model/"],
        acceptance_criteria=[
            AcceptanceCriteria(description="条件1"),
            AcceptanceCriteria(description="条件2"),
        ],
    )
    contract.acceptance_criteria[0].mark_passed()
    summary = contract.summary()

    assert summary["contract_id"] == "c1"
    assert summary["intent"] == "修测试"
    assert summary["scope"] == ["src/model/"]
    assert summary["criteria_count"] == 2
    assert summary["passed_count"] == 1
    assert summary["is_complete"] is False
    assert summary["is_subtask"] is False
    assert isinstance(summary["budget"], dict)
    assert summary["budget"]["max_steps"] == 100


def test_task_contract_preserves_custom_budget_and_escalation() -> None:
    """应保留自定义 Budget 与 EscalationPolicy。"""
    budget = Budget(max_steps=5, max_time_seconds=60.0)
    escalation = EscalationPolicy(on_no_progress="fail")
    contract = TaskContract(
        contract_id="c1",
        intent="任务",
        budget=budget,
        escalation=escalation,
    )
    assert contract.budget.max_steps == 5
    assert contract.budget.max_time_seconds == 60.0
    assert contract.escalation.on_no_progress == "fail"
