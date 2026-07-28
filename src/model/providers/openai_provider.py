"""OpenAI Provider：基于 OpenAI SDK 的模型调用。

支持 GPT 系列、Azure OpenAI、以及任何兼容 OpenAI API 的服务。
SDK 延迟导入，未安装时给出清晰错误。

设计依据：
- 延迟导入 openai：避免强制依赖，未使用 OpenAI 时无需安装
- 统一异步接口：使用 AsyncOpenAI 客户端
- 结构化输出：若请求指定 output_schema，使用 response_format=json_object
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from src.config.settings import ModelConfig
from src.model.tool_call_adapter import tool_call_to_action_dict, tool_calls_to_action_dict
from src.model.types import ModelRequest


class OpenAIProvider:
    """OpenAI SDK Provider。

    通过 AsyncOpenAI 客户端调用 OpenAI 兼容 API。
    支持 GPT 系列、Azure OpenAI、OneAPI 等。

    使用前需安装 openai：pip install openai

    token 用量：complete() 后通过 last_usage 属性暴露单次调用的 token 用量，
    格式 {input_tokens, output_tokens, total_tokens}，供 ModelClient 读取。

    流式输出：stream() 通过 OpenAI SDK 的 stream=True 模式实时返回文本 delta，
    流式结束后完整结果（含 tool_call）存到 last_stream_result，
    token 用量存到 last_usage，供 ModelClient.stream_request 读取。
    """

    name = "openai"
    # 上一次 complete() 调用的 token 用量；complete() 内部更新
    last_usage: dict[str, Any] | None = None
    # 上一次 stream() 调用的完整结果（dict 或 str）；stream() 内部更新
    last_stream_result: Any = None

    async def complete(self, req: ModelRequest, config: ModelConfig) -> Any:
        """执行 OpenAI 模型请求。

        Args:
            req: 模型请求对象。
            config: 模型配置（含 base_url / api_key / model）。

        Returns:
            模型返回结果（dict 或 str）。

        Raises:
            ImportError: 当 openai 未安装时。
            RuntimeError: 当调用失败时。
        """
        try:
            from openai import AsyncOpenAI
        except ImportError as error:
            raise ImportError(
                "OpenAI Provider 需要 openai SDK。请执行：pip install openai"
            ) from error

        client = AsyncOpenAI(
            api_key=config.api_key,
            base_url=config.base_url or None,
            timeout=config.timeout,
        )

        # 构造消息列表
        messages = self._build_messages(req)

        # 构造调用参数
        kwargs: dict[str, Any] = {
            "model": config.model,
            "messages": messages,
        }

        # max_tokens：配置大于0时传入，避免输出被截断
        if config.max_tokens > 0:
            kwargs["max_tokens"] = config.max_tokens

        # 工具调用（Native Function Calling）：有 tools 时用 tool_choice="required"，
        # 强制模型必须通过工具调用来表达行动（消除双路径歧义）。
        # 模型通过调用 finish_task/give_up 工具来声明完成/放弃，
        # 避免模型不调用工具直接返回文本导致过早停止。
        if req.tools:
            kwargs["tools"] = self._to_openai_tools(req.tools)
            kwargs["tool_choice"] = "required"
        elif req.output_schema:
            # 无 tools 时保持原行为：结构化输出
            kwargs["response_format"] = {"type": "json_object"}

        try:
            response = await client.chat.completions.create(**kwargs)
            # 提取 token 用量，供 ModelClient 传播到 ModelResponse.usage
            self.last_usage = self._extract_usage(response)
            return self._extract_result(response, req)
        except Exception as error:
            error_msg = str(error)
            # 超时错误给出更清晰的引导
            if "timed out" in error_msg.lower() or "timeout" in error_msg.lower():
                raise RuntimeError(
                    f"OpenAI 请求超时：{error_msg}\n"
                    "可能原因：\n"
                    "1. 网络无法直连 OpenAI API（国内需要代理）\n"
                    "2. 请求体过大或模型响应慢\n"
                    "解决方案：\n"
                    "- 设置代理环境变量：HTTP_PROXY / HTTPS_PROXY\n"
                    "- 或改用国内模型（DeepSeek/通义千问等）+ http provider\n"
                    "  示例 .env：MODEL_PROVIDER=http, MODEL_BASE_URL=https://api.deepseek.com/v1"
                ) from error
            raise RuntimeError(f"OpenAI 调用失败：{error}") from error

    async def stream(
        self, req: ModelRequest, config: ModelConfig
    ) -> AsyncIterator[str]:
        """流式返回文本 token chunk。

        用 OpenAI SDK 的 stream=True 模式，实时 yield 文本 delta。
        流式结束后，完整结果（含 tool_call）存到 self.last_stream_result，
        token 用量存到 self.last_usage，供 ModelClient 读取。

        Args:
            req: 模型请求对象。
            config: 模型配置（含 base_url / api_key / model）。

        Yields:
            文本 delta 字符串（可能为空字符串，跳过）。

        Raises:
            ImportError: 当 openai 未安装时。
            RuntimeError: 当调用失败时。
        """
        try:
            from openai import AsyncOpenAI
        except ImportError as error:
            raise ImportError(
                "OpenAI Provider 需要 openai SDK。请执行：pip install openai"
            ) from error

        client = AsyncOpenAI(
            api_key=config.api_key,
            base_url=config.base_url or None,
            timeout=config.timeout,
        )

        # 复用 complete() 的消息构造逻辑
        messages = self._build_messages(req)

        # 构造调用参数
        kwargs: dict[str, Any] = {
            "model": config.model,
            "messages": messages,
            "stream": True,
            # stream_options 让 OpenAI 在最后 chunk 返回 usage，便于统计 token
            "stream_options": {"include_usage": True},
        }

        # max_tokens：配置大于0时传入，避免流式输出被截断
        if config.max_tokens > 0:
            kwargs["max_tokens"] = config.max_tokens

        # 工具调用：有 tools 时用 tool_choice="required"（与 complete() 一致）
        # 强制模型通过工具调用表达行动，消除双路径歧义
        if req.tools:
            kwargs["tools"] = self._to_openai_tools(req.tools)
            kwargs["tool_choice"] = "required"
        elif req.output_schema:
            kwargs["response_format"] = {"type": "json_object"}

        # 累积器：文本片段与 tool_call delta
        text_parts: list[str] = []
        # 按 index 累积 tool_call：index -> {"name":..., "arguments":...}
        accumulated_tool_calls: dict[int, dict[str, str]] = {}
        # 流式最后 chunk 的 usage（若有）
        final_usage: Any = None
        # 流式 finish_reason 捕获（用于检测截断）
        stream_finish_reason: str = ""

        try:
            stream = await client.chat.completions.create(**kwargs)
            async for chunk in stream:
                # 提取 usage（通常在最后 chunk 出现）
                chunk_usage = getattr(chunk, "usage", None)
                if chunk_usage is not None:
                    final_usage = chunk_usage

                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                # 捕获 finish_reason（最后一个 chunk 才有值）
                chunk_fr = getattr(choices[0], "finish_reason", None)
                if chunk_fr:
                    stream_finish_reason = chunk_fr
                delta = getattr(choices[0], "delta", None)
                if delta is None:
                    continue

                # 文本 delta
                content = getattr(delta, "content", None)
                if content:
                    text_parts.append(content)
                    yield content

                # tool_call delta：按 index 累积 name 与 arguments 字符串
                tool_call_deltas = getattr(delta, "tool_calls", None) or []
                for tc_delta in tool_call_deltas:
                    idx = getattr(tc_delta, "index", 0)
                    if idx not in accumulated_tool_calls:
                        accumulated_tool_calls[idx] = {"name": "", "arguments": ""}
                    function = getattr(tc_delta, "function", None)
                    if function is not None:
                        name_part = getattr(function, "name", None)
                        args_part = getattr(function, "arguments", None)
                        if name_part:
                            accumulated_tool_calls[idx]["name"] += name_part
                        if args_part:
                            accumulated_tool_calls[idx]["arguments"] += args_part
        except Exception as error:
            error_msg = str(error)
            # 超时错误给出更清晰引导（与 complete() 一致）
            if "timed out" in error_msg.lower() or "timeout" in error_msg.lower():
                raise RuntimeError(
                    f"OpenAI 流式请求超时：{error_msg}\n"
                    "可能原因：网络无法直连 OpenAI API 或模型响应慢。"
                ) from error
            raise RuntimeError(f"OpenAI 流式调用失败：{error}") from error

        # 流式结束：构造完整结果并存到 last_stream_result
        full_text = "".join(text_parts)
        if accumulated_tool_calls:
            # 解析每个 tool_call 的 arguments，构造 calls 列表
            parsed_calls: list[tuple[str, dict[str, Any]]] = []
            parse_failed = False
            for idx in sorted(accumulated_tool_calls.keys()):
                entry = accumulated_tool_calls[idx]
                name = entry["name"]
                args_str = entry["arguments"]
                try:
                    args = json.loads(args_str) if args_str else {}
                except (json.JSONDecodeError, TypeError):
                    parse_failed = True
                    break
                parsed_calls.append((name, args))

            if not parse_failed and parsed_calls:
                if len(parsed_calls) == 1:
                    name, args = parsed_calls[0]
                    self.last_stream_result = tool_call_to_action_dict(name, args)
                else:
                    self.last_stream_result = tool_calls_to_action_dict(parsed_calls)
            else:
                # tool_call 解析失败
                if req.tools:
                    # 有 tools 但 tool_call 解析失败：视为格式错误
                    # 消除双路径歧义，不走文本 fallback
                    # 截断提示：流式输出被 max_tokens 截断时，明确告知模型分多次写入
                    truncation_hint = ""
                    if stream_finish_reason == "length":
                        truncation_hint = (
                            " 输出被 max_tokens 截断（finish_reason=length），"
                            "请减少单次输出内容，把大文件拆分为多个小文件或分多次 file_edit 写入。"
                        )
                    raise RuntimeError(
                        f"transient_tool_call_parse_failed: 流式 tool_call 解析失败。"
                        f"{truncation_hint}"
                        f"文本预览：{full_text[:200]}"
                    )
                self.last_stream_result = self._fallback_text_result(full_text, req)
        else:
            # 无 tool_calls：异常情况（tool_choice="required" 下模型应调用工具）
            # 走 fallback 文本解析路径兜底，由上层验收机制检查是否真正完成
            self.last_stream_result = self._fallback_text_result(full_text, req)

        # 提取 token 用量（复用 _extract_usage 逻辑）
        self.last_usage = (
            self._extract_usage_from_usage(final_usage)
            if final_usage is not None
            else None
        )

    @staticmethod
    def _fallback_text_result(text: str, req: ModelRequest) -> Any:
        """根据 output_schema 把纯文本转为结果（dict 或 str）。

        与 _extract_result 的 content fallback 逻辑一致：
        - 有 output_schema 时尝试 json.loads，失败返回原始文本
        - 无 output_schema 时返回原始文本

        当 output_schema 包含 kind/reason 等顶层字段但 JSON 解析失败时，
        构造 fallback dict 而非返回原始文本，避免上层 _validate_result
        因类型不是 dict 而直接返回 transient 错误。

        Args:
            text: 流式累积的完整文本。
            req: 原始请求（用于判断是否需要解析 JSON）。

        Returns:
            dict（结构化输出）或 str（纯文本）。
        """
        # 有 output_schema 或有 tools 时，都尝试解析文本 JSON
        # （有 tools 但无 output_schema 时，模型可能不支持 native function calling
        # 而输出文本 JSON，需要 fallback 解析）
        if req.output_schema or req.tools:
            # 没有 output_schema 时，用 _DECISION_SCHEMA 的字段作为 fallback
            schema_keys = list(req.output_schema.keys()) if req.output_schema else ["kind", "reason", "tool_name", "args"]
            stripped = text.strip()
            if stripped.startswith("```"):
                first_newline = stripped.find("\n")
                if first_newline != -1:
                    stripped = stripped[first_newline + 1:]
                if stripped.rstrip().endswith("```"):
                    stripped = stripped.rstrip()[:-3].rstrip()
            try:
                return json.loads(stripped)
            except (json.JSONDecodeError, TypeError):
                # JSON 解析失败：构造 fallback dict
                # 不再猜测 fail/stop——统一视为 stop（模型想声明完成）
                # loop.py 的验收机制会核对是否真正完成，未通过则反馈继续执行
                # 如果模型真的想放弃，应该调用 give_up 工具
                fallback: dict[str, Any] = {}
                if not stripped:
                    fallback["kind"] = "fail"
                    fallback["reason"] = "模型输出为空"
                else:
                    fallback["kind"] = "stop"
                    fallback["reason"] = stripped[:2000]
                # 补充 schema 中其他缺失的顶层字段（默认空串）
                for key in schema_keys:
                    if key not in fallback:
                        fallback[key] = ""
                return fallback
        return text

    @staticmethod
    def _extract_usage_from_usage(usage: Any) -> dict[str, Any] | None:
        """从 OpenAI usage 对象提取并规范化 token 用量。

        复用 _extract_usage 的规范化逻辑，但直接接收 usage 对象
        （流式最后 chunk 的 chunk.usage），而非整个 response。

        Args:
            usage: OpenAI usage 对象。

        Returns:
            规范化的 usage dict，或 None。
        """
        if usage is None:
            return None
        prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
        completion_tokens = getattr(usage, "completion_tokens", 0) or 0
        total_tokens = getattr(usage, "total_tokens", None)
        if total_tokens is None:
            total_tokens = prompt_tokens + completion_tokens
        return {
            "input_tokens": prompt_tokens,
            "output_tokens": completion_tokens,
            "total_tokens": total_tokens,
        }

    @staticmethod
    def _build_messages(req: ModelRequest) -> list[dict[str, str]]:
        """构造 OpenAI 消息列表。

        当 req.messages 非空时，使用完整多轮对话历史（在 system 之后）；
        为空时回退到 input 单条 user 消息（向后兼容）。

        Args:
            req: 模型请求对象。

        Returns:
            消息列表（system + conversation）。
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

        # 若要求结构化输出，追加 schema 提示
        if req.output_schema:
            schema_hint = (
                "请以 JSON 格式输出，包含以下字段："
                + ", ".join(req.output_schema.keys())
            )
            messages.append({"role": "system", "content": schema_hint})

        # 多轮对话历史非空时直接使用；否则回退到 input 单条 user 消息
        if req.messages:
            messages.extend(req.messages)
        else:
            messages.append({"role": "user", "content": req.input})
        return messages

    @staticmethod
    def _to_openai_tools(schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """把裸 tool schema 转换为 OpenAI function calling 格式。

        ToolBase.get_schema() 返回 {name, description, parameters}，
        OpenAI API 要求 tools = [{"type":"function","function":{...}}]。
        本方法做格式包装，不改变 schema 内容。

        Args:
            schemas: 裸 schema 列表（来自 ToolRegistry.get_schemas）。

        Returns:
            OpenAI 格式的 tools 列表。
        """
        return [
            {
                "type": "function",
                "function": {
                    "name": schema.get("name", ""),
                    "description": schema.get("description", ""),
                    "parameters": schema.get("parameters", {}),
                },
            }
            for schema in schemas
        ]

    @staticmethod
    def _extract_result(response: Any, req: ModelRequest) -> Any:
        """从 OpenAI 响应中提取结果。

        优先消费 native tool_calls（Function Calling）。
        有 tools 但模型未返回 tool_calls 时，视为格式错误抛 transient 异常，
        不再 fallback 到文本 JSON 解析（消除双路径歧义，避免误判为 stop）。
        无 tools 时 fallback 到 content 文本/JSON 解析（兼容 stop/fail）。

        Args:
            response: OpenAI 响应对象。
            req: 原始请求（用于判断是否需要解析 JSON）。

        Returns:
            dict（tool_call 或结构化输出）或 str（纯文本）。

        Raises:
            RuntimeError: 当响应结构异常（choices 为空）或
                有 tools 但模型未返回 tool_calls 时。
        """
        # 健壮处理：choices 可能为 None（API 错误、Key 无效、模型名错误等）
        choices = getattr(response, "choices", None) or []
        if not choices:
            # 尝试提取错误信息
            error_info = getattr(response, "error", None)
            if error_info:
                raise RuntimeError(
                    f"OpenAI 响应无 choices，错误信息：{error_info}"
                )
            raise RuntimeError(
                "OpenAI 响应中无 choices（可能是 API Key 无效、模型名错误或服务异常）"
            )

        choice = choices[0]
        message = getattr(choice, "message", None)
        # 检测输出截断：finish_reason="length" 表示达到 max_tokens 被截断
        finish_reason = getattr(choice, "finish_reason", "") or ""
        truncated = finish_reason == "length"

        # 优先检查 native tool_calls（Function Calling）
        tool_calls = getattr(message, "tool_calls", None)
        if tool_calls:
            # 收集所有 native tool_call，支持并行调用
            parsed_calls: list[tuple[str, dict[str, Any]]] = []
            parse_failed = False
            for tc in tool_calls:
                function = getattr(tc, "function", None)
                if function is None:
                    continue
                name = getattr(function, "name", "") or ""
                arguments_str = getattr(function, "arguments", "") or ""
                try:
                    args = json.loads(arguments_str) if arguments_str else {}
                except (json.JSONDecodeError, TypeError):
                    # 任一 arguments 解析失败，整体回退到 content
                    parse_failed = True
                    break
                parsed_calls.append((name, args))

            if not parse_failed and parsed_calls:
                if len(parsed_calls) == 1:
                    # 单调用：用原适配器（保持向后兼容）
                    name, args = parsed_calls[0]
                    return tool_call_to_action_dict(name, args)
                # 多调用：用并行适配器
                return tool_calls_to_action_dict(parsed_calls)

            # parse_failed：tool_calls 存在但 arguments 不是合法 JSON
            # 抛 transient_tool_call_parse_failed 让上层重试，不走文本 fallback
            if parse_failed and req.tools:
                content_preview = (getattr(message, "content", None) or "")[:200]
                # 截断提示：输出被 max_tokens 截断时，明确告知模型分多次写入
                truncation_hint = ""
                if truncated:
                    truncation_hint = (
                        " 输出被 max_tokens 截断（finish_reason=length），"
                        "请减少单次输出内容，把大文件拆分为多个小文件或分多次 file_edit 写入。"
                    )
                raise RuntimeError(
                    f"transient_tool_call_parse_failed: tool_calls 的 arguments 不是合法 JSON。"
                    f"{truncation_hint}"
                    f"content 预览：{content_preview}"
                )

        # 有 tools 但模型未返回 tool_calls：异常情况（tool_choice="required" 下应调用工具）
        # 走 content 文本解析路径兜底，由上层验收机制检查是否真正完成
        content = getattr(message, "content", None) or ""

        if req.output_schema:
            # 剥离可能的 markdown 代码块标记
            stripped = content.strip()
            if stripped.startswith("```"):
                first_newline = stripped.find("\n")
                if first_newline != -1:
                    stripped = stripped[first_newline + 1:]
                if stripped.rstrip().endswith("```"):
                    stripped = stripped.rstrip()[:-3].rstrip()
            try:
                return json.loads(stripped)
            except (json.JSONDecodeError, TypeError):
                # JSON 解析失败时复用 _fallback_text_result 的逻辑
                return OpenAIProvider._fallback_text_result(content, req)
        return content

    @staticmethod
    def _extract_usage(response: Any) -> dict[str, Any] | None:
        """从 OpenAI 响应中提取 token 用量。

        OpenAI 响应的 usage 字段含 prompt_tokens / completion_tokens / total_tokens，
        统一规范化为 {input_tokens, output_tokens, total_tokens} 格式。

        Args:
            response: OpenAI 响应对象。

        Returns:
            规范化的 usage dict，或 None（响应无 usage 字段时）。
        """
        usage = getattr(response, "usage", None)
        if usage is None:
            return None
        prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
        completion_tokens = getattr(usage, "completion_tokens", 0) or 0
        total_tokens = getattr(usage, "total_tokens", None)
        if total_tokens is None:
            total_tokens = prompt_tokens + completion_tokens
        return {
            "input_tokens": prompt_tokens,
            "output_tokens": completion_tokens,
            "total_tokens": total_tokens,
        }
