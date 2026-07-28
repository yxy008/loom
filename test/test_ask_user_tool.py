"""AskUser 工具测试用例。

覆盖 src/tools/ask_user_tool.py 的主要功能：
- AskUserTool.name / risk_level
- validate_args：缺 question 抛异常；空 question 抛异常；
  options 非数组抛异常；options 项非字符串抛异常；options 项空字符串抛异常
- execute：未注入 input_callback 返回失败；注入后返回用户输入；
  用户输入空返回失败；用户输入 None 返回失败
- _format_prompt：含 context 时加【背景】；有 options 时加【选项】与编号
- 异步测试，mock input_callback
"""

from __future__ import annotations

import pytest

from src.tools.ask_user_tool import AskUserTool
from src.tools.base import ParameterValidationError, RiskLevel


# ============================================================
# 基本属性测试
# ============================================================


def test_ask_user_tool_name() -> None:
    """工具名应为 ask_user。"""
    assert AskUserTool.name == "ask_user"


def test_ask_user_tool_risk_level_is_readonly() -> None:
    """风险等级应为 READONLY。"""
    assert AskUserTool.risk_level == RiskLevel.READONLY


# ============================================================
# validate_args 测试
# ============================================================


def test_validate_args_passes_with_question() -> None:
    """提供 question 应通过校验。"""
    tool = AskUserTool()
    tool.validate_args({"question": "使用哪个框架？"})


def test_validate_args_fails_when_question_missing() -> None:
    """缺 question 应抛 ParameterValidationError。"""
    tool = AskUserTool()
    with pytest.raises(ParameterValidationError, match="question"):
        tool.validate_args({})


def test_validate_args_fails_when_question_empty() -> None:
    """空 question 应抛 ParameterValidationError。"""
    tool = AskUserTool()
    with pytest.raises(ParameterValidationError, match="question"):
        tool.validate_args({"question": "   "})


def test_validate_args_fails_when_options_not_array() -> None:
    """options 非数组应抛 ParameterValidationError。"""
    tool = AskUserTool()
    with pytest.raises(ParameterValidationError, match="options"):
        tool.validate_args({"question": "问题", "options": "不是数组"})


def test_validate_args_fails_when_option_item_not_string() -> None:
    """options 项非字符串应抛 ParameterValidationError。"""
    tool = AskUserTool()
    with pytest.raises(ParameterValidationError, match="必须为字符串"):
        tool.validate_args({"question": "问题", "options": [123]})


def test_validate_args_fails_when_option_item_empty() -> None:
    """options 项为空字符串应抛 ParameterValidationError。"""
    tool = AskUserTool()
    with pytest.raises(ParameterValidationError, match="不能为空字符串"):
        tool.validate_args({"question": "问题", "options": ["  "]})


def test_validate_args_passes_with_valid_options() -> None:
    """合法的 options 数组应通过校验。"""
    tool = AskUserTool()
    tool.validate_args(
        {"question": "问题", "options": ["选项A", "选项B"]}
    )


def test_validate_args_passes_with_context() -> None:
    """提供 context 应通过校验。"""
    tool = AskUserTool()
    tool.validate_args(
        {"question": "问题", "context": "背景说明"}
    )


def test_validate_args_passes_with_empty_options() -> None:
    """空 options 数组应通过校验（非 None 即可）。"""
    tool = AskUserTool()
    tool.validate_args({"question": "问题", "options": []})


# ============================================================
# _format_prompt 测试
# ============================================================


def test_format_prompt_with_question_only() -> None:
    """仅有 question 时应包含【问题】与输入提示。"""
    prompt = AskUserTool._format_prompt("选择什么？", None, None)

    assert "【问题】选择什么？" in prompt
    assert "请输入你的回答：" in prompt


def test_format_prompt_with_context() -> None:
    """有 context 时应包含【背景】。"""
    prompt = AskUserTool._format_prompt("问题", None, "背景说明")

    assert "【背景】背景说明" in prompt
    assert "【问题】问题" in prompt


def test_format_prompt_with_options() -> None:
    """有 options 时应包含【选项】与编号。"""
    prompt = AskUserTool._format_prompt(
        "选择哪个？", ["选项A", "选项B", "选项C"], None
    )

    assert "【选项】" in prompt
    assert "1. 选项A" in prompt
    assert "2. 选项B" in prompt
    assert "3. 选项C" in prompt
    assert "请输入选项编号" in prompt


