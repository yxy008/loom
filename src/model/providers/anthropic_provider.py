"""Anthropic Provider：基于 Anthropic SDK 的模型调用。

支持 Claude 系列（Claude 3 / Claude 3.5 等）。
SDK 延迟导入，未安装时给出清晰错误。

设计依据：
- 延迟导入 anthropic：避免强制依赖
- 统一异步接口：使用 AsyncAnthropic 客户端
- 结构化输出：通过 system prompt 引导 JSON 输出
"""

from __future__ import annotations

import json
from typing import Any

from src.config.settings import ModelConfig
from src.model.tool_call_adapter import tool_call_to_action_dict, tool_calls_to_action_dict
from src.model.types import ModelRequest


class AnthropicProvider:
    """Anthropic SDK Provider。

    通过 AsyncAnthropic 客户端调用 Claude 系列 API。

    使用前需安装 anthropic：pip install anthropic

    token 用量：complete() 后通过 last_usage 属性暴露单次调用的 token 用量，
    格式 {input_tokens, output_tokens, total_tokens}，供 ModelClient 读取。
    Anthropic usage 含 input_tokens/output_tokens 但无 total_tokens，需相加。
    """

    name = "anthropic"
    # 上一次 complete() 调用的 token 用量；complete() 内部更新
    last_usage: dict[str, Any] | None = None

    async def complete(self, req: ModelRequest, config: ModelConfig) -> Any:
        """执行 Anthropic 模型请求。

        Args:
            req: 模型请求对象。
            config: 模型配置（含 api_key / model）。

        Returns:
            模型返回结果（dict 或 str）。

        Raises:
            ImportError: 当 anthropic 未安装时。
            RuntimeError: 当调用失败时。
        """
        try:
            from anthropic import AsyncAnthropic
        except ImportError as error:
            raise ImportError(
                "Anthropic Provider 需要 anthropic SDK。请执行：pip install anthropic"
            ) from error

        client = AsyncAnthropic(
            api_key=config.api_key,
            base_url=config.base_url or None,
            timeout=config.timeout,
        )

        # 构造 system 提示
        system_parts: list[str] = []
        if req.instructions:
            system_parts.extend(req.instructions)
        if req.info:
            for key, value in req.info.items():
                system_parts.append(f"{key}: {value}")
        if req.output_schema:
            schema_hint = (
                "请以 JSON 格式输出，包含以下字段："
                + ", ".join(req.output_schema.keys())
            )
            system_parts.append(schema_hint)

        system_text = "\n".join(system_parts) if system_parts else None

        try:
            # 多轮对话历史非空时直接使用；否则回退到 input 单条 user 消息
            if req.messages:
                conversation_messages = list(req.messages)
            else:
                conversation_messages = [{"role": "user", "content": req.input}]

            kwargs: dict[str, Any] = {
                "model": config.model,
                # max_tokens 是 Anthropic API 必填参数，从配置读取避免硬编码
                "max_tokens": config.max_tokens if config.max_tokens > 0 else 4096,
                "messages": conversation_messages,
            }
            if system_text:
                kwargs["system"] = system_text

            # 工具调用（Native Function Calling）：传入 Anthropic 格式的 tools
            # 强制 tool_choice={"type":"any"} 消除 native 与文本双路径歧义
            if req.tools:
                kwargs["tools"] = self._to_anthropic_tools(req.tools)
                kwargs["tool_choice"] = {"type": "any"}

            response = await client.messages.create(**kwargs)
            # 提取 token 用量，供 ModelClient 传播到 ModelResponse.usage
            self.last_usage = self._extract_usage(response)
            return self._extract_result(response, req)
        except Exception as error:
            raise RuntimeError(f"Anthropic 调用失败：{error}") from error

    @staticmethod
    def _to_anthropic_tools(schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """把裸 tool schema 转换为 Anthropic function calling 格式。

        Anthropic API 要求 tools = [{"name":..., "description":..., "input_schema":...}]，
        其中 input_schema 对应裸 schema 的 parameters 字段。

        Args:
            schemas: 裸 schema 列表（来自 ToolRegistry.get_schemas）。

        Returns:
            Anthropic 格式的 tools 列表。
        """
        return [
            {
                "name": schema.get("name", ""),
                "description": schema.get("description", ""),
                "input_schema": schema.get("parameters", {}),
            }
            for schema in schemas
        ]

    @staticmethod
    def _extract_result(response: Any, req: ModelRequest) -> Any:
        """从 Anthropic 响应中提取结果。

        优先消费 native tool_use block（Function Calling），无 tool_use 时
        fallback 到 text block 的 JSON 解析（兼容 stop/fail 的 JSON 表达）。

        Args:
            response: Anthropic 响应对象。
            req: 原始请求。

        Returns:
            dict（tool_call 或结构化输出）或 str。

        Raises:
            RuntimeError: 当响应结构异常时。
        """
        # 健壮处理：content 可能为 None
        content_list = getattr(response, "content", None) or []
        if not content_list:
            raise RuntimeError(
                "Anthropic 响应中无 content（可能是 API Key 无效或服务异常）"
            )

        # 优先检查 tool_use block（Native Function Calling）
        # 收集所有 tool_use block，支持并行调用
        tool_use_calls: list[tuple[str, dict[str, Any]]] = []
        for block in content_list:
            block_type = getattr(block, "type", None)
            if block_type == "tool_use":
                name = getattr(block, "name", "") or ""
                tool_input = getattr(block, "input", {}) or {}
                tool_use_calls.append((name, tool_input))

        if tool_use_calls:
            if len(tool_use_calls) == 1:
                # 单调用：用原适配器（保持向后兼容）
                name, tool_input = tool_use_calls[0]
                return tool_call_to_action_dict(name, tool_input)
            # 多调用：用并行适配器
            return tool_calls_to_action_dict(tool_use_calls)

        # 有 tools 但模型未返回 tool_use：视为格式错误
        # 消除双路径歧义，强制 native function calling
        if req.tools:
            # 收集 text block 作为预览
            text_preview = ""
            for block in content_list:
                if getattr(block, "type", None) == "text":
                    text_preview = (getattr(block, "text", None) or "")[:200]
                    break
            raise RuntimeError(
                f"transient_tool_call_missing: 请求要求 tool_call 但模型未返回 tool_use。"
                f"text 预览：{text_preview}"
            )

        # fallback 到第一个 text block
        first_block = content_list[0]
        text = getattr(first_block, "text", None) or ""

        if req.output_schema:
            try:
                return json.loads(text)
            except (json.JSONDecodeError, TypeError):
                return text
        return text

    @staticmethod
    def _extract_usage(response: Any) -> dict[str, Any] | None:
        """从 Anthropic 响应中提取 token 用量。

        Anthropic 响应的 usage 字段含 input_tokens / output_tokens，
        无 total_tokens，需手动相加。统一规范化为
        {input_tokens, output_tokens, total_tokens} 格式。

        Args:
            response: Anthropic 响应对象。

        Returns:
            规范化的 usage dict，或 None（响应无 usage 字段时）。
        """
        usage = getattr(response, "usage", None)
        if usage is None:
            return None
        input_tokens = getattr(usage, "input_tokens", 0) or 0
        output_tokens = getattr(usage, "output_tokens", 0) or 0
        return {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        }
