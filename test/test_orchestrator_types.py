"""主调度器数据结构测试用例。

覆盖 src/orchestrator/types.py 的主要功能：
- FeatureItem 序列化与反序列化
- DecompositionResult.is_empty / to_dict
- DispatchResult.is_dispatched
- AggregationResult.is_all_succeeded / completion_ratio / to_dict
- OrchestrationResult.to_dict
"""

from __future__ import annotations

from src.orchestrator.types import (
    AggregationResult,
    DecompositionResult,
    DispatchResult,
    FeatureItem,
    OrchestrationResult,
)
from src.session.progress import Progress
from src.subagent.types import SubAgentResult, SubAgentStatus


# ============================================================
# FeatureItem 测试
# ============================================================


def test_feature_item_defaults() -> None:
    """FeatureItem 默认值应正确。"""
    feature = FeatureItem(feature_id="feat-001", description="实现 API")
    assert feature.acceptance == ""
    assert feature.scope == []
    assert feature.metadata == {}


def test_feature_item_to_dict() -> None:
    """FeatureItem 序列化为 dict 应保留所有字段。"""
    feature = FeatureItem(
        feature_id="feat-001",
        description="实现 API",
        acceptance="API 可独立调用",
        scope=["src/api.py", "src/router.py"],
        metadata={"priority": "high"},
    )
    data = feature.to_dict()
    assert data["feature_id"] == "feat-001"
    assert data["description"] == "实现 API"
    assert data["acceptance"] == "API 可独立调用"
    assert data["scope"] == ["src/api.py", "src/router.py"]
    assert data["metadata"] == {"priority": "high"}


def test_feature_item_from_dict() -> None:
    """从 dict 构造 FeatureItem 应还原所有字段。"""
    data = {
        "feature_id": "feat-002",
        "description": "实现数据库",
        "acceptance": "数据库 schema 已定义",
        "scope": ["src/db.py"],
        "metadata": {"source": "model"},
    }
    feature = FeatureItem.from_dict(data)
    assert feature.feature_id == "feat-002"
    assert feature.description == "实现数据库"
    assert feature.acceptance == "数据库 schema 已定义"
    assert feature.scope == ["src/db.py"]
    assert feature.metadata == {"source": "model"}


def test_feature_item_from_dict_defaults() -> None:
    """from_dict 缺失字段时应使用默认值。"""
    feature = FeatureItem.from_dict(
        {"feature_id": "feat-003", "description": "测试项"}
    )
    assert feature.acceptance == ""
    assert feature.scope == []
    assert feature.metadata == {}


def test_feature_item_roundtrip() -> None:
    """FeatureItem 序列化与反序列化应保持一致。"""
    original = FeatureItem(
        feature_id="feat-004",
        description="实现认证",
        acceptance="认证流程可独立测试",
        scope=["src/auth.py"],
        metadata={"priority": "medium"},
    )
    data = original.to_dict()
    restored = FeatureItem.from_dict(data)
    assert restored.feature_id == original.feature_id
    assert restored.description == original.description
    assert restored.acceptance == original.acceptance
    assert restored.scope == original.scope
    assert restored.metadata == original.metadata


# ============================================================
# DecompositionResult 测试
# ============================================================


def test_decomposition_result_empty() -> None:
    """无 features 时 is_empty 应为 True。"""
    result = DecompositionResult(goal="目标", features=[], reason="分解失败")
    assert result.is_empty is True


def test_decomposition_result_not_empty() -> None:
    """有 features 时 is_empty 应为 False。"""
    result = DecompositionResult(
        goal="目标",
        features=[FeatureItem(feature_id="feat-001", description="功能 1")],
    )
    assert result.is_empty is False


def test_decomposition_result_to_dict() -> None:
    """DecompositionResult 序列化应保留所有字段。"""
    result = DecompositionResult(
        goal="实现用户登录",
        features=[
            FeatureItem(feature_id="feat-001", description="功能 1"),
            FeatureItem(feature_id="feat-002", description="功能 2"),
        ],
        reason="",
    )
    data = result.to_dict()
    assert data["goal"] == "实现用户登录"
    assert len(data["features"]) == 2
    assert data["features"][0]["feature_id"] == "feat-001"
    assert data["reason"] == ""


def test_decomposition_result_to_dict_empty() -> None:
    """空分解序列化应保留 reason。"""
    result = DecompositionResult(goal="目标", features=[], reason="模型不可用")
    data = result.to_dict()
    assert data["features"] == []
    assert data["reason"] == "模型不可用"


# ============================================================
# DispatchResult 测试
# ============================================================


def test_dispatch_result_not_dispatched() -> None:
    """无 subagent 时 is_dispatched 应为 False。"""
    result = DispatchResult(
        feature_id="feat-001",
        reason="子契约生成失败",
    )
    assert result.is_dispatched is False
    assert result.contract is None
    assert result.session is None
    assert result.subagent is None
    assert result.reason == "子契约生成失败"


