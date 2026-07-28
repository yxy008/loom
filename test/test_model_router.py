"""ModelRouter 测试用例。

覆盖 src/model/router.py：
- select_model：未配置副模型时始终 primary；轻量任务路由到 secondary；复杂任务路由到 primary
- should_fallback：未配置副模型时 False；瞬态错误 False（由重试处理）；非瞬态错误 True
- get_fallback_model：返回 secondary；未配置副模型时抛 RuntimeError

设计原则：
- 不依赖真实模型，仅测试路由决策逻辑
- 用 monkeypatch 隔离 is_transient_error 的导入路径
"""

from __future__ import annotations

import pytest

from src.config.settings import AppConfig, ModelConfig, RetryConfig
from src.model.router import ModelRouter


# ============================================================
# 测试夹具：构造主模型 / 副模型配置
# ============================================================


def _make_primary_config() -> ModelConfig:
    return ModelConfig(
        name="primary",
        base_url="https://api.primary.com/v1",
        api_key="primary-key",
        model="primary-model",
    )


def _make_secondary_config() -> ModelConfig:
    return ModelConfig(
        name="secondary",
        base_url="https://api.secondary.com/v1",
        api_key="secondary-key",
        model="secondary-model",
    )


def _config_with_secondary() -> AppConfig:
    return AppConfig(
        primary_model=_make_primary_config(),
        secondary_model=_make_secondary_config(),
    )


def _config_without_secondary() -> AppConfig:
    return AppConfig(primary_model=_make_primary_config())


# ============================================================
# select_model 测试
# ============================================================


def test_select_model_returns_primary_when_no_secondary() -> None:
    """未配置副模型时，任何任务类型都路由到 primary。"""
    router = ModelRouter(_config_without_secondary())
    assert router.select_model("simple_judge") == "primary"
    assert router.select_model("code_generation") == "primary"
    assert router.select_model("unknown_task") == "primary"


def test_select_model_routes_light_task_to_secondary() -> None:
    """配置副模型时，轻量任务应路由到 secondary。"""
    router = ModelRouter(_config_with_secondary())
    # LIGHT_TASK_TYPES = {simple_judge, keyword_extract, format_check, summary}
    assert router.select_model("simple_judge") == "secondary"
    assert router.select_model("keyword_extract") == "secondary"
    assert router.select_model("format_check") == "secondary"
    assert router.select_model("summary") == "secondary"


def test_select_model_routes_complex_task_to_primary() -> None:
    """配置副模型时，复杂任务仍路由到 primary。"""
    router = ModelRouter(_config_with_secondary())
    assert router.select_model("code_generation") == "primary"
    assert router.select_model("memory_extract") == "primary"
    assert router.select_model("planning") == "primary"


# ============================================================
# should_fallback 测试
# ============================================================


def test_should_fallback_false_when_no_secondary() -> None:
    """未配置副模型时，任何错误都不应降级。"""
    router = ModelRouter(_config_without_secondary())
    error = RuntimeError("connection refused")
    assert router.should_fallback(error) is False


def test_should_fallback_false_on_transient_error() -> None:
    """瞬态错误由重试处理，不触发降级。"""
    router = ModelRouter(_config_with_secondary())
    # 命中 RetryConfig.transient_error_markers 的错误
    error = RuntimeError("503 Service is too busy")
    assert router.should_fallback(error) is False


def test_should_fallback_true_on_non_transient_error() -> None:
    """非瞬态错误且配置了副模型时，应触发降级。"""
    router = ModelRouter(_config_with_secondary())
    error = RuntimeError("authentication failed: invalid api key")
    assert router.should_fallback(error) is True


def test_should_fallback_false_on_parse_failed_marker() -> None:
    """transient_model_parse_failed 属于瞬态错误标记，不应触发降级。"""
    router = ModelRouter(_config_with_secondary())
    error = RuntimeError("transient_model_parse_failed: invalid structure")
    assert router.should_fallback(error) is False


# ============================================================
# get_fallback_model 测试
# ============================================================


def test_get_fallback_model_returns_secondary() -> None:
    """配置副模型时，get_fallback_model 返回 'secondary'。"""
    router = ModelRouter(_config_with_secondary())
    assert router.get_fallback_model() == "secondary"


def test_get_fallback_model_raises_without_secondary() -> None:
    """未配置副模型时，get_fallback_model 应抛 RuntimeError。"""
    router = ModelRouter(_config_without_secondary())
    with pytest.raises(RuntimeError, match="未配置副模型"):
        router.get_fallback_model()


# ============================================================
# LIGHT_TASK_TYPES 集合测试
# ============================================================


def test_light_task_types_is_frozen() -> None:
    """LIGHT_TASK_TYPES 应为 frozenset，防止运行时被误改。"""
    assert isinstance(ModelRouter.LIGHT_TASK_TYPES, frozenset)


def test_light_task_types_covers_expected_tasks() -> None:
    """LIGHT_TASK_TYPES 应覆盖 spec 提到的轻量任务类型。"""
    expected = {"simple_judge", "keyword_extract", "format_check", "summary"}
    assert expected.issubset(ModelRouter.LIGHT_TASK_TYPES)
