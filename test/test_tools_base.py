"""ToolBase 与工具数据结构测试用例。

覆盖 src/tools/base.py：
- ToolResult 构造方法（success_result / failure_result）
- RiskLevel 枚举值
- ToolError 体系（code / message）
- ToolBase 子类的 validate_args（必填/类型/enum/bool 不算 integer）
- ToolBase.get_schema 规范化
"""

from __future__ import annotations

import pytest

from src.tools.base import (
    ParameterValidationError,
    RiskLevel,
    ToolBase,
    ToolError,
    ToolExecutionError,
    ToolNotFoundError,
    ToolResult,
)


# ============================================================
# ToolResult 测试
# ============================================================


def test_tool_result_success_result_factory() -> None:
    """success_result 应构造成功结果，exit_code=0。"""
    result = ToolResult.success_result("输出内容", file="a.py")
    assert result.success is True
    assert result.output == "输出内容"
    assert result.error is None
    assert result.exit_code == 0
    assert result.metadata == {"file": "a.py"}


def test_tool_result_failure_result_factory() -> None:
    """failure_result 应构造失败结果，含错误信息与 exit_code。"""
    result = ToolResult.failure_result("命令失败", exit_code=1, cmd="rm -rf")
    assert result.success is False
    assert result.error == "命令失败"
    assert result.exit_code == 1
    assert result.metadata == {"cmd": "rm -rf"}


def test_tool_result_defaults() -> None:
    """ToolResult 默认值应符合设计。"""
    result = ToolResult(success=True)
    assert result.output == ""
    assert result.error is None
    assert result.exit_code == 0
    assert result.metadata == {}


def test_tool_result_metadata_independent() -> None:
    """两个 ToolResult 的默认 metadata 不应共享。"""
    a = ToolResult(success=True)
    b = ToolResult(success=True)
    a.metadata["k"] = "v"
    assert b.metadata == {}


# ============================================================
# RiskLevel 测试
# ============================================================


def test_risk_level_has_three_levels() -> None:
    """RiskLevel 应包含三个等级。"""
    assert RiskLevel.READONLY.value == "readonly"
    assert RiskLevel.REVERSIBLE.value == "reversible"
    assert RiskLevel.IRREVERSIBLE.value == "irreversible"


# ============================================================
# ToolError 体系测试
# ============================================================


def test_tool_error_carries_code_and_message() -> None:
    """ToolError 应携带 code 与 message。"""
    error = ToolError("custom_code", "自定义错误")
    assert error.code == "custom_code"
    assert error.message == "自定义错误"
    assert "自定义错误" in str(error)


def test_parameter_validation_error_code() -> None:
    """ParameterValidationError 应有固定 code。"""
    error = ParameterValidationError("参数缺失")
    assert error.code == "parameter_validation_error"
    assert error.message == "参数缺失"


def test_tool_not_found_error_code() -> None:
    """ToolNotFoundError 应有固定 code 且包含工具名。"""
    error = ToolNotFoundError("missing_tool")
    assert error.code == "tool_not_found"
    assert "missing_tool" in error.message


def test_tool_execution_error_code() -> None:
    """ToolExecutionError 应有固定 code。"""
    error = ToolExecutionError("执行失败")
    assert error.code == "tool_execution_error"


# ============================================================
# ToolBase 子类测试夹具
# ============================================================


class _DummyTool(ToolBase):
    """用于测试的虚拟工具。"""

    name = "dummy"
    description = "虚拟工具，用于测试"
    parameters_schema = {
        "path": {
            "type": "string",
            "description": "文件路径",
            "required": True,
        },
        "mode": {
            "type": "string",
            "description": "模式",
            "required": False,
            "enum": ["read", "write"],
        },
        "count": {
            "type": "integer",
            "description": "次数",
            "required": False,
        },
    }
    risk_level = RiskLevel.READONLY

    def __init__(self, *, fail_with: ToolError | None = None) -> None:
        self.fail_with = fail_with
        self.last_args: dict | None = None

    async def execute(self, args: dict) -> ToolResult:
        self.last_args = args
        if self.fail_with is not None:
            raise self.fail_with
        return ToolResult.success_result(
            f"执行完成: {args.get('path')}", mode=args.get("mode")
        )