def test_dispatch_result_dispatched() -> None:
    """有 subagent 时 is_dispatched 应为 True。

    使用一个简单的 mock 对象作为 subagent，避免依赖复杂构造。
    """
    result = DispatchResult(
        feature_id="feat-001",
        contract=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        subagent=object(),  # type: ignore[arg-type]
    )
    assert result.is_dispatched is True


# ============================================================
# AggregationResult 测试
# ============================================================


def test_aggregation_result_defaults() -> None:
    """AggregationResult 默认值应正确。"""
    result = AggregationResult(total=0)
    assert result.succeeded == 0
    assert result.failed == 0
    assert result.terminated == 0
    assert result.results == []
    assert result.progress is None


def test_aggregation_result_is_all_succeeded() -> None:
    """全部成功时 is_all_succeeded 应为 True。"""
    result = AggregationResult(total=3, succeeded=3, failed=0, terminated=0)
    assert result.is_all_succeeded is True


def test_aggregation_result_not_all_succeeded_when_failed() -> None:
    """有失败时 is_all_succeeded 应为 False。"""
    result = AggregationResult(total=3, succeeded=2, failed=1, terminated=0)
    assert result.is_all_succeeded is False


def test_aggregation_result_not_all_succeeded_when_zero_total() -> None:
    """total=0 时 is_all_succeeded 应为 False（避免空汇总误判）。"""
    result = AggregationResult(total=0, succeeded=0)
    assert result.is_all_succeeded is False


def test_aggregation_result_completion_ratio() -> None:
    """completion_ratio 应正确计算。"""
    result = AggregationResult(total=4, succeeded=3)
    assert result.completion_ratio == 0.75


def test_aggregation_result_completion_ratio_zero_total() -> None:
    """total=0 时 completion_ratio 应为 0.0。"""
    result = AggregationResult(total=0)
    assert result.completion_ratio == 0.0


def test_aggregation_result_to_dict() -> None:
    """AggregationResult 序列化应保留所有字段。"""
    sub_result = SubAgentResult(
        subagent_id="sub-001",
        session_id="s-001",
        contract_id="c-001",
        feature_id="feat-001",
        status=SubAgentStatus.COMPLETED,
        is_complete=True,
    )
    progress = Progress(session_id="s-001")
    result = AggregationResult(
        total=1,
        succeeded=1,
        failed=0,
        terminated=0,
        results=[sub_result],
        progress=progress,
    )
    data = result.to_dict()
    assert data["total"] == 1
    assert data["succeeded"] == 1
    assert data["failed"] == 0
    assert data["terminated"] == 0
    assert data["is_all_succeeded"] is True
    assert data["completion_ratio"] == 1.0
    assert len(data["results"]) == 1
    assert data["results"][0]["subagent_id"] == "sub-001"


# ============================================================
# OrchestrationResult 测试
# ============================================================


def test_orchestration_result_defaults() -> None:
    """OrchestrationResult 默认值应正确。"""
    decomposition = DecompositionResult(goal="目标", features=[])
    result = OrchestrationResult(goal="", decomposition=decomposition)
    assert result.goal == ""
    assert result.aggregation is None
    assert result.session_id == ""
    assert result.is_complete is False
    assert result.failure_reason is None


def test_orchestration_result_to_dict_incomplete() -> None:
    """未完成的 OrchestrationResult 序列化应保留 failure_reason。"""
    decomposition = DecompositionResult(
        goal="目标", features=[], reason="模型不可用"
    )
    result = OrchestrationResult(
        goal="目标",
        decomposition=decomposition,
        session_id="s-001",
        is_complete=False,
        failure_reason="目标分解失败：模型不可用",
    )
    data = result.to_dict()
    assert data["goal"] == "目标"
    assert data["decomposition"]["reason"] == "模型不可用"
    assert data["aggregation"] is None
    assert data["session_id"] == "s-001"
    assert data["is_complete"] is False
    assert data["failure_reason"] == "目标分解失败：模型不可用"


def test_orchestration_result_to_dict_complete() -> None:
    """已完成的 OrchestrationResult 序列化应包含 aggregation。"""
    decomposition = DecompositionResult(
        goal="目标",
        features=[FeatureItem(feature_id="feat-001", description="功能 1")],
    )
    aggregation = AggregationResult(total=1, succeeded=1)
    result = OrchestrationResult(
        goal="目标",
        decomposition=decomposition,
        aggregation=aggregation,
        session_id="s-001",
        is_complete=True,
    )
    data = result.to_dict()
    assert data["is_complete"] is True
    assert data["failure_reason"] is None
    assert data["aggregation"]["succeeded"] == 1
    assert data["aggregation"]["is_all_succeeded"] is True
