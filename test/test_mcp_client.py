"""MCP 客户端测试用例。

覆盖 src/mcp/client.py 的主要功能：
- MCPClient 服务器注册与重名检查
- MCPClient connect / disconnect / is_connected
- MCPClient list_tools / list_all_tools
- MCPClient call_tool 成功与失败处理
- MCPClient connect_all / disconnect_all
- MCPClient 错误转为失败 MCPToolResult

使用 asyncio.run() 避免引入 pytest-asyncio 依赖。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from src.mcp.client import MCPClient
from src.mcp.types import (
    MCPError,
    MCPToolResult,
    MCPToolSchema,
    MCPServerConfig,
)


# ============================================================
# 测试辅助：进程内 MCP 服务器
# ============================================================


class _InProcessServer:
    """进程内 MCP 服务器（用于测试）。

    不通过 stdio 通信，直接在进程内调用 handler。
    """

    def __init__(
        self,
        name: str,
        tools: list[MCPToolSchema] | None = None,
        handler: Any = None,
        *,
        connect_fails: bool = False,
    ) -> None:
        self.name = name
        self._tools = tools or []
        self._handler = handler
        self._connect_fails = connect_fails
        self.connected = False
        self.connect_calls = 0
        self.disconnect_calls = 0

    async def connect(self) -> None:
        self.connect_calls += 1
        if self._connect_fails:
            raise RuntimeError("连接失败")
        self.connected = True

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        self.connected = False

    async def list_tools(self) -> list[MCPToolSchema]:
        if not self.connected:
            raise MCPError("server_not_connected", "服务器未连接")
        return list(self._tools)

    async def call_tool(
        self, tool_name: str, args: dict[str, Any]
    ) -> MCPToolResult:
        if not self.connected:
            raise MCPError("server_not_connected", "服务器未连接")
        if self._handler is None:
            return MCPToolResult.success_result(f"{tool_name} called")
        return self._handler(tool_name, args)


def _make_tool(name: str, description: str = "") -> MCPToolSchema:
    """构造测试用工具 schema。"""
    return MCPToolSchema(
        name=name,
        description=description,
        input_schema={"type": "object", "properties": {}},
    )


def _run(coro: Any) -> Any:
    """同步运行协程。"""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_closed():
            raise RuntimeError("loop closed")
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


# ============================================================
# 服务器注册测试
# ============================================================


def test_register_server_basic() -> None:
    """应能注册服务器并查询。"""
    client = MCPClient()
    server = _InProcessServer("math")

    result = client.register_server(server)

    assert result is client  # 链式调用
    assert "math" in client.list_servers()
    assert len(client) == 1


def test_register_server_with_config() -> None:
    """应能带配置注册服务器。"""
    client = MCPClient()
    server = _InProcessServer("math")
    config = MCPServerConfig(name="math", command="python")

    client.register_server(server, config)

    assert client.is_connected("math") is False


def test_register_server_duplicate_raises() -> None:
    """重复注册同名服务器应抛 MCPError。"""
    client = MCPClient()
    client.register_server(_InProcessServer("math"))

    with pytest.raises(MCPError, match="服务器已存在"):
        client.register_server(_InProcessServer("math"))


def test_register_server_empty_name_raises() -> None:
    """注册空名服务器应抛 MCPError。"""
    client = MCPClient()
    empty_server = _InProcessServer("")

    with pytest.raises(MCPError, match="name 不能为空"):
        client.register_server(empty_server)


def test_get_server_returns_instance() -> None:
    """get_server 应返回已注册的服务器实例。"""
    client = MCPClient()
    server = _InProcessServer("math")
    client.register_server(server)

    assert client.get_server("math") is server
    assert client.get_server("not_exist") is None


# ============================================================
# 连接管理测试
# ============================================================


def test_connect_server() -> None:
    """应能连接已注册的服务器。"""
    client = MCPClient()
    server = _InProcessServer("math")
    client.register_server(server)

    _run(client.connect("math"))

    assert client.is_connected("math") is True
    assert server.connected is True


def test_connect_idempotent() -> None:
    """重复连接应幂等。"""
    client = MCPClient()
    server = _InProcessServer("math")
    client.register_server(server)

    _run(client.connect("math"))
    _run(client.connect("math"))

    assert server.connect_calls == 1  # 第二次未实际调用 connect


def test_connect_not_registered_raises() -> None:
    """连接未注册的服务器应抛 MCPError。"""
    client = MCPClient()

    with pytest.raises(MCPError, match="服务器未注册"):
        _run(client.connect("not_exist"))


def test_connect_failure_wrapped() -> None:
    """连接失败应包装为 MCPError。"""
    client = MCPClient()
    client.register_server(_InProcessServer("math", connect_fails=True))

    with pytest.raises(MCPError, match="连接失败"):
        _run(client.connect("math"))


def test_disconnect_server() -> None:
    """应能断开已连接的服务器。"""
    client = MCPClient()
    server = _InProcessServer("math")
    client.register_server(server)
    _run(client.connect("math"))

    _run(client.disconnect("math"))

    assert client.is_connected("math") is False
    assert server.connected is False
    assert server.disconnect_calls == 1


def test_disconnect_idempotent() -> None:
    """断开未连接的服务器应幂等。"""
    client = MCPClient()
    server = _InProcessServer("math")
    client.register_server(server)

    _run(client.disconnect("math"))  # 未连接也不断开

    assert server.disconnect_calls == 0


def test_disconnect_all() -> None:
    """应能断开所有已连接的服务器。"""
    client = MCPClient()
    s1 = _InProcessServer("math")
    s2 = _InProcessServer("github")
    client.register_server(s1)
    client.register_server(s2)
    _run(client.connect("math"))
    _run(client.connect("github"))

    _run(client.disconnect_all())

    assert not client.is_connected("math")
    assert not client.is_connected("github")


def test_connect_all() -> None:
    """应能连接所有已注册的服务器。"""
    client = MCPClient()
    s1 = _InProcessServer("math")
    s2 = _InProcessServer("github")
    client.register_server(s1, MCPServerConfig(name="math"))
    client.register_server(s2, MCPServerConfig(name="github"))

    results = _run(client.connect_all())

    assert results["math"] is True
    assert results["github"] is True
    assert client.is_connected("math")
    assert client.is_connected("github")


def test_connect_all_skips_disabled() -> None:
    """connect_all 应跳过 enabled=False 的服务器。"""
    client = MCPClient()
    server = _InProcessServer("math")
    client.register_server(server, MCPServerConfig(name="math", enabled=False))

    results = _run(client.connect_all())

    assert results["math"] is False
    assert not client.is_connected("math")


# ============================================================
# 工具发现测试
# ============================================================


def test_list_tools() -> None:
    """应能列出已连接服务器的工具。"""
    client = MCPClient()
    tools = [_make_tool("add", "加法"), _make_tool("sub", "减法")]
    client.register_server(_InProcessServer("math", tools=tools))
    _run(client.connect("math"))

    result = _run(client.list_tools("math"))

    assert len(result) == 2
    assert result[0].name == "add"
    assert result[0].server_name == "math"  # 应填充 server_name
    assert result[1].server_name == "math"


def test_list_tools_not_connected_raises() -> None:
    """list_tools 未连接服务器应抛 MCPError。"""
    client = MCPClient()
    client.register_server(_InProcessServer("math"))

    with pytest.raises(MCPError, match="未连接"):
        _run(client.list_tools("math"))


def test_list_all_tools_aggregates() -> None:
    """list_all_tools 应聚合所有已连接服务器的工具。"""
    client = MCPClient()
    client.register_server(
        _InProcessServer("math", [_make_tool("add")])
    )
    client.register_server(
        _InProcessServer("github", [_make_tool("search")])
    )
    _run(client.connect("math"))
    _run(client.connect("github"))

    all_tools = _run(client.list_all_tools())

    assert len(all_tools) == 2
    tool_names = {t.name for t in all_tools}
    assert tool_names == {"add", "search"}


def test_list_all_tools_skips_disconnected() -> None:
    """list_all_tools 应跳过未连接的服务器。"""
    client = MCPClient()
    client.register_server(
        _InProcessServer("math", [_make_tool("add")])
    )
    client.register_server(
        _InProcessServer("github", [_make_tool("search")])
    )
    _run(client.connect("math"))
    # github 未连接

    all_tools = _run(client.list_all_tools())

    assert len(all_tools) == 1
    assert all_tools[0].name == "add"


# ============================================================
# 工具调用测试
# ============================================================


def test_call_tool_success() -> None:
    """应能成功调用工具。"""
    client = MCPClient()
    client.register_server(_InProcessServer("math"))
    _run(client.connect("math"))

    result = _run(client.call_tool("math", "add", {"a": 1, "b": 2}))

    assert result.success is True
    assert "add" in result.output


def test_call_tool_with_handler() -> None:
    """应能通过 handler 自定义工具行为。"""
    def handler(tool_name: str, args: dict[str, Any]) -> MCPToolResult:
        if tool_name == "add":
            return MCPToolResult.success_result(str(args["a"] + args["b"]))
        return MCPToolResult.failure_result(f"未知工具: {tool_name}")

    client = MCPClient()
    client.register_server(_InProcessServer("math", handler=handler))
    _run(client.connect("math"))

    result = _run(client.call_tool("math", "add", {"a": 1, "b": 2}))

    assert result.success is True
    assert result.output == "3"


def test_call_tool_not_connected_returns_failure() -> None:
    """调用未连接服务器的工具应返回失败结果（不抛异常）。"""
    client = MCPClient()
    client.register_server(_InProcessServer("math"))

    result = _run(client.call_tool("math", "add", {}))

    assert result.success is False
    assert "未连接" in (result.error or "")
    assert result.metadata.get("error_code") == "server_not_connected"


def test_call_tool_not_registered_returns_failure() -> None:
    """调用未注册服务器的工具应返回失败结果。"""
    client = MCPClient()

    result = _run(client.call_tool("not_exist", "add", {}))

    assert result.success is False
    assert result.metadata.get("error_code") == "server_not_found"


def test_call_tool_handler_exception_returns_failure() -> None:
    """工具 handler 抛异常应转为失败 MCPToolResult。"""
    def handler(tool_name: str, args: dict[str, Any]) -> MCPToolResult:
        raise ValueError("handler 内部错误")

    client = MCPClient()
    client.register_server(_InProcessServer("math", handler=handler))
    _run(client.connect("math"))

    result = _run(client.call_tool("math", "add", {}))

    assert result.success is False
    assert "未预期异常" in (result.error or "")
    assert result.metadata.get("error_code") == "unexpected_error"


# ============================================================
# 查询方法测试
# ============================================================


def test_list_servers() -> None:
    """list_servers 应返回所有已注册服务器名。"""
    client = MCPClient()
    client.register_server(_InProcessServer("math"))
    client.register_server(_InProcessServer("github"))

    names = client.list_servers()

    assert set(names) == {"math", "github"}


def test_len_returns_count() -> None:
    """__len__ 应返回已注册服务器数量。"""
    client = MCPClient()
    assert len(client) == 0

    client.register_server(_InProcessServer("math"))
    assert len(client) == 1

    client.register_server(_InProcessServer("github"))
    assert len(client) == 2
