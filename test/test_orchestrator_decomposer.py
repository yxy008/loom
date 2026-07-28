"""目标分解器测试用例。

覆盖 src/orchestrator/decomposer.py 的主要功能：
- 启发式模式（无 ModelClient）
- 模型增强模式（有 ModelClient）
- 空目标处理
- max_features 截断
- 模型异常回退
- FeatureItem.acceptance 兜底
- feature_id 格式
"""

from __future__ import annotations

from typing import Any

import pytest

from src.orchestrator.decomposer import GoalDecomposer


# ============================================================
# 测试辅助：可编程的 MockDecomposerModelClient
# ============================================================


class MockDecomposerModelClient:
    """可编程的 mock DecomposerModelClient。"""

    def __init__(
        self,
        features: list[dict[str, Any]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._features = features
        self._error = error
        self.call_count = 0
        self.last_goal: str | None = None

    async def decompose(self, goal: str) -> list[dict[str, Any]]:
        self.call_count += 1
        self.last_goal = goal
        if self._error is not None:
            raise self._error
        return self._features or []


# ============================================================
# 启发式模式测试
# ============================================================


@pytest.mark.asyncio
async def test_decomposer_heuristic_default() -> None:
    """无 ModelClient 时应使用启发式模板。"""
    decomposer = GoalDecomposer()
    result = await decomposer.decompose("实现用户登录功能")

    assert result.is_empty is False
    assert len(result.features) == 3  # HEURISTIC_TEMPLATES 有 3 个
    assert all(f.metadata.get("source") == "heuristic" for f in result.features)
    assert all(f.feature_id.startswith("feat-") for f in result.features)


@pytest.mark.asyncio
async def test_decomposer_heuristic_metadata_includes_goal() -> None:
    """启发式功能项 metadata 应包含原始 goal。"""
    decomposer = GoalDecomposer()
    result = await decomposer.decompose("实现支付功能")

    for feature in result.features:
        assert feature.metadata.get("goal") == "实现支付功能"


@pytest.mark.asyncio
async def test_decomposer_heuristic_max_features_truncates() -> None:
    """max_features 应截断启发式模板。"""
    decomposer = GoalDecomposer()
    result = await decomposer.decompose("目标", max_features=2)

    assert len(result.features) == 2


@pytest.mark.asyncio
async def test_decomposer_heuristic_features_have_acceptance() -> None:
    """启发式功能项必须含可验证的 acceptance。"""
    decomposer = GoalDecomposer()
    result = await decomposer.decompose("目标")

    for feature in result.features:
        assert feature.acceptance, "acceptance 不应为空"
        assert isinstance(feature.acceptance, str)


# ============================================================
# 空目标处理测试
# ============================================================


@pytest.mark.asyncio
async def test_decomposer_empty_goal_returns_empty() -> None:
    """空目标应返回空分解。"""
    decomposer = GoalDecomposer()
    result = await decomposer.decompose("")

    assert result.is_empty is True
    assert result.features == []
    assert "为空" in result.reason


@pytest.mark.asyncio
async def test_decomposer_whitespace_goal_returns_empty() -> None:
    """仅空白的目标应视为空。"""
    decomposer = GoalDecomposer()
    result = await decomposer.decompose("   ")

    assert result.is_empty is True
    assert "为空" in result.reason


# ============================================================
# 模型增强模式测试
# ============================================================


@pytest.mark.asyncio
async def test_decomposer_model_mode_success() -> None:
    """ModelClient 成功时应使用模型推导结果。"""
    mock_client = MockDecomposerModelClient(
        features=[
            {
                "description": "实现 API",
                "acceptance": "API 可独立调用",
                "scope": ["src/api.py"],
            },
            {
                "description": "实现数据库",
                "acceptance": "数据库 schema 已定义",
            },
        ]
    )
    decomposer = GoalDecomposer(model_client=mock_client)
    result = await decomposer.decompose("实现后端服务")

    assert mock_client.call_count == 1
    assert mock_client.last_goal == "实现后端服务"
    assert result.is_empty is False
    assert len(result.features) == 2
    assert all(f.metadata.get("source") == "model" for f in result.features)


@pytest.mark.asyncio
async def test_decomposer_model_mode_fills_empty_acceptance() -> None:
    """模型输出的空 acceptance 应被代码兜底填充。"""
    mock_client = MockDecomposerModelClient(
        features=[
            {"description": "实现 API"},  # 无 acceptance
        ]
    )
    decomposer = GoalDecomposer(model_client=mock_client)
    result = await decomposer.decompose("目标")

    assert len(result.features) == 1
    feature = result.features[0]
    assert feature.acceptance, "兜底 acceptance 不应为空"
    assert "实现 API" in feature.acceptance


@pytest.mark.asyncio
async def test_decomposer_model_mode_skips_empty_description() -> None:
    """模型输出中空 description 的项应被跳过。"""
    mock_client = MockDecomposerModelClient(
        features=[
            {"description": "", "acceptance": "无描述"},
            {"description": "实现 API", "acceptance": "API 可调用"},
        ]
    )
    decomposer = GoalDecomposer(model_client=mock_client)
    result = await decomposer.decompose("目标")

    assert len(result.features) == 1
    assert result.features[0].description == "实现 API"


@pytest.mark.asyncio
async def test_decomposer_model_mode_max_features_truncates() -> None:
    """max_features 应截断模型输出。"""
    mock_client = MockDecomposerModelClient(
        features=[
            {"description": f"功能 {i}", "acceptance": f"验收 {i}"}
            for i in range(5)
        ]
    )
    decomposer = GoalDecomposer(model_client=mock_client)
    result = await decomposer.decompose("目标", max_features=2)

    assert len(result.features) == 2


@pytest.mark.asyncio
async def test_decomposer_model_mode_with_scope() -> None:
    """模型输出的 scope 应被保留。"""
    mock_client = MockDecomposerModelClient(
        features=[
            {
                "description": "实现 API",
                "acceptance": "API 可调用",
                "scope": ["src/api.py", "src/router.py"],
            }
        ]
    )
    decomposer = GoalDecomposer(model_client=mock_client)
    result = await decomposer.decompose("目标")

    feature = result.features[0]
    assert feature.scope == ["src/api.py", "src/router.py"]


# ============================================================
# 模型异常回退测试
# ============================================================


@pytest.mark.asyncio
async def test_decomposer_model_error_falls_back_to_heuristic() -> None:
    """ModelClient 抛异常时应回退到启发式。"""
    mock_client = MockDecomposerModelClient(error=RuntimeError("模型不可用"))
    decomposer = GoalDecomposer(model_client=mock_client)
    result = await decomposer.decompose("目标")

    assert result.is_empty is False
    assert len(result.features) == 3
    assert all(f.metadata.get("source") == "heuristic" for f in result.features)


@pytest.mark.asyncio
async def test_decomposer_model_empty_features_falls_back_to_heuristic() -> None:
    """ModelClient 返回空列表时应回退到启发式。"""
    mock_client = MockDecomposerModelClient(features=[])
    decomposer = GoalDecomposer(model_client=mock_client)
    result = await decomposer.decompose("目标")

    assert result.is_empty is False
    assert len(result.features) == 3
    assert all(f.metadata.get("source") == "heuristic" for f in result.features)


@pytest.mark.asyncio
async def test_decomposer_model_features_all_invalid_falls_back() -> None:
    """模型输出全部无效（空 description）时应回退到启发式。"""
    mock_client = MockDecomposerModelClient(
        features=[{"description": "", "acceptance": "x"}]
    )
    decomposer = GoalDecomposer(model_client=mock_client)
    result = await decomposer.decompose("目标")

    assert result.is_empty is False
    assert all(f.metadata.get("source") == "heuristic" for f in result.features)


# ============================================================
# feature_id 格式测试
# ============================================================


@pytest.mark.asyncio
async def test_decomposer_feature_id_unique() -> None:
    """启发式生成的 feature_id 应互不相同。"""
    decomposer = GoalDecomposer()
    result = await decomposer.decompose("目标")

    ids = [f.feature_id for f in result.features]
    assert len(ids) == len(set(ids)), "feature_id 应唯一"


@pytest.mark.asyncio
async def test_decomposer_feature_id_prefix() -> None:
    """feature_id 应以 feat- 开头。"""
    decomposer = GoalDecomposer()
    result = await decomposer.decompose("目标")

    for feature in result.features:
        assert feature.feature_id.startswith("feat-")
