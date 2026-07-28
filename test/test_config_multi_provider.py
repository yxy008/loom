"""配置层多 Provider 加载测试用例。

覆盖 src/config/settings.py 新增的多 Provider 配置函数：
- get_model_config_unified：通用前缀 MODEL_*
- get_model_config_by_provider：按 Provider 前缀
- load_config 加载优先级：通用前缀 > Provider 前缀 > DEEPSEEK_
- 副模型加载
- PROVIDER_ENV_PREFIXES 常量
- ModelConfig.provider 字段默认值

不修改现有 test_config.py，独立测试新增功能。
"""

from __future__ import annotations

import pytest

from src.config.settings import (
    PROVIDER_ENV_PREFIXES,
    ModelConfig,
    get_model_config,
    get_model_config_by_provider,
    get_model_config_unified,
    load_config,
)


# ============================================================
# PROVIDER_ENV_PREFIXES 常量测试
# ============================================================


class TestProviderEnvPrefixes:
    """Provider 环境变量前缀映射测试。"""

    def test_contains_four_providers(self) -> None:
        """应包含 4 个内置 Provider 的前缀映射。"""
        assert "agently" in PROVIDER_ENV_PREFIXES
        assert "openai" in PROVIDER_ENV_PREFIXES
        assert "anthropic" in PROVIDER_ENV_PREFIXES
        assert "http" in PROVIDER_ENV_PREFIXES

    def test_prefix_values(self) -> None:
        """前缀值正确。"""
        assert PROVIDER_ENV_PREFIXES["agently"] == "AGENTLY"
        assert PROVIDER_ENV_PREFIXES["openai"] == "OPENAI"
        assert PROVIDER_ENV_PREFIXES["anthropic"] == "ANTHROPIC"
        assert PROVIDER_ENV_PREFIXES["http"] == "HTTP"


# ============================================================
# ModelConfig provider 字段测试
# ============================================================


class TestModelConfigProviderField:
    """ModelConfig.provider 字段测试。"""

    def test_default_provider_is_agently(self) -> None:
        """默认 provider 应为 agently（向后兼容）。"""
        config = ModelConfig(
            name="primary",
            base_url="https://api.test.com",
            api_key="key",
            model="model",
        )
        assert config.provider == "agently"

    def test_custom_provider(self) -> None:
        """应支持自定义 provider。"""
        config = ModelConfig(
            provider="openai",
            name="primary",
            base_url="https://api.openai.com/v1",
            api_key="key",
            model="gpt-4",
        )
        assert config.provider == "openai"

    def test_provider_http(self) -> None:
        """应支持 http provider。"""
        config = ModelConfig(
            provider="http",
            name="qwen",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            api_key="key",
            model="qwen-plus",
        )
        assert config.provider == "http"


# ============================================================
# get_model_config_unified 测试
# ============================================================


