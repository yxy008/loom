"""目标分解器：高层目标 → 可验证功能清单。

对应 spec SubTask 12.1：实现高层目标分解（目标→功能清单，每个功能可验证）。

GoalDecomposer 把用户的高层目标分解为多个可独立验证的功能项：
- 启发式模式（无 ModelClient）：用规则生成默认功能项，保证可独立测试
- 模型增强模式（有 ModelClient）：调用模型推导更精细的功能项

两种模式下，每个 FeatureItem 的 acceptance 字段必须为可验证描述，
不依赖模型自述完成（T4 独立控制）。

设计依据：
- 抽取靠模型，治理靠代码：功能项描述可由模型推导，
  但 feature_id、acceptance 字段格式由代码决定
- 完成由证据决定：每个 FeatureItem 必须含可验证的 acceptance
- 不依赖模型也能工作：无 ModelClient 时使用启发式规则
"""

from __future__ import annotations

import uuid
from typing import Any, Protocol, runtime_checkable

from src.orchestrator.types import DecompositionResult, FeatureItem


@runtime_checkable
class DecomposerModelClient(Protocol):
    """目标分解模型客户端接口。

    抽象模型调用，便于测试时注入 mock。
    """

    async def decompose(self, goal: str) -> list[dict[str, Any]]:
        """分解目标为功能项 dict 列表。

        Args:
            goal: 高层目标。

        Returns:
            dict 列表，每个 dict 含 description / acceptance / scope 字段。
        """
        ...


class GoalDecomposer:
    """目标分解器。

    支持两种模式：
    1. 启发式模式（无 ModelClient）：用规则生成默认功能项
    2. 模型增强模式（有 ModelClient）：调用模型推导更精细的功能项

    使用示例：
        decomposer = GoalDecomposer()
        result = await decomposer.decompose("实现用户登录功能")
        for feature in result.features:
            print(feature.feature_id, feature.description, feature.acceptance)
    """

    # 启发式默认功能项模板（用于无 ModelClient 时）
    HEURISTIC_TEMPLATES: list[dict[str, str]] = [
        {
            "description": "实现核心数据模型与接口定义",
            "acceptance": "数据模型与接口已定义，可通过类型检查",
        },
        {
            "description": "实现核心业务逻辑",
            "acceptance": "业务逻辑可独立运行，单元测试覆盖关键路径",
        },
        {
            "description": "实现外部接口与集成",
            "acceptance": "外部接口可被调用，集成测试通过",
        },
    ]

    def __init__(self, model_client: DecomposerModelClient | None = None) -> None:
        """初始化目标分解器。

        Args:
            model_client: 可选的模型客户端。提供时启用模型增强模式，
                缺省时使用启发式规则。
        """
        self._model_client = model_client

    async def decompose(
        self,
        goal: str,
        *,
        max_features: int = 5,
    ) -> DecompositionResult:
        """分解高层目标为功能清单。

        优先级：
        - 模型推导（若提供 ModelClient 且成功）
        - 启发式默认（兜底）

        Args:
            goal: 高层目标描述。
            max_features: 最大功能项数量，超过则截断。

        Returns:
            DecompositionResult，含功能项列表。
        """
        if not goal.strip():
            return DecompositionResult(goal=goal, features=[], reason="目标为空")

        # 尝试模型推导
        if self._model_client is not None:
            try:
                raw_features = await self._model_client.decompose(goal)
                features = self._build_features(raw_features, max_features)
                if features:
                    return DecompositionResult(goal=goal, features=features)
            except Exception:  # noqa: BLE001
                # 模型失败回退到启发式
                pass

        # 启发式默认
        features = self._build_heuristic(goal, max_features)
        return DecompositionResult(goal=goal, features=features)

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _build_features(
        self,
        raw_features: list[dict[str, Any]],
        max_features: int,
    ) -> list[FeatureItem]:
        """把模型推导的 dict 列表转为 FeatureItem 列表。

        Args:
            raw_features: 模型输出的 dict 列表。
            max_features: 最大数量。

        Returns:
            FeatureItem 列表。
        """
        features: list[FeatureItem] = []
        for raw in raw_features[:max_features]:
            description = str(raw.get("description", "")).strip()
            if not description:
                continue
            acceptance = str(raw.get("acceptance", "")).strip()
            if not acceptance:
                # 兜底：用描述构造可验证条件
                acceptance = f"{description}已完成且可独立验证"
            scope_raw = raw.get("scope", [])
            scope = (
                [str(s) for s in scope_raw]
                if isinstance(scope_raw, list)
                else []
            )
            features.append(
                FeatureItem(
                    feature_id=self._generate_feature_id(),
                    description=description,
                    acceptance=acceptance,
                    scope=scope,
                    metadata={"source": "model"},
                )
            )
        return features

    def _build_heuristic(self, goal: str, max_features: int) -> list[FeatureItem]:
        """用启发式模板生成功能项。

        Args:
            goal: 高层目标。
            max_features: 最大数量。

        Returns:
            FeatureItem 列表。
        """
        features: list[FeatureItem] = []
        for template in self.HEURISTIC_TEMPLATES[:max_features]:
            features.append(
                FeatureItem(
                    feature_id=self._generate_feature_id(),
                    description=template["description"],
                    acceptance=template["acceptance"],
                    scope=[],
                    metadata={"source": "heuristic", "goal": goal},
                )
            )
        return features

    @staticmethod
    def _generate_feature_id() -> str:
        """生成功能项 ID。"""
        return f"feat-{uuid.uuid4().hex[:8]}"
