"""模型调用客户端：通过 Provider 抽象层调用任意模型。

复用现有 scripts/ 中的 run_model_request_with_retry 和 is_transient_model_error，
将其封装为正式的可测试模块。

设计依据：
- 瞬态错误标记复用现有脚本（503、service_unavailable 等）
- 重试策略使用线性退避（base_delay * attempt 秒）
- 结构化输出校验由代码完成，不依赖模型自觉（T4 独立控制）
- 通过 ProviderRegistry 支持 Agently / OpenAI / Anthropic / 通用 HTTP 多模型自由适配
- ModelClient 不直接耦合具体 SDK，只依赖 ModelProvider Protocol
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from src.config.settings import AppConfig, RetryConfig, configure_agently
from src.model.providers import (
    ModelProvider,
    ProviderRegistry,
    default_registry,
)
from src.model.types import ModelRequest, ModelResponse

T = TypeVar("T")


def is_transient_error(error: Exception, retry_config: RetryConfig) -> bool:
    """判断错误是否为可重试的瞬态错误。

    复用现有脚本的错误标记，将"哪些错误可重试"这一确定性约束留在代码。

    Args:
        error: 捕获的异常。
        retry_config: 重试策略配置。

    Returns:
        True 表示可重试，False 表示不可重试。
    """
    message = str(error)
    return any(marker in message for marker in retry_config.transient_error_markers)


async def run_with_retry(
    call: Callable[[], Awaitable[T]],
    retry_config: RetryConfig,
) -> T:
    """带重试的异步调用。

    复用现有 run_model_request_with_retry 的逻辑：
    线性退避（base_delay * attempt 秒），最多 max_attempts 次。

    Args:
        call: 异步调用工厂。
        retry_config: 重试策略配置。

    Returns:
        调用结果。

    Raises:
        最后一次重试仍失败时抛出原始异常。
    """
    for attempt in range(1, retry_config.max_attempts + 1):
        try:
            return await call()
        except Exception as error:
            if attempt >= retry_config.max_attempts or not is_transient_error(
                error, retry_config
            ):
                raise
            await asyncio.sleep(retry_config.base_delay * attempt)
    raise RuntimeError("unreachable retry state")


class ModelClient:
    """模型调用客户端。

    通过 ProviderRegistry 查找对应 Provider 执行模型请求，
    不直接耦合具体 SDK。支持 Agently / OpenAI / Anthropic / 通用 HTTP。

    上层编排逻辑通过 ModelRequest 描述请求，通过 ModelResponse 消费结果。
    结构化输出校验在代码层完成（_validate_result），
    不依赖模型自觉返回正确格式（对应 T4 独立控制）。

    使用示例：
        # 使用默认注册表
        client = ModelClient(config)

        # 使用自定义注册表
        registry = ProviderRegistry()
        registry.register("http", OpenAICompatibleProvider())
        client = ModelClient(config, registry=registry)

        # 发起请求
        req = ModelRequest(input="你好", model_role="primary")
        response = await client.request(req)
    """

    def __init__(
        self,
        config: AppConfig,
        *,
        registry: ProviderRegistry | None = None,
    ):
        """初始化客户端。

        Args:
            config: 应用全局配置。
            registry: Provider 注册表，None 时使用默认注册表
                （含 agently/openai/anthropic/http 四个内置 Provider）。
        """
        self.config = config
        self._registry = registry or default_registry()
        # 兼容旧版：若主模型为 agently provider，仍需配置 Agently 全局设置
        if config.primary_model.provider == "agently":
            configure_agently(config)

    @property
    def registry(self) -> ProviderRegistry:
        """返回 Provider 注册表。"""
        return self._registry

    async def request(self, req: ModelRequest) -> ModelResponse:
        """发送模型请求，返回结构化响应。

        通过 ProviderRegistry 查找对应 Provider 执行请求，
        复用 run_with_retry 处理瞬态错误。
        请求失败时返回 is_valid=False 的 ModelResponse，不抛出异常。

        Args:
            req: 模型请求对象。

        Returns:
            模型响应对象。
        """
        # 选择模型配置（主模型或副模型）
        model_config = self._select_model_config(req)

        # 查找 Provider
        try:
            provider = self._registry.get(model_config.provider)
        except KeyError as error:
            return ModelResponse(
                content=None,
                is_valid=False,
                error=str(error),
            )

        async def call() -> Any:
            result = await provider.complete(req, model_config)
            if not self._validate_result(result, req):
                raise RuntimeError(
                    "transient_model_parse_failed: model returned invalid structure"
                )
            return result

        try:
            result = await run_with_retry(call, self.config.retry)
            # 读取 provider 暴露的 token 用量（若有），传播到 ModelResponse.usage
            usage = getattr(provider, "last_usage", None)
            return ModelResponse(
                content=result, is_valid=True, raw=result, usage=usage
            )
        except Exception as error:
            return ModelResponse(content=None, is_valid=False, error=str(error))

    def _select_model_config(self, req: ModelRequest):
        """根据请求的 model_role 选择模型配置。

        Args:
            req: 模型请求对象。

        Returns:
            对应角色的 ModelConfig。
        """
        if req.model_role == "secondary" and self.config.secondary_model is not None:
            return self.config.secondary_model
        return self.config.primary_model

    async def stream_request(
        self,
        req: ModelRequest,
        *,
        on_token: Callable[[str], None] | None = None,
    ) -> ModelResponse:
        """流式模型请求。

        若 provider 支持 stream()，实时通过 on_token 回调输出文本 chunk，
        流式结束后返回完整 ModelResponse。若 provider 不支持 stream()，
        fallback 到阻塞 request()。

        Args:
            req: 模型请求对象。
            on_token: 文本 chunk 回调，None 时不流式输出（但仍用 stream 路径）。

        Returns:
            模型响应对象。
        """
        # 选择模型配置（复用 _select_model_config）
        model_config = self._select_model_config(req)

        # 查找 Provider
        try:
            provider = self._registry.get(model_config.provider)
        except KeyError as error:
            return ModelResponse(
                content=None,
                is_valid=False,
                error=str(error),
            )

        # 检查 provider 是否支持 stream()
        if not hasattr(provider, "stream"):
            # fallback 到阻塞 request()
            return await self.request(req)

        try:
            async for chunk in provider.stream(req, model_config):
                if on_token is not None and chunk:
                    on_token(chunk)
            # 流式结束后读取完整结果与用量
            result = getattr(provider, "last_stream_result", None)
            usage = getattr(provider, "last_usage", None)
            if not self._validate_result(result, req):
                return ModelResponse(
                    content=None,
                    is_valid=False,
                    error="transient_model_parse_failed: stream returned invalid structure",
                )
            return ModelResponse(
                content=result, is_valid=True, raw=result, usage=usage
            )
        except Exception as error:
            # 流式不重试（重试语义复杂），异常直接返回 is_valid=False
            return ModelResponse(content=None, is_valid=False, error=str(error))

    def _validate_result(self, result: Any, req: ModelRequest) -> bool:
        """验证模型返回结果的结构。

        当请求指定了 output_schema 时，检查结果是否为 dict 且包含必要字段。
        这是确定性校验，不依赖模型自觉（T4）。

        Args:
            result: 模型返回结果。
            req: 原始请求对象。

        Returns:
            True 表示结构有效，False 表示无效。
        """
        if req.output_schema is None:
            return True
        if not isinstance(result, dict):
            return False
        # 检查 schema 中的顶层字段是否存在
        for key in req.output_schema:
            if key not in result:
                return False
        return True
