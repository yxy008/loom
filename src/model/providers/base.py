"""模型 Provider 抽象层基础。

定义统一的 ModelProvider Protocol 与 ProviderRegistry，
使上层 ModelClient 不直接耦合具体模型 SDK，可自由切换 Provider。

设计依据：
- 抽取靠模型，治理靠代码：Provider 实现封装具体 SDK 调用，治理层只依赖 Protocol
- 延迟导入：OpenAI / Anthropic 等 SDK 延迟到 complete() 时导入，未安装时给出清晰错误
- 注册制扩展：第三方可通过 ProviderRegistry.register 注入自定义 Provider
- 配置驱动选择：ModelConfig.provider 字段决定使用哪个 Provider
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from src.config.settings import ModelConfig
from src.model.types import ModelRequest


# ============================================================
# ModelProvider Protocol
# ============================================================


@runtime_checkable
class ModelProvider(Protocol):
    """模型 Provider 协议。

    所有具体 Provider（Agently / OpenAI / Anthropic / HTTP）实现此协议。
    输入 ModelRequest + ModelConfig，输出原始结果（dict 或 str）。
    结构化校验由 ModelClient 完成，Provider 只负责调用。

    属性说明：
    - name: Provider 名称（如 "agently" / "openai" / "anthropic" / "http"）
    """

    name: str

    async def complete(self, req: ModelRequest, config: ModelConfig) -> object:
        """执行模型请求，返回原始结果。

        Args:
            req: 模型请求对象（含 input / instructions / output_schema 等）。
            config: 模型配置（含 base_url / api_key / model 等）。

        Returns:
            原始结果（dict 或 str），由 ModelClient 进行结构化校验。

        Raises:
            ImportError: 当所需 SDK 未安装时。
            RuntimeError: 当调用失败时。
        """
        ...


# ============================================================
# ProviderRegistry
# ============================================================


class ProviderRegistry:
    """Provider 注册表。

    管理多个 Provider 实例，按名称查找。
    支持运行时注册自定义 Provider，便于扩展。

    使用示例：
        registry = ProviderRegistry()
        registry.register("agently", AgentlyProvider())
        registry.register("openai", OpenAIProvider())

        provider = registry.get("openai")
        result = await provider.complete(req, config)
    """

    def __init__(self) -> None:
        """初始化空注册表。"""
        self._providers: dict[str, ModelProvider] = {}

    def register(self, name: str, provider: ModelProvider) -> None:
        """注册 Provider。

        若同名 Provider 已存在，覆盖旧实例。

        Args:
            name: Provider 名称（小写，如 "openai"）。
            provider: Provider 实例。
        """
        self._providers[name.lower()] = provider

    def unregister(self, name: str) -> None:
        """注销 Provider。

        Args:
            name: Provider 名称。
        """
        self._providers.pop(name.lower(), None)

    def get(self, name: str) -> ModelProvider:
        """按名称获取 Provider。

        Args:
            name: Provider 名称。

        Returns:
            Provider 实例。

        Raises:
            KeyError: 当 Provider 未注册时。
        """
        key = name.lower()
        if key not in self._providers:
            raise KeyError(
                f"Provider '{name}' 未注册。已注册：{self.registered()}"
            )
        return self._providers[key]

    def has(self, name: str) -> bool:
        """判断 Provider 是否已注册。"""
        return name.lower() in self._providers

    def registered(self) -> list[str]:
        """返回已注册的 Provider 名称列表。"""
        return sorted(self._providers.keys())

    def clear(self) -> None:
        """清空所有 Provider。"""
        self._providers.clear()


# ============================================================
# 默认注册表工厂
# ============================================================


def default_registry() -> ProviderRegistry:
    """创建默认注册表，注册所有内置 Provider。

    Returns:
        包含 agently / openai / anthropic / http 四个内置 Provider 的注册表。
    """
    from src.model.providers.agently_provider import AgentlyProvider
    from src.model.providers.anthropic_provider import AnthropicProvider
    from src.model.providers.http_provider import OpenAICompatibleProvider
    from src.model.providers.openai_provider import OpenAIProvider

    registry = ProviderRegistry()
    registry.register("agently", AgentlyProvider())
    registry.register("openai", OpenAIProvider())
    registry.register("anthropic", AnthropicProvider())
    registry.register("http", OpenAICompatibleProvider())
    return registry