def test_format_prompt_with_context_and_options() -> None:
    """同时有 context 和 options 时应都包含。"""
    prompt = AskUserTool._format_prompt(
        "问题", ["选项A", "选项B"], "背景说明"
    )

    assert "【背景】背景说明" in prompt
    assert "【问题】问题" in prompt
    assert "【选项】" in prompt
    assert "1. 选项A" in prompt


def test_format_prompt_empty_context_omitted() -> None:
    """空 context 不应出现在提示中。"""
    prompt = AskUserTool._format_prompt("问题", None, "  ")

    assert "【背景】" not in prompt


def test_format_prompt_empty_options_omitted() -> None:
    """空 options 列表不应出现【选项】。"""
    prompt = AskUserTool._format_prompt("问题", [], None)

    assert "【选项】" not in prompt


# ============================================================
# execute 测试
# ============================================================


@pytest.mark.asyncio
async def test_execute_fails_without_callback() -> None:
    """未注入 input_callback 时应返回失败。"""
    tool = AskUserTool(input_callback=None)

    result = await tool.execute({"question": "问题"})

    assert result.success is False
    assert "非交互" in result.error


@pytest.mark.asyncio
async def test_execute_returns_user_input() -> None:
    """注入 callback 且用户输入非空时应返回用户输入。"""
    tool = AskUserTool(input_callback=lambda prompt: "用户的回答")

    result = await tool.execute({"question": "问题"})

    assert result.success is True
    assert result.output == "用户的回答"
    assert result.metadata.get("question") == "问题"


@pytest.mark.asyncio
async def test_execute_empty_input_returns_failure() -> None:
    """用户输入为空时应返回失败。"""
    tool = AskUserTool(input_callback=lambda prompt: "   ")

    result = await tool.execute({"question": "问题"})

    assert result.success is False
    assert "空" in result.error


@pytest.mark.asyncio
async def test_execute_none_input_returns_failure() -> None:
    """用户输入为 None 时应返回失败。"""
    tool = AskUserTool(input_callback=lambda prompt: None)

    result = await tool.execute({"question": "问题"})

    assert result.success is False
    assert "None" in result.error


@pytest.mark.asyncio
async def test_execute_eof_error_returns_failure() -> None:
    """callback 抛 EOFError 时应返回失败。"""
    def _raise_eof(prompt: str) -> str:
        raise EOFError

    tool = AskUserTool(input_callback=_raise_eof)

    result = await tool.execute({"question": "问题"})

    assert result.success is False
    assert "中断" in result.error


@pytest.mark.asyncio
async def test_execute_keyboard_interrupt_returns_failure() -> None:
    """callback 抛 KeyboardInterrupt 时应返回失败。"""
    def _raise_interrupt(prompt: str) -> str:
        raise KeyboardInterrupt

    tool = AskUserTool(input_callback=_raise_interrupt)

    result = await tool.execute({"question": "问题"})

    assert result.success is False
    assert "中断" in result.error


@pytest.mark.asyncio
async def test_execute_generic_exception_returns_failure() -> None:
    """callback 抛一般异常时应返回失败。"""
    def _raise_error(prompt: str) -> str:
        raise RuntimeError("回调错误")

    tool = AskUserTool(input_callback=_raise_error)

    result = await tool.execute({"question": "问题"})

    assert result.success is False
    assert "读取用户输入失败" in result.error


@pytest.mark.asyncio
async def test_execute_with_options_passes_to_callback() -> None:
    """有 options 时 callback 收到的提示应含选项编号。"""
    received_prompts: list[str] = []

    def _capture(prompt: str) -> str:
        received_prompts.append(prompt)
        return "1"

    tool = AskUserTool(input_callback=_capture)

    result = await tool.execute(
        {"question": "选择哪个", "options": ["选项A", "选项B"]}
    )

    assert result.success is True
    assert result.output == "1"
    assert result.metadata.get("has_options") is True
    assert len(received_prompts) == 1
    assert "1. 选项A" in received_prompts[0]
    assert "2. 选项B" in received_prompts[0]


@pytest.mark.asyncio
async def test_execute_with_context_passes_to_callback() -> None:
    """有 context 时 callback 收到的提示应含【背景】。"""
    received_prompts: list[str] = []

    def _capture(prompt: str) -> str:
        received_prompts.append(prompt)
        return "回答"

    tool = AskUserTool(input_callback=_capture)

    await tool.execute(
        {"question": "问题", "context": "背景信息"}
    )

    assert "【背景】背景信息" in received_prompts[0]