# ============================================================
# validate_args 测试
# ============================================================


def test_validate_args_passes_with_valid_args() -> None:
    """合法参数应通过校验。"""
    tool = _DummyTool()
    tool.validate_args({"path": "a.py", "mode": "read", "count": 3})


def test_validate_args_passes_with_optional_omitted() -> None:
    """可选参数缺失应通过校验。"""
    tool = _DummyTool()
    tool.validate_args({"path": "a.py"})


def test_validate_args_fails_on_missing_required() -> None:
    """缺必填参数应抛 ParameterValidationError。"""
    tool = _DummyTool()
    with pytest.raises(ParameterValidationError, match="path"):
        tool.validate_args({"mode": "read"})


def test_validate_args_fails_on_none_required() -> None:
    """必填参数为 None 应抛 ParameterValidationError。"""
    tool = _DummyTool()
    with pytest.raises(ParameterValidationError, match="path"):
        tool.validate_args({"path": None})


def test_validate_args_fails_on_wrong_type() -> None:
    """类型不匹配应抛 ParameterValidationError。"""
    tool = _DummyTool()
    with pytest.raises(ParameterValidationError, match="应为 string"):
        tool.validate_args({"path": 123})


def test_validate_args_fails_on_integer_expected_got_bool() -> None:
    """bool 不应被接受为 integer。"""
    tool = _DummyTool()
    with pytest.raises(ParameterValidationError, match="integer"):
        tool.validate_args({"path": "a.py", "count": True})


def test_validate_args_fails_on_invalid_enum() -> None:
    """enum 参数取非法值应抛 ParameterValidationError。"""
    tool = _DummyTool()
    with pytest.raises(ParameterValidationError, match="必须为"):
        tool.validate_args({"path": "a.py", "mode": "invalid"})


def test_validate_args_skips_unknown_params() -> None:
    """未知参数不应触发校验错误（由具体工具自行处理）。"""
    tool = _DummyTool()
    tool.validate_args({"path": "a.py", "unknown_param": "value"})


# ============================================================
# get_schema 测试
# ============================================================


def test_get_schema_returns_normalized_form() -> None:
    """get_schema 应返回规范化的 Function Calling schema。"""
    tool = _DummyTool()
    schema = tool.get_schema()

    assert schema["name"] == "dummy"
    assert schema["description"] == "虚拟工具，用于测试"

    params = schema["parameters"]
    assert params["type"] == "object"
    assert "properties" in params
    assert "path" in params["properties"]
    assert "mode" in params["properties"]
    assert "count" in params["properties"]
    # enum 应被保留
    assert params["properties"]["mode"]["enum"] == ["read", "write"]
    # required 列表应只含必填参数
    assert "path" in params["required"]
    assert "mode" not in params["required"]
    assert "count" not in params["required"]


def test_get_schema_required_list_correct() -> None:
    """required 列表应包含所有 required=True 的参数。"""
    tool = _DummyTool()
    schema = tool.get_schema()
    required = schema["parameters"]["required"]
    assert required == ["path"]


# ============================================================
# ToolBase 默认属性测试
# ============================================================


def test_tool_base_default_risk_level_is_readonly() -> None:
    """ToolBase 默认风险等级应为 READONLY。"""
    tool = _DummyTool()
    assert tool.risk_level == RiskLevel.READONLY


def test_tool_base_execute_called_with_validated_args() -> None:
    """execute 应收到通过校验的参数。"""
    import asyncio

    tool = _DummyTool()
    tool.validate_args({"path": "a.py", "mode": "read"})
    result = asyncio.run(tool.execute({"path": "a.py", "mode": "read"}))

    assert result.success is True
    assert "a.py" in result.output
    assert tool.last_args == {"path": "a.py", "mode": "read"}
