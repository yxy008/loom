"""Plan 模式测试用例。

覆盖 src/agent/plan_mode.py 的主要功能：
- PlanStatus 枚举 5 个值
- PlanStep dataclass 字段
- Plan.to_prompt：含任务/状态/步骤；REJECTED 时含拒绝原因
- Plan.is_ready：APPROVED/EXECUTING 返回 True；其他返回 False
- PlanManager：enable/disable/is_enabled；set_plan 后状态为 PROPOSED；
  approve 成功/失败；reject；needs_plan；mark_executing；clear
"""

from __future__ import annotations

import pytest

from src.agent.plan_mode import Plan, PlanManager, PlanStatus, PlanStep


# ============================================================
# PlanStatus 枚举测试
# ============================================================


def test_plan_status_has_five_values() -> None:
    """PlanStatus 应包含 5 个状态。"""
    assert len(PlanStatus) == 5


def test_plan_status_values() -> None:
    """PlanStatus 各成员值应符合设计。"""
    assert PlanStatus.DRAFT.value == "draft"
    assert PlanStatus.PROPOSED.value == "proposed"
    assert PlanStatus.APPROVED.value == "approved"
    assert PlanStatus.REJECTED.value == "rejected"
    assert PlanStatus.EXECUTING.value == "executing"


# ============================================================
# PlanStep 测试
# ============================================================


def test_plan_step_fields() -> None:
    """PlanStep 应含 step / action / tool / expected 字段。"""
    step = PlanStep(step=1, action="读取文件", tool="file_read", expected="文件内容")

    assert step.step == 1
    assert step.action == "读取文件"
    assert step.tool == "file_read"
    assert step.expected == "文件内容"


# ============================================================
# Plan.to_prompt 测试
# ============================================================


def _make_plan(
    status: PlanStatus = PlanStatus.DRAFT,
    rejection_reason: str | None = None,
) -> Plan:
    """构造测试用 Plan。"""
    return Plan(
        task="实现登录功能",
        steps=[
            PlanStep(step=1, action="读取配置", tool="file_read", expected="配置内容"),
            PlanStep(step=2, action="编写代码", tool="file_edit", expected="代码写入"),
        ],
        status=status,
        rejection_reason=rejection_reason,
    )


def test_to_prompt_contains_task() -> None:
    """to_prompt 应包含任务描述。"""
    plan = _make_plan()
    prompt = plan.to_prompt()

    assert "任务：实现登录功能" in prompt


def test_to_prompt_contains_status() -> None:
    """to_prompt 应包含状态。"""
    plan = _make_plan(status=PlanStatus.PROPOSED)
    prompt = plan.to_prompt()

    assert "状态：proposed" in prompt


def test_to_prompt_contains_steps() -> None:
    """to_prompt 应包含步骤列表。"""
    plan = _make_plan()
    prompt = plan.to_prompt()

    assert "步骤：" in prompt
    assert "1. [file_read] 读取配置 -> 预期：配置内容" in prompt
    assert "2. [file_edit] 编写代码 -> 预期：代码写入" in prompt


def test_to_prompt_omits_rejection_reason_when_none() -> None:
    """无拒绝原因时 to_prompt 不应包含拒绝原因行。"""
    plan = _make_plan()
    prompt = plan.to_prompt()

    assert "拒绝原因" not in prompt


def test_to_prompt_contains_rejection_reason_when_rejected() -> None:
    """REJECTED 时 to_prompt 应包含拒绝原因。"""
    plan = _make_plan(
        status=PlanStatus.REJECTED, rejection_reason="步骤不清晰"
    )
    prompt = plan.to_prompt()

    assert "拒绝原因：步骤不清晰" in prompt


# ============================================================
# Plan.is_ready 测试
# ============================================================


def test_is_ready_false_for_draft() -> None:
    """DRAFT 状态 is_ready 应为 False。"""
    assert _make_plan(status=PlanStatus.DRAFT).is_ready() is False


def test_is_ready_false_for_proposed() -> None:
    """PROPOSED 状态 is_ready 应为 False。"""
    assert _make_plan(status=PlanStatus.PROPOSED).is_ready() is False


def test_is_ready_true_for_approved() -> None:
    """APPROVED 状态 is_ready 应为 True。"""
    assert _make_plan(status=PlanStatus.APPROVED).is_ready() is True


def test_is_ready_true_for_executing() -> None:
    """EXECUTING 状态 is_ready 应为 True。"""
    assert _make_plan(status=PlanStatus.EXECUTING).is_ready() is True


def test_is_ready_false_for_rejected() -> None:
    """REJECTED 状态 is_ready 应为 False。"""
    assert _make_plan(status=PlanStatus.REJECTED).is_ready() is False


# ============================================================
# PlanManager enable/disable/is_enabled 测试
# ============================================================


def test_manager_disabled_by_default() -> None:
    """PlanManager 默认未启用。"""
    manager = PlanManager()
    assert manager.is_enabled() is False


def test_manager_enable() -> None:
    """enable 后应启用。"""
    manager = PlanManager()
    manager.enable()
    assert manager.is_enabled() is True


def test_manager_disable() -> None:
    """disable 后应禁用。"""
    manager = PlanManager()
    manager.enable()
    manager.disable()
    assert manager.is_enabled() is False


def test_manager_disable_keeps_existing_plan() -> None:
    """disable 不应清除已有计划。"""
    manager = PlanManager()
    manager.enable()
    manager.set_plan(_make_plan())
    manager.disable()

    assert manager.get_plan() is not None


