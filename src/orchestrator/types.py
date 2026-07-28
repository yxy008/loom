"""主调度器数据结构。

对应 spec SubTask 12.1：实现高层目标分解（目标→功能清单，每个功能可验证）。

数据结构：
- FeatureItem: 单个功能项（来自目标分解，可验证）
- DecompositionResult: 目标分解结果
- DispatchResult: 子任务分发结果（含子 Agent 与子契约）
- AggregationResult: 结果汇聚结果（含完成情况与进度）
- OrchestrationResult: 主调度器最终结果

设计依据：
- 完成由证据决定：每个 FeatureItem 携带可验证的 acceptance 描述
- 上下文窗口不等于任务状态：功能清单独立持久化到 Progress
- 错误不抛给上层：分解失败转为空清单，分发失败转为失败结果
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from src.contract.types import TaskContract
from src.session.progress import Progress
from src.session.types import Session
from src.subagent.types import SubAgentResult

if TYPE_CHECKING:
    # 仅类型注解使用 SubAgent，运行时不导入以避免循环依赖
    from src.subagent.subagent import SubAgent


@dataclass
class FeatureItem:
    """功能项（来自目标分解）。

    一个高层目标分解为多个可独立验证的功能项，
    每个功能项对应一个子任务契约与一个子 Agent。

    属性说明：
    - feature_id: 功能项唯一标识
    - description: 功能描述（"实现 X"）
    - acceptance: 可验证的完成条件（"X 可独立运行且测试通过"）
    - scope: 涉及范围（文件、模块）
    - metadata: 附加上下文
    """

    feature_id: str
    description: str
    acceptance: str = ""
    scope: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "feature_id": self.feature_id,
            "description": self.description,
            "acceptance": self.acceptance,
            "scope": list(self.scope),
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FeatureItem":
        """从 dict 构造。"""
        return cls(
            feature_id=str(data["feature_id"]),
            description=str(data["description"]),
            acceptance=str(data.get("acceptance", "")),
            scope=list(data.get("scope") or []),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class DecompositionResult:
    """目标分解结果。

    属性说明：
    - goal: 原始高层目标
    - features: 功能项列表（可空，表示分解失败）
    - reason: 分解失败原因（features 为空时填写）
    """

    goal: str
    features: list[FeatureItem] = field(default_factory=list)
    reason: str = ""

    @property
    def is_empty(self) -> bool:
        """是否为空分解。"""
        return not self.features

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "goal": self.goal,
            "features": [f.to_dict() for f in self.features],
            "reason": self.reason,
        }


@dataclass
class DispatchResult:
    """子任务分发结果。

    对应一个功能项的分发：生成子契约、创建子 Session、构造子 Agent。

    属性说明：
    - feature_id: 关联的功能项 ID
    - contract: 子任务契约
    - session: 子 Agent 会话
    - subagent: 子 Agent 实例
    - reason: 分发失败原因（subagent 为 None 时填写）
    """

    feature_id: str
    contract: TaskContract | None = None
    session: Session | None = None
    subagent: SubAgent | None = None
    reason: str = ""

    @property
    def is_dispatched(self) -> bool:
        """是否分发成功。"""
        return self.subagent is not None


@dataclass
class AggregationResult:
    """结果汇聚结果。

    汇聚所有子 Agent 的执行结果，更新 Progress 工件。

    属性说明：
    - total: 子任务总数
    - succeeded: 成功完成的子任务数
    - failed: 失败的子任务数
    - terminated: 被终止的子任务数
    - results: 各子 Agent 的执行结果
    - progress: 更新后的 Progress 工件
    """

    total: int
    succeeded: int = 0
    failed: int = 0
    terminated: int = 0
    results: list[SubAgentResult] = field(default_factory=list)
    progress: Progress | None = None

    @property
    def is_all_succeeded(self) -> bool:
        """是否全部成功完成。"""
        return self.total > 0 and self.succeeded == self.total

    @property
    def completion_ratio(self) -> float:
        """完成比例。"""
        if self.total == 0:
            return 0.0
        return self.succeeded / self.total

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "total": self.total,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "terminated": self.terminated,
            "is_all_succeeded": self.is_all_succeeded,
            "completion_ratio": self.completion_ratio,
            "results": [r.to_dict() for r in self.results],
        }


@dataclass
class OrchestrationResult:
    """主调度器最终结果。

    属性说明：
    - goal: 原始高层目标
    - decomposition: 目标分解结果
    - aggregation: 结果汇聚结果
    - session: 主调度器会话
    - is_complete: 是否全部完成
    - failure_reason: 失败原因
    """

    goal: str
    decomposition: DecompositionResult
    aggregation: AggregationResult | None = None
    session_id: str = ""
    is_complete: bool = False
    failure_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "goal": self.goal,
            "decomposition": self.decomposition.to_dict(),
            "aggregation": self.aggregation.to_dict() if self.aggregation else None,
            "session_id": self.session_id,
            "is_complete": self.is_complete,
            "failure_reason": self.failure_reason,
        }
