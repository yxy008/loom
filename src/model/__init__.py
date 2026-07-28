"""模型交互抽象层。

封装结构化输出、Function Calling 和模型路由，
使上层编排逻辑（Agent Loop、调度器）不直接耦合具体模型 API。

对应概念导论六组能力面中的"请求、输出与决策"。

多 Provider 适配：
- ModelProvider Protocol：统一模型调用接口
- ProviderRegistry：注册与查找 Provider
- 内置 Provider：Agently / OpenAI / Anthropic / 通用 HTTP
- 配置驱动：ModelConfig.provider 字段决定使用哪个 Provider
"""

from src.model.client import ModelClient, is_transient_error, run_with_retry
from src.model.providers import (
    AgentlyProvider,
    AnthropicProvider,
    ModelProvider,
    OpenAICompatibleProvider,
    OpenAIProvider,
    ProviderRegistry,
    default_registry,
)
from src.model.router import ModelRouter
from src.model.types import ModelRequest, ModelResponse

__all__ = [
    "ModelClient",
    "ModelRouter",
    "ModelRequest",
    "ModelResponse",
    "is_transient_error",
    "run_with_retry",
    "ModelProvider",
    "ProviderRegistry",
    "default_registry",
    "AgentlyProvider",
    "OpenAIProvider",
    "AnthropicProvider",
    "OpenAICompatibleProvider",
]
