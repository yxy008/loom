"""配置加载模块：统一管理模型 API、API Key、超时与重试策略。

设计依据：
- 复用现有 scripts/08_integrated_workspace_case/run.py 中的 configure_model 逻辑
- 复用 scripts/ 中的 is_transient_model_error 与 run_model_request_with_retry 标记
- 支持主模型 + 副模型配置，为阶段二的模型路由与降级策略提供基础
- 遵循"抽取靠模型，治理靠代码"原则：环境变量由代码核对，不依赖模型

多 Provider 适配：
- ModelConfig.provider 字段决定使用哪个 Provider（agently/openai/anthropic/http）
- 配置加载支持双前缀：
  - 通用前缀：MODEL_PROVIDER / MODEL_API_KEY / MODEL_BASE_URL / MODEL_NAME
  - 按 Provider 前缀：OPENAI_API_KEY / ANTHROPIC_API_KEY / AGENTLY_API_KEY / HTTP_API_KEY
- 保留 DEEPSEEK_ 前缀作为 Agently Provider 的兼容配置
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


# ============================================================
# Provider 环境变量前缀映射
# ============================================================

# 各 Provider 对应的环境变量前缀
PROVIDER_ENV_PREFIXES: dict[str, str] = {
    "agently": "AGENTLY",
    "openai": "OPENAI",
    "anthropic": "ANTHROPIC",
    "http": "HTTP",
}

# 旧版 DEEPSEEK 前缀映射到 agently provider（向后兼容）
_LEGACY_DEEPSEEK_PREFIX = "DEEPSEEK"


@dataclass
class ModelConfig:
    """单个模型的配置。

    对应概念导论 L1 指导与上下文层：把模型接口参数外部化，
    使上层编排逻辑不直接耦合具体模型 API。

    属性说明：
    - provider: 模型 Provider 名称（agently/openai/anthropic/http），决定调用方式
    - name: 配置名称（用于日志与诊断，如 "primary" / "secondary"）
    - base_url: API 基础 URL
    - api_key: API Key
    - model: 模型名称（如 "deepseek-chat" / "gpt-4" / "claude-3-opus"）
    - timeout: 请求超时（秒）
    - max_retries: 最大重试次数
    """

    provider: str = "agently"
    name: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    timeout: float = 60.0
    max_retries: int = 4
    # 单次请求最大输出 token 数。0 表示不设置（用 API 默认值）。
    # 生成大型文件（如完整HTML游戏）时需要足够大的值，避免输出被截断。
    max_tokens: int = 16384


@dataclass
class RetryConfig:
    """重试策略配置。

    复用现有 is_transient_model_error 的错误标记，
    将"哪些错误可重试"这一确定性约束留在代码，不交给模型判断。
    """

    max_attempts: int = 4
    base_delay: float = 2.0
    transient_error_markers: tuple[str, ...] = (
        "503",
        "Service is too busy",
        "service_unavailable",
        "Expected response header Content-Type",
        "transient_model_parse_failed",
        "transient_tool_call_missing",
        "transient_tool_call_parse_failed",
    )


@dataclass
class AppConfig:
    """应用全局配置。

    primary_model 为主力模型，secondary_model 为可选的降级模型。
    当主模型不可用时，上层可按策略路由到副模型（对应 spec 的模型路由与降级 Requirement）。
    """

    primary_model: ModelConfig
    retry: RetryConfig = field(default_factory=RetryConfig)
    secondary_model: ModelConfig | None = None


def load_env() -> None:
    """从项目根目录向上查找并加载 .env 文件。

    沿用现有 configure_model 的查找逻辑：先当前目录，再逐级向上。
    使用 override=False，不覆盖已存在的环境变量。
    """
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    cwd = Path.cwd()
    for directory in (cwd, *cwd.parents):
        env_path = directory / ".env"
        if env_path.is_file():
            load_dotenv(env_path, override=False)
            break


def get_model_config(role: str = "primary") -> ModelConfig:
    """从环境变量读取模型配置（兼容旧版 DEEPSEEK_ 前缀）。

    保留原有逻辑，读取 DEEPSEEK_ 或 DEEPSEEK_SECONDARY_ 前缀的环境变量。
    新配置请优先使用 get_model_config_unified 或 get_model_config_by_provider。

    Args:
        role: 模型角色，primary 为主模型，secondary 为副模型。

    Returns:
        ModelConfig 实例（provider 固定为 agently）。

    Raises:
        RuntimeError: 当缺少必要的 API Key 时抛出。
    """
    prefix = "DEEPSEEK" if role == "primary" else f"DEEPSEEK_{role.upper()}"
    api_key = os.getenv(f"{prefix}_API_KEY")
    if not api_key:
        raise RuntimeError(
            f"需要 {prefix}_API_KEY（放在项目根目录 .env 或 shell 导出）。"
        )
    return ModelConfig(
        provider="agently",
        name=role,
        base_url=os.getenv(f"{prefix}_BASE_URL", "https://api.deepseek.com/v1"),
        api_key=api_key,
        model=os.getenv(f"{prefix}_DEFAULT_MODEL", "deepseek-chat"),
        timeout=float(os.getenv(f"{prefix}_TIMEOUT", "60.0")),
        max_retries=int(os.getenv(f"{prefix}_MAX_RETRIES", "4")),
        max_tokens=int(os.getenv(f"{prefix}_MAX_TOKENS", "16384")),
    )


def get_model_config_by_provider(provider: str, *, name: str = "primary") -> ModelConfig:
    """按 Provider 前缀读取模型配置。

    读取 {PROVIDER}_API_KEY / {PROVIDER}_BASE_URL / {PROVIDER}_MODEL 等环境变量。
    Provider 前缀映射见 PROVIDER_ENV_PREFIXES。

    Args:
        provider: Provider 名称（agently/openai/anthropic/http）。
        name: 配置名称（用于日志，如 "primary" / "secondary"）。

    Returns:
        ModelConfig 实例。

    Raises:
        RuntimeError: 当 Provider 未知或缺少 API Key 时。
    """
    provider_lower = provider.lower()
    if provider_lower not in PROVIDER_ENV_PREFIXES:
        raise RuntimeError(
            f"未知 Provider：{provider}。支持的 Provider：{list(PROVIDER_ENV_PREFIXES.keys())}"
        )
    prefix = PROVIDER_ENV_PREFIXES[provider_lower]
    api_key = os.getenv(f"{prefix}_API_KEY", "")
    if not api_key:
        raise RuntimeError(
            f"需要 {prefix}_API_KEY（放在项目根目录 .env 或 shell 导出）。"
        )
    return ModelConfig(
        provider=provider_lower,
        name=name,
        base_url=os.getenv(f"{prefix}_BASE_URL", ""),
        api_key=api_key,
        model=os.getenv(f"{prefix}_MODEL", ""),
        timeout=float(os.getenv(f"{prefix}_TIMEOUT", "60.0")),
        max_retries=int(os.getenv(f"{prefix}_MAX_RETRIES", "4")),
        max_tokens=int(os.getenv(f"{prefix}_MAX_TOKENS", "16384")),
    )


def get_model_config_unified(*, name: str = "primary") -> ModelConfig:
    """从通用前缀读取模型配置。

    读取 MODEL_PROVIDER / MODEL_API_KEY / MODEL_BASE_URL / MODEL_NAME 等环境变量。
    这是最简洁的配置方式，适合单模型场景。

    环境变量：
    - MODEL_PROVIDER: Provider 名称（默认 agently）
    - MODEL_API_KEY: API Key（必填）
    - MODEL_BASE_URL: API 基础 URL
    - MODEL_NAME: 模型名称
    - MODEL_TIMEOUT: 超时（秒，默认 60）
    - MODEL_MAX_RETRIES: 最大重试次数（默认 4）

    Args:
        name: 配置名称（用于日志）。

    Returns:
        ModelConfig 实例。

    Raises:
        RuntimeError: 当缺少 MODEL_API_KEY 时。
    """
    api_key = os.getenv("MODEL_API_KEY", "")
    if not api_key:
        raise RuntimeError(
            "需要 MODEL_API_KEY（放在项目根目录 .env 或 shell 导出）。"
        )
    provider = os.getenv("MODEL_PROVIDER", "agently").lower()
    return ModelConfig(
        provider=provider,
        name=name,
        base_url=os.getenv("MODEL_BASE_URL", ""),
        api_key=api_key,
        model=os.getenv("MODEL_NAME", ""),
        timeout=float(os.getenv("MODEL_TIMEOUT", "60.0")),
        max_retries=int(os.getenv("MODEL_MAX_RETRIES", "4")),
        max_tokens=int(os.getenv("MODEL_MAX_TOKENS", "16384")),
    )


def load_config() -> AppConfig:
    """加载应用配置。

    加载优先级：
    1. 通用前缀 MODEL_*（若存在 MODEL_API_KEY）
    2. 按 Provider 前缀 {PROVIDER}_*（若任意 Provider 的 API_KEY 存在）
    3. 兼容旧版 DEEPSEEK_* 前缀

    副模型加载：
    - 通用前缀：MODEL_SECONDARY_API_KEY + MODEL_SECONDARY_PROVIDER 等
    - 按 Provider 前缀：检查各 Provider 的 _API_KEY 是否存在
    - 兼容旧版：DEEPSEEK_SECONDARY_API_KEY

    Returns:
        AppConfig 实例。
    """
    load_env()

    # === 主模型加载 ===
    primary = _load_primary_config()

    # === 副模型加载 ===
    secondary = _load_secondary_config()

    return AppConfig(primary_model=primary, secondary_model=secondary)


def _load_primary_config() -> ModelConfig:
    """加载主模型配置（按优先级尝试三种方式）。"""
    # 优先级 1：通用前缀
    if os.getenv("MODEL_API_KEY"):
        return get_model_config_unified(name="primary")

    # 优先级 2：按 Provider 前缀
    for provider, prefix in PROVIDER_ENV_PREFIXES.items():
        if os.getenv(f"{prefix}_API_KEY"):
            return get_model_config_by_provider(provider, name="primary")

    # 优先级 3：兼容旧版 DEEPSEEK_ 前缀
    return get_model_config("primary")


def _load_secondary_config() -> ModelConfig | None:
    """加载副模型配置（可选）。

    副模型环境变量：
    - 通用前缀：MODEL_SECONDARY_PROVIDER / MODEL_SECONDARY_API_KEY 等
    - 按 Provider 前缀：副模型不自动检测，需通过 MODEL_SECONDARY_* 显式指定
    - 兼容旧版：DEEPSEEK_SECONDARY_API_KEY

    Returns:
        副模型配置，未配置时返回 None。
    """
    # 通用前缀副模型
    secondary_api_key = os.getenv("MODEL_SECONDARY_API_KEY", "")
    if secondary_api_key:
        provider = os.getenv("MODEL_SECONDARY_PROVIDER", "agently").lower()
        return ModelConfig(
            provider=provider,
            name="secondary",
            base_url=os.getenv("MODEL_SECONDARY_BASE_URL", ""),
            api_key=secondary_api_key,
            model=os.getenv("MODEL_SECONDARY_NAME", ""),
            timeout=float(os.getenv("MODEL_SECONDARY_TIMEOUT", "60.0")),
            max_retries=int(os.getenv("MODEL_SECONDARY_MAX_RETRIES", "4")),
            max_tokens=int(os.getenv("MODEL_SECONDARY_MAX_TOKENS", "16384")),
        )

    # 兼容旧版 DEEPSEEK_SECONDARY_
    if os.getenv("DEEPSEEK_SECONDARY_API_KEY"):
        return get_model_config("secondary")

    return None


def configure_agently(config: AppConfig) -> None:
    """配置 Agently 框架的模型设置。

    沿用现有 configure_model 的 Agently.set_settings 调用方式，
    将主模型配置注入 Agently 的 OpenAICompatible 接口。

    Args:
        config: 应用全局配置。
    """
    from agently import Agently

    Agently.set_settings(
        "OpenAICompatible",
        {
            "base_url": config.primary_model.base_url,
            "api_key": config.primary_model.api_key,
            "model": config.primary_model.model,
        },
    )