# ============================================================
# PlanManager set_plan / get_plan 测试
# ============================================================


def test_set_plan_sets_status_to_proposed() -> None:
    """set_plan 后计划状态应为 PROPOSED。"""
    manager = PlanManager()
    plan = _make_plan(status=PlanStatus.DRAFT)

    manager.set_plan(plan)

    assert plan.status is PlanStatus.PROPOSED
    assert manager.get_plan() is plan


def test_get_plan_returns_none_when_no_plan() -> None:
    """无计划时 get_plan 应返回 None。"""
    manager = PlanManager()
    assert manager.get_plan() is None


# ============================================================
# PlanManager approve 测试
# ============================================================


def test_approve_succeeds_when_proposed() -> None:
    """PROPOSED 状态下 approve 应成功并转为 APPROVED。"""
    manager = PlanManager()
    manager.set_plan(_make_plan())

    result = manager.approve()

    assert result is True
    assert manager.get_plan().status is PlanStatus.APPROVED
    assert manager.get_plan().rejection_reason is None


def test_approve_fails_when_no_plan() -> None:
    """无计划时 approve 应返回 False。"""
    manager = PlanManager()

    assert manager.approve() is False


def test_approve_fails_when_not_proposed() -> None:
    """非 PROPOSED 状态下 approve 应返回 False。"""
    manager = PlanManager()
    manager.set_plan(_make_plan())
    manager.approve()  # 已转为 APPROVED

    # 再次 approve 应失败
    assert manager.approve() is False


# ============================================================
# PlanManager reject 测试
# ============================================================


def test_reject_sets_status_and_reason() -> None:
    """reject 应将状态设为 REJECTED 并记录原因。"""
    manager = PlanManager()
    manager.set_plan(_make_plan())

    manager.reject("步骤过于简略")

    plan = manager.get_plan()
    assert plan.status is PlanStatus.REJECTED
    assert plan.rejection_reason == "步骤过于简略"


def test_reject_no_op_when_no_plan() -> None:
    """无计划时 reject 不应抛异常。"""
    manager = PlanManager()
    manager.reject("理由")  # 不应抛异常


# ============================================================
# PlanManager needs_plan 测试
# ============================================================


def test_needs_plan_false_when_disabled() -> None:
    """未启用时 needs_plan 应返回 False。"""
    manager = PlanManager()
    assert manager.needs_plan() is False


def test_needs_plan_true_when_enabled_no_plan() -> None:
    """启用且无计划时 needs_plan 应返回 True。"""
    manager = PlanManager()
    manager.enable()

    assert manager.needs_plan() is True


def test_needs_plan_true_when_plan_proposed() -> None:
    """启用且有 PROPOSED 计划时 needs_plan 应返回 True（尚未批准）。"""
    manager = PlanManager()
    manager.enable()
    manager.set_plan(_make_plan())

    assert manager.needs_plan() is True


def test_needs_plan_false_when_plan_approved() -> None:
    """启用且有 APPROVED 计划时 needs_plan 应返回 False。"""
    manager = PlanManager()
    manager.enable()
    manager.set_plan(_make_plan())
    manager.approve()

    assert manager.needs_plan() is False


def test_needs_plan_true_when_plan_rejected() -> None:
    """启用且有 REJECTED 计划时 needs_plan 应返回 True（需重新制定）。"""
    manager = PlanManager()
    manager.enable()
    manager.set_plan(_make_plan())
    manager.reject("不合格")

    assert manager.needs_plan() is True


# ============================================================
# PlanManager mark_executing 测试
# ============================================================


def test_mark_executing_transitions_approved_to_executing() -> None:
    """mark_executing 应将 APPROVED 转为 EXECUTING。"""
    manager = PlanManager()
    manager.set_plan(_make_plan())
    manager.approve()

    manager.mark_executing()

    assert manager.get_plan().status is PlanStatus.EXECUTING


def test_mark_executing_no_op_when_not_approved() -> None:
    """非 APPROVED 状态时 mark_executing 不应改变状态。"""
    manager = PlanManager()
    manager.set_plan(_make_plan())  # PROPOSED

    manager.mark_executing()

    assert manager.get_plan().status is PlanStatus.PROPOSED


def test_mark_executing_no_op_when_no_plan() -> None:
    """无计划时 mark_executing 不应抛异常。"""
    manager = PlanManager()
    manager.mark_executing()  # 不应抛异常


def test_mark_executing_keeps_executing_status() -> None:
    """已 EXECUTING 时 mark_executing 应保持 EXECUTING。"""
    manager = PlanManager()
    manager.set_plan(_make_plan())
    manager.approve()
    manager.mark_executing()

    manager.mark_executing()  # 再次调用

    assert manager.get_plan().status is PlanStatus.EXECUTING


# ============================================================
# PlanManager clear 测试
# ============================================================


def test_clear_removes_plan() -> None:
    """clear 应清除当前计划。"""
    manager = PlanManager()
    manager.enable()
    manager.set_plan(_make_plan())

    manager.clear()

    assert manager.get_plan() is None


def test_clear_makes_needs_plan_true_when_enabled() -> None:
    """启用状态下 clear 后 needs_plan 应返回 True。"""
    manager = PlanManager()
    manager.enable()
    manager.set_plan(_make_plan())
    manager.approve()

    manager.clear()

    assert manager.needs_plan() is True


def test_clear_no_op_when_no_plan() -> None:
    """无计划时 clear 不应抛异常。"""
    manager = PlanManager()
    manager.clear()  # 不应抛异常