class TestGetModelConfigUnified:
    """通用前缀配置加载测试。"""

    def test_load_from_model_prefix(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """应从 MODEL_* 前缀加载配置。"""
        monkeypatch.setenv("MODEL_PROVIDER", "openai")
        monkeypatch.setenv("MODEL_API_KEY", "sk-openai-xxx")
        monkeypatch.setenv("MODEL_BASE_URL", "https://api.openai.com/v1")
        monkeypatch.setenv("MODEL_NAME", "gpt-4")

        config = get_model_config_unified(name="primary")
        assert config.provider == "openai"
        assert config.api_key == "sk-openai-xxx"
        assert config.base_url == "https://api.openai.com/v1"
        assert config.model == "gpt-4"
        assert config.name == "primary"

    def test_default_provider_when_not_set(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """未设置 MODEL_PROVIDER 时默认为 agently。"""
        monkeypatch.setenv("MODEL_API_KEY", "key")
        monkeypatch.delenv("MODEL_PROVIDER", raising=False)

        config = get_model_config_unified()
        assert config.provider == "agently"

    def test_provider_case_insensitive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """MODEL_PROVIDER 大小写不敏感。"""
        monkeypatch.setenv("MODEL_API_KEY", "key")
        monkeypatch.setenv("MODEL_PROVIDER", "OPENAI")

        config = get_model_config_unified()
        assert config.provider == "openai"

    def test_missing_api_key_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """缺少 MODEL_API_KEY 时抛出 RuntimeError。"""
        monkeypatch.delenv("MODEL_API_KEY", raising=False)
        with pytest.raises(RuntimeError, match="MODEL_API_KEY"):
            get_model_config_unified()

    def test_custom_timeout_and_retries(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """应支持自定义超时与重试次数。"""
        monkeypatch.setenv("MODEL_API_KEY", "key")
        monkeypatch.setenv("MODEL_TIMEOUT", "120.0")
        monkeypatch.setenv("MODEL_MAX_RETRIES", "6")

        config = get_model_config_unified()
        assert config.timeout == 120.0
        assert config.max_retries == 6


# ============================================================
# get_model_config_by_provider 测试
# ============================================================


class TestGetModelConfigByProvider:
    """按 Provider 前缀配置加载测试。"""

    def test_load_openai_prefix(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """应从 OPENAI_* 前缀加载。"""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-xxx")
        monkeypatch.setenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        monkeypatch.setenv("OPENAI_MODEL", "gpt-4")

        config = get_model_config_by_provider("openai", name="primary")
        assert config.provider == "openai"
        assert config.api_key == "sk-openai-xxx"
        assert config.base_url == "https://api.openai.com/v1"
        assert config.model == "gpt-4"

    def test_load_anthropic_prefix(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """应从 ANTHROPIC_* 前缀加载。"""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-xxx")
        monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
        monkeypatch.setenv("ANTHROPIC_MODEL", "claude-3-opus")

        config = get_model_config_by_provider("anthropic")
        assert config.provider == "anthropic"
        assert config.api_key == "sk-ant-xxx"
        assert config.model == "claude-3-opus"

    def test_load_http_prefix(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """应从 HTTP_* 前缀加载（国产大模型）。"""
        monkeypatch.setenv("HTTP_API_KEY", "sk-qwen-xxx")
        monkeypatch.setenv("HTTP_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
        monkeypatch.setenv("HTTP_MODEL", "qwen-plus")

        config = get_model_config_by_provider("http")
        assert config.provider == "http"
        assert config.api_key == "sk-qwen-xxx"
        assert config.model == "qwen-plus"

    def test_load_agently_prefix(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """应从 AGENTLY_* 前缀加载。"""
        monkeypatch.setenv("AGENTLY_API_KEY", "sk-agently-xxx")
        monkeypatch.setenv("AGENTLY_BASE_URL", "https://api.deepseek.com/v1")
        monkeypatch.setenv("AGENTLY_MODEL", "deepseek-chat")

        config = get_model_config_by_provider("agently")
        assert config.provider == "agently"
        assert config.api_key == "sk-agently-xxx"

    def test_unknown_provider_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """未知 Provider 应抛出 RuntimeError。"""
        with pytest.raises(RuntimeError, match="未知 Provider"):
            get_model_config_by_provider("nonexistent")

    def test_missing_api_key_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """缺少 API_KEY 时抛出 RuntimeError。"""
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
            get_model_config_by_provider("openai")

    def test_provider_case_insensitive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Provider 名称大小写不敏感。"""
        monkeypatch.setenv("OPENAI_API_KEY", "key")
        config = get_model_config_by_provider("OpenAI")
        assert config.provider == "openai"


# ============================================================
# load_config 加载优先级测试
# ============================================================


class TestLoadConfigPriority:
    """load_config 加载优先级测试。"""

    def test_priority_unified_over_provider(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """通用前缀优先于 Provider 前缀。"""
        # 同时设置通用前缀和 Provider 前缀
        monkeypatch.setenv("MODEL_PROVIDER", "anthropic")
        monkeypatch.setenv("MODEL_API_KEY", "model-key")
        monkeypatch.setenv("MODEL_BASE_URL", "https://api.anthropic.com")
        monkeypatch.setenv("MODEL_NAME", "claude-3")

        monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
        monkeypatch.setenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        monkeypatch.setenv("OPENAI_MODEL", "gpt-4")

        config = load_config()
        # 应优先使用通用前缀
        assert config.primary_model.provider == "anthropic"
        assert config.primary_model.api_key == "model-key"
        assert config.primary_model.model == "claude-3"

    def test_priority_provider_over_deepseek(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Provider 前缀优先于 DEEPSEEK_ 前缀。"""
        # 屏蔽 load_env，防止 .env 文件中的变量干扰优先级测试
        monkeypatch.setattr("src.config.settings.load_env", lambda: None)
        # 不设 MODEL_*，设 OPENAI_* 和 DEEPSEEK_*
        monkeypatch.delenv("MODEL_API_KEY", raising=False)
        monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
        monkeypatch.setenv("OPENAI_MODEL", "gpt-4")
        monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-key")
        monkeypatch.setenv("DEEPSEEK_DEFAULT_MODEL", "deepseek-chat")

        config = load_config()
        # 应优先使用 OPENAI_*
        assert config.primary_model.provider == "openai"
        assert config.primary_model.api_key == "openai-key"

    def test_fallback_to_deepseek(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """无通用前缀和 Provider 前缀时回退到 DEEPSEEK_。"""
        # 屏蔽 load_env，防止 .env 文件中的变量干扰优先级测试
        monkeypatch.setattr("src.config.settings.load_env", lambda: None)
        monkeypatch.delenv("MODEL_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("AGENTLY_API_KEY", raising=False)
        monkeypatch.delenv("HTTP_API_KEY", raising=False)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-key")
        monkeypatch.setenv("DEEPSEEK_DEFAULT_MODEL", "deepseek-chat")

        config = load_config()
        # 应回退到 DEEPSEEK_，provider 为 agently
        assert config.primary_model.provider == "agently"
        assert config.primary_model.api_key == "deepseek-key"
        assert config.primary_model.model == "deepseek-chat"

    def test_provider_prefix_order(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """多个 Provider 前缀同时存在时，按 PROVIDER_ENV_PREFIXES 顺序加载。"""
        # 屏蔽 load_env，防止 .env 文件中的变量干扰优先级测试
        monkeypatch.setattr("src.config.settings.load_env", lambda: None)
        monkeypatch.delenv("MODEL_API_KEY", raising=False)
        # agently 在 PROVIDER_ENV_PREFIXES 中排第一
        monkeypatch.setenv("AGENTLY_API_KEY", "agently-key")
        monkeypatch.setenv("OPENAI_API_KEY", "openai-key")

        config = load_config()
        # 应优先使用 AGENTLY_*
        assert config.primary_model.provider == "agently"
        assert config.primary_model.api_key == "agently-key"


# ============================================================
# 副模型加载测试
# ============================================================


class TestSecondaryModelLoading:
    """副模型加载测试。"""

    def test_secondary_from_unified_prefix(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """通用前缀副模型加载。"""
        monkeypatch.setenv("MODEL_API_KEY", "primary-key")
        monkeypatch.setenv("MODEL_PROVIDER", "openai")
        monkeypatch.setenv("MODEL_SECONDARY_API_KEY", "secondary-key")
        monkeypatch.setenv("MODEL_SECONDARY_PROVIDER", "anthropic")
        monkeypatch.setenv("MODEL_SECONDARY_NAME", "claude-3")

        config = load_config()
        assert config.secondary_model is not None
        assert config.secondary_model.provider == "anthropic"
        assert config.secondary_model.api_key == "secondary-key"
        assert config.secondary_model.model == "claude-3"

    def test_secondary_from_deepseek_legacy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """兼容旧版 DEEPSEEK_SECONDARY_ 前缀。"""
        monkeypatch.setenv("DEEPSEEK_API_KEY", "primary-key")
        monkeypatch.delenv("MODEL_API_KEY", raising=False)
        monkeypatch.delenv("MODEL_SECONDARY_API_KEY", raising=False)
        monkeypatch.setenv("DEEPSEEK_SECONDARY_API_KEY", "secondary-key")
        monkeypatch.setenv("DEEPSEEK_SECONDARY_DEFAULT_MODEL", "secondary-model")

        config = load_config()
        assert config.secondary_model is not None
        assert config.secondary_model.api_key == "secondary-key"
        assert config.secondary_model.model == "secondary-model"

    def test_no_secondary(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """未配置副模型时 secondary_model 为 None。"""
        monkeypatch.setenv("DEEPSEEK_API_KEY", "primary-key")
        monkeypatch.delenv("MODEL_API_KEY", raising=False)
        monkeypatch.delenv("MODEL_SECONDARY_API_KEY", raising=False)
        monkeypatch.delenv("DEEPSEEK_SECONDARY_API_KEY", raising=False)

        config = load_config()
        assert config.secondary_model is None

    def test_secondary_default_provider(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """副模型未指定 provider 时默认为 agently。"""
        monkeypatch.setenv("MODEL_API_KEY", "primary-key")
        monkeypatch.setenv("MODEL_SECONDARY_API_KEY", "secondary-key")
        monkeypatch.delenv("MODEL_SECONDARY_PROVIDER", raising=False)

        config = load_config()
        assert config.secondary_model is not None
        assert config.secondary_model.provider == "agently"


# ============================================================
# 多模型混合配置场景测试
# ============================================================


class TestMixedModelScenarios:
    """多模型混合配置场景测试。"""

    def test_primary_openai_secondary_anthropic(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """主模型 OpenAI + 副模型 Anthropic。"""
        monkeypatch.setenv("MODEL_PROVIDER", "openai")
        monkeypatch.setenv("MODEL_API_KEY", "openai-key")
        monkeypatch.setenv("MODEL_BASE_URL", "https://api.openai.com/v1")
        monkeypatch.setenv("MODEL_NAME", "gpt-4")

        monkeypatch.setenv("MODEL_SECONDARY_PROVIDER", "anthropic")
        monkeypatch.setenv("MODEL_SECONDARY_API_KEY", "anthropic-key")
        monkeypatch.setenv("MODEL_SECONDARY_BASE_URL", "https://api.anthropic.com")
        monkeypatch.setenv("MODEL_SECONDARY_NAME", "claude-3-opus")

        config = load_config()
        assert config.primary_model.provider == "openai"
        assert config.primary_model.model == "gpt-4"
        assert config.secondary_model is not None
        assert config.secondary_model.provider == "anthropic"
        assert config.secondary_model.model == "claude-3-opus"

    def test_primary_http_secondary_openai(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """主模型国产大模型（HTTP）+ 副模型 OpenAI。"""
        monkeypatch.setenv("MODEL_PROVIDER", "http")
        monkeypatch.setenv("MODEL_API_KEY", "qwen-key")
        monkeypatch.setenv("MODEL_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
        monkeypatch.setenv("MODEL_NAME", "qwen-plus")

        monkeypatch.setenv("MODEL_SECONDARY_PROVIDER", "openai")
        monkeypatch.setenv("MODEL_SECONDARY_API_KEY", "openai-key")
        monkeypatch.setenv("MODEL_SECONDARY_NAME", "gpt-4")

        config = load_config()
        assert config.primary_model.provider == "http"
        assert config.primary_model.model == "qwen-plus"
        assert config.secondary_model is not None
        assert config.secondary_model.provider == "openai"

    def test_legacy_deepseek_still_works(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """旧版 DEEPSEEK_ 前缀配置仍可正常加载。"""
        # 屏蔽 load_env，防止 .env 文件中的变量干扰测试
        monkeypatch.setattr("src.config.settings.load_env", lambda: None)
        monkeypatch.delenv("MODEL_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("AGENTLY_API_KEY", raising=False)
        monkeypatch.delenv("HTTP_API_KEY", raising=False)

        monkeypatch.setenv("DEEPSEEK_API_KEY", "legacy-key")
        monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
        monkeypatch.setenv("DEEPSEEK_DEFAULT_MODEL", "deepseek-chat")

        config = load_config()
        # 旧版配置应正常加载
        assert config.primary_model.provider == "agently"
        assert config.primary_model.api_key == "legacy-key"
        assert config.primary_model.base_url == "https://api.deepseek.com/v1"
        assert config.primary_model.model == "deepseek-chat"
