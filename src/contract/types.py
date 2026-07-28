"""任务契约数据结构。

对应 spec 的"任务契约对象" Requirement：
- 意图（intent）：用户想达成什么
- 范围（scope）：涉及的文件、模块、边界
- 验收标准（acceptance_criteria）：可独立验证的完成条件
- 预算（budget）：步数/时间/成本/no-progress 上限
- 升级条件（escalation）：预算耗尽、无进展、工具失败时的处理策略

设计依据：
- 完成由证据决定：验收标准的 passed 字段由独立验收机制更新，不由模型设置
- 能用确定性机制表达的约束不写成自然语言：预算检查、升级策略由代码执行
- 任务从契约开始：契约是 Agent Loop 的输入，Loop 不自行决定任务目标
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class AcceptanceCriteria:
    """单条验收标准。

    对应 spec Scenario "完成由证据决定"：
    验收方式由代码可核对的 verifier 指定（test/lint/assertion），
    passed 字段由独立验收机制更新，不由模型自述。

    属性说明：
    - description: 验收描述（如"所有单元测试通过"）
    - verifier: 验证方式：test / lint / assertion / manual
    - passed: 是否已通过，由独立验收机制设置
    - evidence: 验收证据（如测试输出摘要、断言结果）
    """

    description: str
    verifier: str = "manual"
    passed: bool = False
    evidence: str | None = None

    def mark_passed(self, evidence: str | None = None) -> None:
        """标记本条验收通过，并记录证据。

        Args:
            evidence: 验收证据文本。
        """
        self.passed = True
        if evidence is not None:
            self.evidence = evidence

    def mark_failed(self, reason: str | None = None) -> None:
        """标记本条验收未通过，并记录原因。

        Args:
            reason: 失败原因文本。
        """
        self.passed = False
        if reason is not None:
            self.evidence = reason


@dataclass
class Budget:
    """任务预算。

    对应 spec "预算与停止控制"：步数/时间/成本预算与 no-progress 检测。
    所有上限由代码强制执行，不依赖模型自觉（T4 独立控制）。

    属性说明：
    - max_steps: 最大步数（一次 PLAN-ACT-OBSERVE-REFLECT 计为一步）
    - max_time_seconds: 最大墙钟时间（秒）
    - max_cost_tokens: 最大 token 成本
    - max_no_progress_steps: 连续无进展步数上限，超过触发重新规划或升级
    - max_premature_stops: 模型过早声明stop但验收未通过时，
      允许反馈并回到PLAN继续的最大次数，超过才真正FAILED
    """

    max_steps: int = 100
    max_time_seconds: float = 1200.0
    max_cost_tokens: int = 200_000
    max_no_progress_steps: int = 15
    max_premature_stops: int = 10

    def check_exhausted(
        self,
        *,
        steps_used: int,
        time_used: float,
        tokens_used: int,
        no_progress_steps: int,
    ) -> tuple[bool, str]:
        """检查预算是否耗尽。

        所有阈值由代码核对，任一超限即视为耗尽。
        返回原因字符串便于归因与升级决策。

        Args:
            steps_used: 已用步数。
            time_used: 已用时间（秒）。
            tokens_used: 已用 token 数。
            no_progress_steps: 连续无进展步数。

        Returns:
            (是否耗尽, 原因) 元组。未耗尽时原因为空字符串。
        """
        if steps_used >= self.max_steps:
            return True, f"步数预算耗尽：{steps_used}/{self.max_steps}"
        if time_used >= self.max_time_seconds:
            return True, f"时间预算耗尽：{time_used:.1f}/{self.max_time_seconds}s"
        if tokens_used >= self.max_cost_tokens:
            return True, f"token 预算耗尽：{tokens_used}/{self.max_cost_tokens}"
        if no_progress_steps >= self.max_no_progress_steps:
            return True, (
                f"无进展步数超限：{no_progress_steps}/{self.max_no_progress_steps}"
            )
        return False, ""


@dataclass
class EscalationPolicy:
    """升级策略。

    对应 spec "重试与升级策略"：工具失败重试、预算耗尽升级。
    策略值取自固定枚举集合，由代码解释，不由模型决定。

    合法策略值：
    - on_budget_exhausted: "fail" / "escalate"
    - on_no_progress: "replan" / "fail" / "escalate"
    - on_tool_failure: "retry" / "escalate" / "fail"
    """

    on_budget_exhausted: str = "fail"
    on_no_progress: str = "replan"
    on_tool_failure: str = "retry"
    max_tool_retries: int = 2

    def __post_init__(self) -> None:
        """校验策略值合法性，非法值在代码层拦截（T4）。"""
        valid_budget = {"fail", "escalate"}
        if self.on_budget_exhausted not in valid_budget:
            raise ValueError(
                f"on_budget_exhausted 必须为 {valid_budget}，得到 {self.on_budget_exhausted!r}"
            )
        valid_no_progress = {"replan", "fail", "escalate"}
        if self.on_no_progress not in valid_no_progress:
            raise ValueError(
                f"on_no_progress 必须为 {valid_no_progress}，得到 {self.on_no_progress!r}"
            )
        valid_tool = {"retry", "escalate", "fail"}
        if self.on_tool_failure not in valid_tool:
            raise ValueError(
                f"on_tool_failure 必须为 {valid_tool}，得到 {self.on_tool_failure!r}"
            )
        if self.max_tool_retries < 0:
            raise ValueError("max_tool_retries 不能为负")


@dataclass
class TaskContract:
    """任务契约。

    对应 spec "任务契约对象" Requirement：
    把任务目标外部化为可验证的契约对象。

    属性说明：
    - contract_id: 契约唯一标识
    - intent: 意图（用户想达成什么）
    - scope: 范围（涉及的文件、模块、边界）
    - acceptance_criteria: 验收标准列表
    - budget: 预算
    - escalation: 升级策略
    - created_at: 创建时间（ISO 8601）
    - parent_contract_id: 父契约 ID，子任务场景下设置
    """

    contract_id: str
    intent: str
    scope: list[str] = field(default_factory=list)
    acceptance_criteria: list[AcceptanceCriteria] = field(default_factory=list)
    budget: Budget = field(default_factory=Budget)
    escalation: EscalationPolicy = field(default_factory=EscalationPolicy)
    created_at: str = ""
    parent_contract_id: str | None = None

    def __post_init__(self) -> None:
        """填充默认创建时间。"""
        if not self.created_at:
            self.created_at = datetime.now(timezone.utc).isoformat()

    @property
    def is_complete(self) -> bool:
        """所有验收标准通过才算完成。

        对应 spec Scenario "完成由证据决定"：
        完成由独立验收结果决定，不由模型一句话决定。
        无验收标准的契约视为未完成（避免空契约误判为完成）。
        """
        return bool(self.acceptance_criteria) and all(
            criteria.passed for criteria in self.acceptance_criteria
        )

    @property
    def is_subtask(self) -> bool:
        """是否为子任务契约。"""
        return self.parent_contract_id is not None

    def add_criteria(self, criteria: AcceptanceCriteria) -> None:
        """追加一条验收标准。"""
        self.acceptance_criteria.append(criteria)

    def summary(self) -> dict[str, object]:
        """返回契约摘要，用于日志与事件流。"""
        return {
            "contract_id": self.contract_id,
            "intent": self.intent,
            "scope": list(self.scope),
            "criteria_count": len(self.acceptance_criteria),
            "passed_count": sum(1 for c in self.acceptance_criteria if c.passed),
            "is_complete": self.is_complete,
            "is_subtask": self.is_subtask,
            "budget": {
                "max_steps": self.budget.max_steps,
                "max_time_seconds": self.budget.max_time_seconds,
                "max_cost_tokens": self.budget.max_cost_tokens,
                "max_no_progress_steps": self.budget.max_no_progress_steps,
            },
        }
