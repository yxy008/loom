"""配置层：统一管理模型 API、API Key、超时与重试策略。

复用现有 scripts/ 中的 configure_model 和 run_model_request_with_retry 逻辑，
将其封装为正式的可配置模块，使上层编排逻辑不直接耦合具体模型 API。

多 Provider 配置：
- 通用前缀：MODEL_PROVIDER / MODEL_API_KEY / MODEL_BASE_URL / MODEL_NAME
- 按 Provider 前缀：AGENTLY_* / OPENAI_* / ANTHROPIC_* / HTTP_*
- 兼容旧版：DEEPSEEK_* 前缀（映射到 agently provider）
"""

from src.config.settings import (
    PROVIDER_ENV_PREFIXES,
    AppConfig,
    ModelConfig,
    RetryConfig,
    configure_agently,
    get_model_config,
    get_model_config_by_provider,
    get_model_config_unified,
    load_config,
    load_env,
)

__all__ = [
    "PROVIDER_ENV_PREFIXES",
    "AppConfig",
    "ModelConfig",
    "RetryConfig",
    "configure_agently",
    "get_model_config",
    "get_model_config_by_provider",
    "get_model_config_unified",
    "load_config",
    "load_env",
]
