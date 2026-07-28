"""Plan 模式：模型先制定计划，用户确认后再执行。

对应 Claude Code 的 Plan 模式：复杂任务时模型先制定详细计划，
用户确认后再开始执行。避免模型在复杂任务中盲目操作。

设计依据：
- 抽取靠模型，治理靠代码：计划状态由代码管理，不依赖模型自觉
- 状态机约束：计划状态严格按 DRAFT -> PROPOSED -> APPROVED/REJECTED -> EXECUTING 转移
- 用户确认门：PROPOSED 状态下必须等待用户确认，模型不能自行推进

状态语义：
- DRAFT:     草稿中，模型正在制定计划
- PROPOSED:  已提出，等待用户确认
- APPROVED:  已批准，可以执行
- REJECTED:  已拒绝，需要重新制定
- EXECUTING: 执行中（已开始按计划执行）
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class PlanStatus(Enum):
    """计划状态。"""

    DRAFT = "draft"          # 草稿中
    PROPOSED = "proposed"    # 已提出，等待用户确认
    APPROVED = "approved"    # 已批准
    REJECTED = "rejected"    # 已拒绝
    EXECUTING = "executing"  # 执行中


@dataclass
class PlanStep:
    """计划步骤。

    属性说明：
    - step: 步骤号（从 1 开始）
    - action: 动作描述
    - tool: 使用的工具
    - expected: 预期结果
    """

    step: int               # 步骤号
    action: str             # 动作描述
    tool: str               # 使用的工具
    expected: str           # 预期结果


@dataclass
class Plan:
    """执行计划。

    属性说明：
    - task: 任务描述
    - steps: 步骤列表
    - status: 计划状态
    - rejection_reason: 拒绝原因（REJECTED 时填写）
    """

    task: str                                   # 任务描述
    steps: list[PlanStep]                       # 步骤列表
    status: PlanStatus = PlanStatus.DRAFT
    rejection_reason: str | None = None

    def to_prompt(self) -> str:
        """转为 prompt 文本。

        把计划内容格式化为可读文本，供注入到模型提示或展示给用户。

        Returns:
            计划文本。
        """
        lines = [f"任务：{self.task}", f"状态：{self.status.value}", "步骤："]
        for s in self.steps:
            lines.append(
                f"  {s.step}. [{s.tool}] {s.action} -> 预期：{s.expected}"
            )
        if self.rejection_reason:
            lines.append(f"拒绝原因：{self.rejection_reason}")
        return "\n".join(lines)

    def is_ready(self) -> bool:
        """是否已批准可以执行。

        Returns:
            True 表示状态为 APPROVED 或 EXECUTING，可以执行。
        """
        return self.status in (PlanStatus.APPROVED, PlanStatus.EXECUTING)


class PlanManager:
    """计划管理器。

    管理 Plan 模式的开关与当前计划状态。
    AgentLoop 在 PLAN 阶段调用 needs_plan 判断是否需要先制定计划，
    在计划 PROPOSED 时暂停执行等待用户确认。

    设计原则：
    - 状态由代码管理：模型不能自行批准计划
    - 默认关闭：未启用 Plan 模式时按原流程执行
    - 一次一个计划：同时只管理一个计划
    """

    def __init__(self) -> None:
        """初始化计划管理器。"""
        self._plan: Plan | None = None
        self._enabled: bool = False  # 是否启用 Plan 模式

    def enable(self) -> None:
        """启用 Plan 模式。"""
        self._enabled = True

    def disable(self) -> None:
        """禁用 Plan 模式。

        禁用时不清除已有计划，便于重新启用后继续。
        """
        self._enabled = False

    def set_plan(self, plan: Plan) -> None:
        """设置计划。

        新计划默认状态为 PROPOSED（已提出，等待用户确认）。
        调用此方法前应确保计划已制定完成（DRAFT 阶段已完成）。

        Args:
            plan: 已制定的计划。
        """
        # 设置进来即视为已提出，等待用户确认
        plan.status = PlanStatus.PROPOSED
        self._plan = plan

    def get_plan(self) -> Plan | None:
        """获取当前计划。

        Returns:
            当前计划，无计划时返回 None。
        """
        return self._plan

    def approve(self) -> bool:
        """批准当前计划。

        Returns:
            True 表示批准成功，False 表示无计划或状态非 PROPOSED。
        """
        if self._plan is None or self._plan.status is not PlanStatus.PROPOSED:
            return False
        self._plan.status = PlanStatus.APPROVED
        self._plan.rejection_reason = None
        return True

    def reject(self, reason: str) -> None:
        """拒绝当前计划。

        Args:
            reason: 拒绝原因。
        """
        if self._plan is None:
            return
        self._plan.status = PlanStatus.REJECTED
        self._plan.rejection_reason = reason

    def is_enabled(self) -> bool:
        """是否启用 Plan 模式。

        Returns:
            True 表示已启用。
        """
        return self._enabled

    def needs_plan(self) -> bool:
        """当前是否需要制定计划。

        启用 Plan 模式且当前无已批准/执行中的计划时返回 True。

        Returns:
            True 表示需要先制定计划。
        """
        if not self._enabled:
            return False
        if self._plan is None:
            return True
        # 已批准或执行中，不需要再制定
        return not self._plan.is_ready()

    def mark_executing(self) -> None:
        """标记计划进入执行中状态。

        在 AgentLoop 开始按计划执行时调用。
        """
        if self._plan is not None and self._plan.status is PlanStatus.APPROVED:
            self._plan.status = PlanStatus.EXECUTING

    def clear(self) -> None:
        """清除计划。

        清除当前计划，下次 needs_plan 将返回 True（启用时）。
        """
        self._plan = None
