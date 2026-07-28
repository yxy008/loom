"""Task 工具（子代理委派）测试用例。

覆盖 src/tools/task_tool.py 的主要功能：
- TaskTool.name / risk_level
- validate_args：缺 description / prompt 抛异常；空字符串抛异常；非法 subagent_type 抛异常
- execute：未注入 ModelClient 返回失败；注入后成功返回模型回答；
  模型返回无效响应返回失败；模型返回空内容返回失败
- 异步测试，用鸭子类型 mock ModelClient
"""

from __future__ import annotations

import pytest

from src.model.types import ModelRequest, ModelResponse
from src.tools.base import ParameterValidationError, RiskLevel
from src.tools.task_tool import TaskTool


# ============================================================
# 测试辅助：可编程的 Mock ModelClient（鸭子类型）
# ============================================================


class _MockModelClient:
    """可编程的 mock ModelClient，按预设返回 ModelResponse 或抛异常。"""

    def __init__(
        self,
        response: ModelResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        """初始化。error 优先级高于 response。"""
        self._response = response
        self._error = error
        self.requests: list[ModelRequest] = []

    async def request(self, req: ModelRequest) -> ModelResponse:
        """记录请求并返回预设结果或抛预设异常。"""
        self.requests.append(req)
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response


# ============================================================
# 基本属性测试
# ============================================================


def test_task_tool_name() -> None:
    """工具名应为 task。"""
    assert TaskTool.name == "task"


def test_task_tool_risk_level_is_reversible() -> None:
    """风险等级应为 REVERSIBLE。"""
    assert TaskTool.risk_level == RiskLevel.REVERSIBLE


# ============================================================
# validate_args 测试
# ============================================================


def test_validate_args_passes_with_required_fields() -> None:
    """提供 description 与 prompt 应通过校验。"""
    tool = TaskTool()
    tool.validate_args(
        {"description": "搜索文件", "prompt": "请搜索所有 .py 文件"}
    )


def test_validate_args_fails_when_description_missing() -> None:
    """缺 description 应抛 ParameterValidationError。"""
    tool = TaskTool()
    with pytest.raises(ParameterValidationError, match="description"):
        tool.validate_args({"prompt": "指令"})


def test_validate_args_fails_when_prompt_missing() -> None:
    """缺 prompt 应抛 ParameterValidationError。"""
    tool = TaskTool()
    with pytest.raises(ParameterValidationError, match="prompt"):
        tool.validate_args({"description": "描述"})


def test_validate_args_fails_when_description_empty() -> None:
    """空 description 应抛 ParameterValidationError。"""
    tool = TaskTool()
    with pytest.raises(ParameterValidationError, match="description"):
        tool.validate_args({"description": "  ", "prompt": "指令"})


def test_validate_args_fails_when_prompt_empty() -> None:
    """空 prompt 应抛 ParameterValidationError。"""
    tool = TaskTool()
    with pytest.raises(ParameterValidationError, match="prompt"):
        tool.validate_args({"description": "描述", "prompt": ""})


def test_validate_args_fails_when_subagent_type_invalid() -> None:
    """非法 subagent_type 应抛 ParameterValidationError。"""
    tool = TaskTool()
    with pytest.raises(ParameterValidationError, match="subagent_type"):
        tool.validate_args(
            {
                "description": "描述",
                "prompt": "指令",
                "subagent_type": "unknown_type",
            }
        )


def test_validate_args_accepts_valid_subagent_type() -> None:
    """合法 subagent_type=general 应通过校验。"""
    tool = TaskTool()
    tool.validate_args(
        {
            "description": "描述",
            "prompt": "指令",
            "subagent_type": "general",
        }
    )


def test_validate_args_accepts_omitted_subagent_type() -> None:
    """省略 subagent_type 应通过校验（默认 general）。"""
    tool = TaskTool()
    tool.validate_args({"description": "描述", "prompt": "指令"})


# ============================================================
# execute 测试
# ============================================================


@pytest.mark.asyncio
async def test_execute_fails_without_model_client() -> None:
    """未注入 ModelClient 时应返回失败结果。"""
    tool = TaskTool(model_client=None)

    result = await tool.execute(
        {"description": "子任务", "prompt": "请执行子任务"}
    )

    assert result.success is False
    assert "ModelClient" in result.error


@pytest.mark.asyncio
async def test_execute_success_returns_model_answer() -> None:
    """注入 ModelClient 且模型成功时应返回模型回答。"""
    response = ModelResponse(content="子代理的回答内容", is_valid=True)
    client = _MockModelClient(response=response)
    tool = TaskTool(model_client=client)

    result = await tool.execute(
        {"description": "搜索文件", "prompt": "搜索所有 .py 文件"}
    )

    assert result.success is True
    assert result.output == "子代理的回答内容"
    assert result.metadata.get("description") == "搜索文件"
    assert result.metadata.get("subagent_type") == "general"
    # 模型应被调用一次
    assert len(client.requests) == 1


@pytest.mark.asyncio
async def test_execute_invalid_response_returns_failure() -> None:
    """模型返回无效响应时应返回失败。"""
    response = ModelResponse(
        content=None, is_valid=False, error="模型调用错误"
    )
    client = _MockModelClient(response=response)
    tool = TaskTool(model_client=client)

    result = await tool.execute(
        {"description": "子任务", "prompt": "指令"}
    )

    assert result.success is False
    assert "子代理模型调用失败" in result.error


@pytest.mark.asyncio
async def test_execute_empty_content_returns_failure() -> None:
    """模型返回空内容时应返回失败。"""
    response = ModelResponse(content="", is_valid=True)
    client = _MockModelClient(response=response)
    tool = TaskTool(model_client=client)

    result = await tool.execute(
        {"description": "子任务", "prompt": "指令"}
    )

    assert result.success is False
    assert "空结果" in result.error


@pytest.mark.asyncio
async def test_execute_none_content_returns_failure() -> None:
    """模型返回 None 内容时应返回失败。"""
    response = ModelResponse(content=None, is_valid=True)
    client = _MockModelClient(response=response)
    tool = TaskTool(model_client=client)

    result = await tool.execute(
        {"description": "子任务", "prompt": "指令"}
    )

    assert result.success is False
    assert "空结果" in result.error


@pytest.mark.asyncio
async def test_execute_dict_content_converted_to_text() -> None:
    """模型返回 dict 类型 content 时应转为 JSON 文本。"""
    response = ModelResponse(
        content={"result": "找到 3 个文件"}, is_valid=True
    )
    client = _MockModelClient(response=response)
    tool = TaskTool(model_client=client)

    result = await tool.execute(
        {"description": "子任务", "prompt": "指令"}
    )

    assert result.success is True
    assert "result" in result.output
    assert "找到 3 个文件" in result.output


@pytest.mark.asyncio
async def test_execute_request_contains_description_and_prompt() -> None:
    """模型请求 input 应包含子任务描述与详细指令。"""
    response = ModelResponse(content="回答", is_valid=True)
    client = _MockModelClient(response=response)
    tool = TaskTool(model_client=client)

    await tool.execute(
        {"description": "我的描述", "prompt": "我的指令"}
    )

    assert len(client.requests) == 1
    req_input = client.requests[0].input
    assert "我的描述" in req_input
    assert "我的指令" in req_input


@pytest.mark.asyncio
async def test_execute_cancelled_returns_failure() -> None:
    """模型调用被取消时应返回失败。"""
    import asyncio

    client = _MockModelClient(error=asyncio.CancelledError())
    tool = TaskTool(model_client=client)

    result = await tool.execute(
        {"description": "子任务", "prompt": "指令"}
    )

    assert result.success is False
    assert "取消" in result.error
