"""Native Function Calling 测试用例。

覆盖 optimization 1.1：启用 OpenAI / Anthropic 原生 function calling。
对应 spec：optimization-plan.md 第一期 1.1。

设计要点：
- provider 优先消费 message.tool_calls（OpenAI）/ tool_use block（Anthropic）
- native tool_call 适配成 decider 已有的 dict 格式
- adapter 输出含 kind + reason，确保通过 ModelClient._validate_result
- 有 tools 但模型未返回 tool_call/tool_use 时抛 transient 错误并重试，
  不再 fallback 到文本 JSON 解析（消除双路径歧义，避免诱导复制陷阱）
- 无 tools 时仍 fallback 到 content 文本/JSON 解析（兼容 stop/fail 表达）

TDD 红阶段：这些测试在 provider 改造前应失败。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from src.model.providers import AnthropicProvider, OpenAIProvider
from src.model.tool_call_adapter import tool_call_to_action_dict
from src.model.types import ModelRequest


# ============================================================
# 辅助函数
# ============================================================


def _run(coro: Any) -> Any:
    """用 asyncio.run 执行协程。"""
    return asyncio.run(coro)


def _decision_schema() -> dict[str, Any]:
    """decider 使用的决策 schema（含 kind + reason）。"""
    return {"kind": "str", "reason": "str"}


def _sample_tool_schemas() -> list[dict[str, Any]]:
    """构造测试用 tool schemas（裸 schema 格式，来自 ToolBase.get_schema）。"""
    return [
        {
            "name": "file_read",
            "description": "读取文件内容",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径"}
                },
                "required": ["path"],
            },
        },
        {
            "name": "file_edit",
            "description": "编辑文件",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径"}
                },
                "required": ["path"],
            },
        },
    ]


def _make_openai_tool_call_response(
    name: str, arguments: dict[str, Any]
) -> SimpleNamespace:
    """构造 OpenAI 含 tool_calls 的 mock 响应。

    模拟 ChatCompletion.choices[0].message.tool_calls 结构。
    arguments 在 OpenAI API 中是 JSON 字符串。
    """
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="call_test_1",
                            type="function",
                            function=SimpleNamespace(
                                name=name,
                                arguments=json.dumps(arguments, ensure_ascii=False),
                            ),
                        )
                    ],
                )
            )
        ]
    )


def _make_openai_text_response(content: str) -> SimpleNamespace:
    """构造 OpenAI 无 tool_calls 的 mock 响应（纯文本 content）。"""
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=None)
            )
        ]
    )


def _make_anthropic_tool_use_response(
    name: str, tool_input: dict[str, Any]
) -> SimpleNamespace:
    """构造 Anthropic 含 tool_use block 的 mock 响应。

    模拟 response.content 列表含 TextBlock + ToolUseBlock。
    input 在 Anthropic API 中是 dict（已解析）。
    """
    return SimpleNamespace(
        content=[
            SimpleNamespace(type="text", text=""),
            SimpleNamespace(
                id="toolu_test_1",
                type="tool_use",
                name=name,
                input=tool_input,
            ),
        ]
    )


def _make_anthropic_text_response(text: str) -> SimpleNamespace:
    """构造 Anthropic 无 tool_use 的 mock 响应（纯文本）。"""
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)]
    )


# ============================================================
# ToolCallAdapter 测试
# ============================================================


class TestToolCallAdapter:
    """tool_call_to_action_dict 统一适配函数测试。"""

    def test_adapt_basic_tool_call(self) -> None:
        """应把工具名 + 参数转成 decider 可消费的 dict。"""
        result = tool_call_to_action_dict(
            "file_read", {"path": "src/main.py"}
        )
        assert result["kind"] == "tool_call"
        assert result["tool_name"] == "file_read"
        assert result["args"] == {"path": "src/main.py"}

    def test_adapt_includes_reason_field(self) -> None:
        """输出必须含 reason 字段，以通过 ModelClient._validate_result。

        _validate_result 检查 output_schema 的顶层字段（kind/reason）都存在。
        """
        result = tool_call_to_action_dict("file_read", {"path": "x"})
        assert "reason" in result
        assert isinstance(result["reason"], str)

    def test_adapt_empty_args(self) -> None:
        """空参数 dict 应正常处理。"""
        result = tool_call_to_action_dict("shell", {})
        assert result["args"] == {}
        assert result["tool_name"] == "shell"

    def test_adapt_preserves_complex_args(self) -> None:
        """复杂参数（嵌套 dict/list）应原样保留。"""
        args = {"path": "x", "edits": [{"old": "a", "new": "b"}]}
        result = tool_call_to_action_dict("file_multi_edit", args)
        assert result["args"] == args


# ============================================================
# OpenAI Provider Native Function Calling 测试
# ============================================================


class TestOpenAINativeFunctionCalling:
    """OpenAIProvider native function calling 测试。"""

    def test_to_openai_tools_wraps_function_format(self) -> None:
        """裸 schema 应转换为 OpenAI function calling 格式。

        OpenAI API 要求 tools = [{"type":"function","function":{name,description,parameters}}]。
        """
        schemas = _sample_tool_schemas()
        tools = OpenAIProvider._to_openai_tools(schemas)

        assert len(tools) == 2
        for tool in tools:
            assert tool["type"] == "function"
            assert "function" in tool
            func = tool["function"]
            assert "name" in func
            assert "description" in func
            assert "parameters" in func

    def test_to_openai_tools_empty(self) -> None:
        """空 schema 列表返回空列表。"""
        assert OpenAIProvider._to_openai_tools([]) == []

    def test_extract_result_prefers_tool_calls(self) -> None:
        """有 tool_calls 时应优先解析为 tool_call dict，忽略 content。"""
        req = ModelRequest(
            input="读取文件",
            tools=_sample_tool_schemas(),
            output_schema=_decision_schema(),
        )
        response = _make_openai_tool_call_response(
            "file_read", {"path": "src/main.py"}
        )

        result = OpenAIProvider._extract_result(response, req)

        assert result["kind"] == "tool_call"
        assert result["tool_name"] == "file_read"
        assert result["args"] == {"path": "src/main.py"}
        assert "reason" in result

    def test_extract_result_no_tool_calls_falls_back_to_content_with_tools(self) -> None:
        """有 tools 但模型未返回 tool_calls 时，fallback 到 content JSON 解析。

        tool_choice="auto" 允许模型不调用工具，直接在 content 中输出 stop/fail。
        不再视为格式错误（transient_tool_call_missing），而是走文本解析路径。
        """
        req = ModelRequest(
            input="任务完成",
            tools=_sample_tool_schemas(),
            output_schema=_decision_schema(),
        )
        response = _make_openai_text_response(
            '{"kind":"stop","reason":"所有验收标准已满足"}'
        )

        result = OpenAIProvider._extract_result(response, req)
        assert isinstance(result, dict)
        assert result["kind"] == "stop"

    def test_extract_result_no_tools_falls_back_to_content(self) -> None:
        """无 tools 时仍应 fallback 到 content JSON 解析（兼容 stop/fail）。

        这是 ModelDecider 声明 stop/fail 的路径：decider 不传 tools，
        模型直接在 content 中输出 JSON 决策。强制 native 只在有 tools 时生效。
        """
        req = ModelRequest(
            input="任务完成",
            output_schema=_decision_schema(),
        )
        response = _make_openai_text_response(
            '{"kind":"stop","reason":"所有验收标准已满足"}'
        )

        result = OpenAIProvider._extract_result(response, req)

        assert result["kind"] == "stop"
        assert "验收标准" in result["reason"]

    def test_extract_result_tool_calls_with_complex_args(self) -> None:
        """tool_calls 含嵌套参数时应正确解析。"""
        req = ModelRequest(
            input="批量编辑",
            tools=_sample_tool_schemas(),
            output_schema=_decision_schema(),
        )
        response = _make_openai_tool_call_response(
            "file_edit",
            {"path": "x.py", "old_string": "a", "new_string": "b"},
        )

        result = OpenAIProvider._extract_result(response, req)

        assert result["kind"] == "tool_call"
        assert result["tool_name"] == "file_edit"
        assert result["args"]["old_string"] == "a"
        assert result["args"]["new_string"] == "b"

    def test_extract_result_invalid_tool_call_arguments_raises_transient(self) -> None:
        """tool_calls 的 arguments 不是合法 JSON 时应抛 transient_tool_call_parse_failed。

        设计依据：arguments 解析失败属于格式错误，应重试而非 fallback 到 content。
        避免 content 中可能存在的 stop/fail 文本被误判为真实决策。
        ModelClient 捕获 transient 错误后重试。
        """
        req = ModelRequest(
            input="测试",
            tools=_sample_tool_schemas(),
            output_schema=_decision_schema(),
        )
        # arguments 是非法 JSON 字符串
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content='{"kind":"stop","reason":"fallback"}',
                        tool_calls=[
                            SimpleNamespace(
                                id="call_bad",
                                type="function",
                                function=SimpleNamespace(
                                    name="file_read",
                                    arguments="{invalid json",
                                ),
                            )
                        ],
                    )
                )
            ]
        )

        with pytest.raises(RuntimeError, match="transient_tool_call_parse_failed"):
            OpenAIProvider._extract_result(response, req)


# ============================================================
# Anthropic Provider Native Function Calling 测试
# ============================================================


class TestAnthropicNativeFunctionCalling:
    """AnthropicProvider native function calling 测试。"""

    def test_to_anthropic_tools_uses_input_schema(self) -> None:
        """裸 schema 应转换为 Anthropic 格式（parameters -> input_schema）。"""
        schemas = _sample_tool_schemas()
        tools = AnthropicProvider._to_anthropic_tools(schemas)

        assert len(tools) == 2
        for tool in tools:
            assert "name" in tool
            assert "description" in tool
            assert "input_schema" in tool
            assert tool["input_schema"]["type"] == "object"

    def test_to_anthropic_tools_empty(self) -> None:
        """空 schema 列表返回空列表。"""
        assert AnthropicProvider._to_anthropic_tools([]) == []

    def test_extract_result_prefers_tool_use(self) -> None:
        """有 tool_use block 时应优先解析为 tool_call dict。"""
        req = ModelRequest(
            input="读取文件",
            tools=_sample_tool_schemas(),
            output_schema=_decision_schema(),
        )
        response = _make_anthropic_tool_use_response(
            "file_read", {"path": "src/main.py"}
        )

        result = AnthropicProvider._extract_result(response, req)

        assert result["kind"] == "tool_call"
        assert result["tool_name"] == "file_read"
        assert result["args"] == {"path": "src/main.py"}
        assert "reason" in result

    def test_extract_result_raises_transient_when_no_tool_use(self) -> None:
        """有 tools 但模型未返回 tool_use 时应抛 transient_tool_call_missing。

        设计依据：与 OpenAI Provider 一致，消除双路径歧义。
        不再 fallback 到文本 JSON 解析，避免 stop/fail 文本被误判。
        """
        req = ModelRequest(
            input="任务完成",
            tools=_sample_tool_schemas(),
            output_schema=_decision_schema(),
        )
        response = _make_anthropic_text_response(
            '{"kind":"stop","reason":"完成"}'
        )

        with pytest.raises(RuntimeError, match="transient_tool_call_missing"):
            AnthropicProvider._extract_result(response, req)

    def test_extract_result_no_tools_falls_back_to_text(self) -> None:
        """无 tools 时仍应 fallback 到 text JSON 解析（兼容 stop/fail）。

        这是 ModelDecider 声明 stop/fail 的路径：decider 不传 tools。
        """
        req = ModelRequest(
            input="任务完成",
            output_schema=_decision_schema(),
        )
        response = _make_anthropic_text_response(
            '{"kind":"stop","reason":"完成"}'
        )

        result = AnthropicProvider._extract_result(response, req)

        assert result["kind"] == "stop"
        assert result["reason"] == "完成"

    def test_extract_result_tool_use_with_complex_args(self) -> None:
        """tool_use block 含嵌套参数时应正确解析。"""
        req = ModelRequest(
            input="编辑",
            tools=_sample_tool_schemas(),
            output_schema=_decision_schema(),
        )
        response = _make_anthropic_tool_use_response(
            "file_edit",
            {"path": "x.py", "old_string": "old", "new_string": "new"},
        )

        result = AnthropicProvider._extract_result(response, req)

        assert result["kind"] == "tool_call"
        assert result["tool_name"] == "file_edit"
        assert result["args"]["old_string"] == "old"
        assert result["args"]["new_string"] == "new"


# ============================================================
# ModelClient._validate_result 兼容性测试
# ============================================================


class TestValidateResultCompatibility:
    """验证 adapter 输出的 dict 能通过 ModelClient._validate_result。"""

    def test_tool_call_dict_passes_validation(self) -> None:
        """adapter 输出含 kind + reason，应通过 output_schema 校验。"""
        from src.config.settings import AppConfig, ModelConfig, RetryConfig
        from src.model.client import ModelClient

        config = AppConfig(
            primary_model=ModelConfig(
                provider="agently", name="primary",
                base_url="http://x", api_key="k", model="m",
            ),
            retry=RetryConfig(max_attempts=1),
        )
        # patch configure_agently
        import src.model.client as client_module
        original = client_module.configure_agently
        client_module.configure_agently = lambda *_: None
        try:
            client = ModelClient(config)
            req = ModelRequest(
                input="x",
                output_schema=_decision_schema(),
            )
            result = tool_call_to_action_dict("file_read", {"path": "x"})
            assert client._validate_result(result, req) is True
        finally:
            client_module.configure_agently = original
