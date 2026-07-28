"""模型 Provider 抽象层。

提供统一的 ModelProvider Protocol 与 ProviderRegistry，
支持 Agently / OpenAI / Anthropic / 通用 HTTP 四种内置 Provider，
并可扩展自定义 Provider。

模块构成：
- base: ModelProvider Protocol + ProviderRegistry + default_registry
- agently_provider: Agently 框架 Provider（DeepSeek 等）
- openai_provider: OpenAI SDK Provider（GPT 系列）
- anthropic_provider: Anthropic SDK Provider（Claude 系列）
- http_provider: 通用 OpenAI 兼容 HTTP Provider（国产大模型、第三方网关）

设计依据：
- 抽取靠模型，治理靠代码：Provider 实现封装具体 SDK，治理层只依赖 Protocol
- 延迟导入：OpenAI / Anthropic SDK 延迟到 complete() 时导入
- 零额外依赖：HTTP Provider 仅用标准库 urllib
- 配置驱动：ModelConfig.provider 字段决定使用哪个 Provider
"""

from src.model.providers.agently_provider import AgentlyProvider
from src.model.providers.anthropic_provider import AnthropicProvider
from src.model.providers.base import (
    ModelProvider,
    ProviderRegistry,
    default_registry,
)
from src.model.providers.http_provider import OpenAICompatibleProvider
from src.model.providers.openai_provider import OpenAIProvider

__all__ = [
    "ModelProvider",
    "ProviderRegistry",
    "default_registry",
    "AgentlyProvider",
    "OpenAIProvider",
    "AnthropicProvider",
    "OpenAICompatibleProvider",
]
