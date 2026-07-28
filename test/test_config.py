"""配置层测试用例。

覆盖 src/config/settings.py 的主要功能：
- ModelConfig / RetryConfig 默认值
- 从环境变量读取模型配置
- 缺少 API Key 时的异常处理
- 主模型 / 副模型加载逻辑
"""

from __future__ import annotations

import pytest

from src.config.settings import (
    AppConfig,
    ModelConfig,
    RetryConfig,
    get_model_config,
    load_config,
)


# ============================================================
# ModelConfig 默认值测试
# ============================================================


def test_model_config_defaults() -> None:
    """ModelConfig 应使用默认超时与重试次数。"""
    config = ModelConfig(
        name="primary",
        base_url="https://api.deepseek.com/v1",
        api_key="test-key",
        model="deepseek-chat",
    )
    assert config.timeout == 60.0
    assert config.max_retries == 4


def test_model_config_custom_values() -> None:
    """ModelConfig 应支持自定义超时与重试次数。"""
    config = ModelConfig(
        name="primary",
        base_url="https://api.test.com/v1",
        api_key="test-key",
        model="test-model",
        timeout=120.0,
        max_retries=6,
    )
    assert config.timeout == 120.0
    assert config.max_retries == 6


# ============================================================
# RetryConfig 默认值测试
# ============================================================


def test_retry_config_defaults() -> None:
    """RetryConfig 应包含现有脚本中的瞬态错误标记。"""
    config = RetryConfig()
    assert config.max_attempts == 4
    assert config.base_delay == 2.0
    # 验证复用了现有脚本的错误标记
    assert "503" in config.transient_error_markers
    assert "Service is too busy" in config.transient_error_markers
    assert "transient_model_parse_failed" in config.transient_error_markers


# ============================================================
# get_model_config 测试
# ============================================================


def test_get_model_config_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """应从环境变量正确读取主模型配置。"""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.test.com/v1")
    monkeypatch.setenv("DEEPSEEK_DEFAULT_MODEL", "test-model")
    config = get_model_config("primary")
    assert config.api_key == "test-key"
    assert config.base_url == "https://api.test.com/v1"
    assert config.model == "test-model"
    assert config.name == "primary"


def test_get_model_config_uses_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """未设置 BASE_URL 和 MODEL 时应使用默认值。"""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.delenv("DEEPSEEK_DEFAULT_MODEL", raising=False)
    config = get_model_config("primary")
    assert config.base_url == "https://api.deepseek.com/v1"
    assert config.model == "deepseek-chat"


def test_get_model_config_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺少 API Key 时应抛出 RuntimeError。"""
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        get_model_config("primary")


def test_get_model_config_secondary(monkeypatch: pytest.MonkeyPatch) -> None:
    """应从 SECONDARY_ 前缀读取副模型配置。"""
    monkeypatch.setenv("DEEPSEEK_SECONDARY_API_KEY", "secondary-key")
    monkeypatch.setenv("DEEPSEEK_SECONDARY_BASE_URL", "https://api.secondary.com/v1")
    monkeypatch.setenv("DEEPSEEK_SECONDARY_DEFAULT_MODEL", "secondary-model")
    config = get_model_config("secondary")
    assert config.api_key == "secondary-key"
    assert config.base_url == "https://api.secondary.com/v1"
    assert config.model == "secondary-model"
    assert config.name == "secondary"


# ============================================================
# load_config 测试
# ============================================================


def test_load_config_primary_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """只配置主模型时，secondary_model 应为 None。"""
    # 屏蔽 load_env，防止 .env 文件中的高优先级变量干扰测试
    monkeypatch.setattr("src.config.settings.load_env", lambda: None)
    # 清除高优先级变量，确保回退到 DEEPSEEK_ 前缀
    for key in (
        "MODEL_API_KEY",
        "AGENTLY_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "HTTP_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "primary-key")
    monkeypatch.delenv("DEEPSEEK_SECONDARY_API_KEY", raising=False)
    config = load_config()
    assert config.primary_model.api_key == "primary-key"
    assert config.secondary_model is None


def test_load_config_with_secondary(monkeypatch: pytest.MonkeyPatch) -> None:
    """配置副模型时，应同时加载主模型与副模型。"""
    # 屏蔽 load_env，防止 .env 文件中的高优先级变量干扰测试
    monkeypatch.setattr("src.config.settings.load_env", lambda: None)
    # 清除高优先级变量，确保回退到 DEEPSEEK_ 前缀
    for key in (
        "MODEL_API_KEY",
        "AGENTLY_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "HTTP_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "primary-key")
    monkeypatch.setenv("DEEPSEEK_SECONDARY_API_KEY", "secondary-key")
    monkeypatch.setenv("DEEPSEEK_SECONDARY_BASE_URL", "https://api.secondary.com/v1")
    monkeypatch.setenv("DEEPSEEK_SECONDARY_DEFAULT_MODEL", "secondary-model")
    config = load_config()
    assert config.primary_model.api_key == "primary-key"
    assert config.secondary_model is not None
    assert config.secondary_model.api_key == "secondary-key"
    assert config.secondary_model.model == "secondary-model"


def test_load_config_includes_retry_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """load_config 返回的 AppConfig 应包含默认重试配置。"""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    config = load_config()
    assert config.retry.max_attempts == 4
    assert config.retry.base_delay == 2.0


# ============================================================
# AppConfig 数据结构测试
# ============================================================


def test_app_config_defaults() -> None:
    """AppConfig 应使用默认 RetryConfig，secondary_model 默认为 None。"""
    primary = ModelConfig(
        name="primary",
        base_url="https://api.test.com/v1",
        api_key="key",
        model="model",
    )
    config = AppConfig(primary_model=primary)
    assert config.retry.max_attempts == 4
    assert config.secondary_model is None
