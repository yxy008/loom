"""通用 OpenAI 兼容 HTTP Provider。

通过标准库 urllib 实现 OpenAI 兼容协议的 HTTP 调用，
无需任何额外 SDK，可适配所有 OpenAI 兼容服务。

适用场景：
- 国产大模型：通义千问、智谱 GLM、月之暗面 Kimi、百度文心、讯飞星火等
- 第三方网关：OneAPI、LiteLLM、vLLM、OpenRouter 等
- 自建服务：任何兼容 OpenAI /v1/chat/completions 协议的服务

设计依据：
- 零额外依赖：仅用标准库 urllib + asyncio.to_thread
- OpenAI 兼容协议：POST /v1/chat/completions，Bearer 鉴权
- 结构化输出：通过 response_format=json_object 或 system prompt 引导
- 错误码处理：4xx 不重试，5xx 由上层 ModelClient 重试
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from src.config.settings import ModelConfig
from src.model.types import ModelRequest


class OpenAICompatibleProvider:
    """通用 OpenAI 兼容 HTTP Provider。

    通过标准库 urllib 调用 OpenAI 兼容协议接口，
    可适配所有遵循 /v1/chat/completions 协议的服务。

    使用示例：
        # 通义千问
        config = ModelConfig(
            provider="http",
            name="qwen",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            api_key="sk-xxx",
            model="qwen-plus",
        )

        # 智谱 GLM
        config = ModelConfig(
            provider="http",
            name="glm",
            base_url="https://open.bigmodel.cn/api/paas/v4",
            api_key="xxx.xxx",
            model="glm-4",
        )

        # 本地 vLLM
        config = ModelConfig(
            provider="http",
            name="vllm",
            base_url="http://localhost:8000/v1",
            api_key="EMPTY",
            model="meta-llama/Llama-3-8B-Instruct",
        )
    """

    name = "http"
    # 上一次 complete() 调用的 token 用量；complete() 内部更新
    last_usage: dict[str, Any] | None = None

    async def complete(self, req: ModelRequest, config: ModelConfig) -> Any:
        """执行 OpenAI 兼容 HTTP 请求。

        Args:
            req: 模型请求对象。
            config: 模型配置（含 base_url / api_key / model）。

        Returns:
            模型返回结果（dict 或 str）。

        Raises:
            RuntimeError: 当 HTTP 调用失败时。
            ValueError: 当 base_url 为空时。
        """
        if not config.base_url:
            raise ValueError("HTTP Provider 需要 base_url 配置")

        # 构造请求 URL
        url = config.base_url.rstrip("/")
        if not url.endswith("/chat/completions"):
            if url.endswith("/v1"):
                url = f"{url}/chat/completions"
            else:
                url = f"{url}/v1/chat/completions"

        # 构造请求体
        payload = self._build_payload(req, config)

        # 异步执行 HTTP 调用（用 asyncio.to_thread 包装同步 urllib）
        try:
            response_data = await asyncio.to_thread(
                self._http_post,
                url,
                payload,
                config.api_key,
                config.timeout,
            )
        except HTTPError as error:
            raise RuntimeError(
                f"HTTP Provider 调用失败：HTTP {error.code} - {error.reason}"
            ) from error
        except URLError as error:
            raise RuntimeError(f"HTTP Provider 网络错误：{error.reason}") from error
        except Exception as error:
            raise RuntimeError(f"HTTP Provider 异常：{error}") from error

        # 提取 token 用量，供 ModelClient 传播到 ModelResponse.usage
        self.last_usage = self._extract_usage(response_data)
        return self._extract_result(response_data, req)

    @staticmethod
    def _build_payload(req: ModelRequest, config: ModelConfig) -> dict[str, Any]:
        """构造 OpenAI 兼容请求体。

        Args:
            req: 模型请求对象。
            config: 模型配置。

        Returns:
            请求体 dict。
        """
        messages: list[dict[str, str]] = []

        # 系统指令
        system_parts: list[str] = []
        if req.instructions:
            system_parts.extend(req.instructions)
        if req.info:
            for key, value in req.info.items():
                system_parts.append(f"{key}: {value}")
        if system_parts:
            messages.append({"role": "system", "content": "\n".join(system_parts)})

        # 结构化输出提示
        if req.output_schema:
            schema_hint = (
                "请以 JSON 格式输出，包含以下字段："
                + ", ".join(req.output_schema.keys())
            )
            messages.append({"role": "system", "content": schema_hint})

        # 用户输入：多轮对话历史非空时直接使用；否则回退到 input 单条 user 消息
        if req.messages:
            messages.extend(req.messages)
        else:
            messages.append({"role": "user", "content": req.input})

        payload: dict[str, Any] = {
            "model": config.model,
            "messages": messages,
        }

        # max_tokens：配置大于0时传入，避免输出被截断
        if config.max_tokens > 0:
            payload["max_tokens"] = config.max_tokens

        # 结构化输出格式
        if req.output_schema:
            payload["response_format"] = {"type": "json_object"}

        # 工具调用
        if req.tools:
            payload["tools"] = req.tools

        return payload

    @staticmethod
    def _http_post(
        url: str,
        payload: dict[str, Any],
        api_key: str,
        timeout: float,
    ) -> dict[str, Any]:
        """同步 HTTP POST 请求（由 asyncio.to_thread 包装）。

        Args:
            url: 请求 URL。
            payload: 请求体。
            api_key: API Key。
            timeout: 超时时间（秒）。

        Returns:
            响应 JSON dict。

        Raises:
            HTTPError: 当 HTTP 状态码非 2xx 时。
            URLError: 当网络错误时。
        """
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = Request(
            url,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Authorization": f"Bearer {api_key}",
            },
        )
        with urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            return json.loads(body)

    @staticmethod
    def _extract_result(response_data: dict[str, Any], req: ModelRequest) -> Any:
        """从 OpenAI 兼容响应中提取结果。

        Args:
            response_data: 响应 JSON dict。
            req: 原始请求。

        Returns:
            dict（若要求结构化输出）或 str。
        """
        choices = response_data.get("choices") or []
        if not choices:
            return ""
        message = choices[0].get("message") or {}
        content = message.get("content") or ""

        if req.output_schema:
            # 剥离可能的 markdown 代码块标记
            stripped = content.strip()
            if stripped.startswith("```"):
                # 移除开头的 ```json 或 ```
                first_newline = stripped.find("\n")
                if first_newline != -1:
                    stripped = stripped[first_newline + 1:]
                # 移除结尾的 ```
                if stripped.rstrip().endswith("```"):
                    stripped = stripped.rstrip()[:-3].rstrip()
            try:
                return json.loads(stripped)
            except (json.JSONDecodeError, TypeError):
                # JSON 解析失败时构造 fallback dict
                fallback: dict[str, Any] = {}
                schema_keys = list(req.output_schema.keys())
                if not stripped:
                    fallback["kind"] = "fail"
                    fallback["reason"] = "模型输出为空（可能工具调用解析失败）"
                elif "kind" in schema_keys:
                    lower = stripped.lower()
                    if any(w in lower for w in ("无法完成", "cannot", "unable", "fail", "失败")):
                        fallback["kind"] = "fail"
                    else:
                        fallback["kind"] = "stop"
                    fallback["reason"] = stripped[:2000]
                for key in schema_keys:
                    if key not in fallback:
                        fallback[key] = ""
                return fallback
        return content

    @staticmethod
    def _extract_usage(response_data: dict[str, Any]) -> dict[str, Any] | None:
        """从 OpenAI 兼容 HTTP 响应中提取 token 用量。

        OpenAI 兼容响应的 usage 字段含 prompt_tokens / completion_tokens /
        total_tokens，统一规范化为 {input_tokens, output_tokens, total_tokens}。

        Args:
            response_data: 响应 JSON dict。

        Returns:
            规范化的 usage dict，或 None（响应无 usage 字段时）。
        """
        usage = response_data.get("usage")
        if not usage:
            return None
        prompt_tokens = usage.get("prompt_tokens", 0) or 0
        completion_tokens = usage.get("completion_tokens", 0) or 0
        total_tokens = usage.get("total_tokens")
        if total_tokens is None:
            total_tokens = prompt_tokens + completion_tokens
        return {
            "input_tokens": prompt_tokens,
            "output_tokens": completion_tokens,
            "total_tokens": total_tokens,
        }
