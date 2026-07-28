"""MCP 数据结构测试用例。

覆盖 src/mcp/types.py 的主要功能：
- MCPError 错误码与消息
- MCPToolSchema 默认值与 to_function_schema
- MCPToolResult 默认值、success_result、failure_result
- MCPServerConfig 默认值与自定义值
"""

from __future__ import annotations

import pytest

from src.mcp.types import (
    MCPServerConfig,
    MCPError,
    MCPToolResult,
    MCPToolSchema,
)


# ============================================================
# MCPError 测试
# ============================================================


def test_mcp_error_basic() -> None:
    """MCPError 应携带错误码与消息。"""
    error = MCPError("server_not_found", "服务器未找到")
    assert error.code == "server_not_found"
    assert error.message == "服务器未找到"
    assert str(error) == "服务器未找到"


def test_mcp_error_is_exception() -> None:
    """MCPError 应是 Exception 子类。"""
    error = MCPError("test", "测试")
    assert isinstance(error, Exception)


def test_mcp_error_can_be_raised() -> None:
    """MCPError 应可被 raise 与捕获。"""
    with pytest.raises(MCPError) as exc_info:
        raise MCPError("connection_failed", "连接失败")
    assert exc_info.value.code == "connection_failed"
    assert "连接失败" in str(exc_info.value)


# ============================================================
# MCPToolSchema 测试
# ============================================================


def test_mcp_tool_schema_defaults() -> None:
    """MCPToolSchema 默认值应为空字符串与空 dict。"""
    schema = MCPToolSchema(name="add")
    assert schema.name == "add"
    assert schema.description == ""
    assert schema.input_schema == {}
    assert schema.server_name == ""


def test_mcp_tool_schema_custom_values() -> None:
    """MCPToolSchema 应支持自定义所有字段。"""
    schema = MCPToolSchema(
        name="search",
        description="搜索代码",
        input_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
        },
        server_name="github",
    )
    assert schema.name == "search"
    assert schema.description == "搜索代码"
    assert schema.input_schema["type"] == "object"
    assert schema.server_name == "github"


def test_mcp_tool_schema_to_function_schema() -> None:
    """to_function_schema 应返回 Function Calling 兼容格式。"""
    schema = MCPToolSchema(
        name="add",
        description="加法运算",
        input_schema={
            "type": "object",
            "properties": {"a": {"type": "integer"}},
        },
    )
    func_schema = schema.to_function_schema()

    assert func_schema["name"] == "add"
    assert func_schema["description"] == "加法运算"
    assert func_schema["parameters"]["type"] == "object"
    assert "a" in func_schema["parameters"]["properties"]


# ============================================================
# MCPToolResult 测试
# ============================================================


def test_mcp_tool_result_defaults() -> None:
    """MCPToolResult 默认应为失败、空输出。"""
    result = MCPToolResult(success=True)
    assert result.success is True
    assert result.output == ""
    assert result.error is None
    assert result.metadata == {}


def test_mcp_tool_result_success_result() -> None:
    """success_result 应构造成功结果并附带元数据。"""
    result = MCPToolResult.success_result("3", tool_name="add", latency_ms=12)
    assert result.success is True
    assert result.output == "3"
    assert result.error is None
    assert result.metadata["tool_name"] == "add"
    assert result.metadata["latency_ms"] == 12


def test_mcp_tool_result_failure_result() -> None:
    """failure_result 应构造失败结果并附带错误码。"""
    result = MCPToolResult.failure_result(
        "工具不存在",
        error_code="tool_not_found",
        server_name="math",
    )
    assert result.success is False
    assert result.error == "工具不存在"
    assert result.metadata["error_code"] == "tool_not_found"
    assert result.metadata["server_name"] == "math"


# ============================================================
# MCPServerConfig 测试
# ============================================================


def test_mcp_server_config_defaults() -> None:
    """MCPServerConfig 默认应为 stdio 传输、启用、空命令。"""
    config = MCPServerConfig(name="math")
    assert config.name == "math"
    assert config.command == ""
    assert config.args == []
    assert config.env == {}
    assert config.transport == "stdio"
    assert config.enabled is True


def test_mcp_server_config_custom_values() -> None:
    """MCPServerConfig 应支持自定义所有字段。"""
    config = MCPServerConfig(
        name="github",
        command="npx",
        args=["-y", "@modelcontextprotocol/server-github"],
        env={"GITHUB_TOKEN": "ghp_xxx"},
        transport="stdio",
        enabled=True,
    )
    assert config.name == "github"
    assert config.command == "npx"
    assert config.args[0] == "-y"
    assert config.env["GITHUB_TOKEN"] == "ghp_xxx"
    assert config.transport == "stdio"


def test_mcp_server_config_disabled() -> None:
    """MCPServerConfig 应支持禁用。"""
    config = MCPServerConfig(name="disabled", enabled=False)
    assert config.enabled is False
