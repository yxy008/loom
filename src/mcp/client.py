"""MCP 客户端。

对应 spec SubTask 9.1：实现 MCP 客户端接入（标准化能力发现与调用）。

MCPClient 管理多个 MCPServer 连接，提供统一的工具发现与调用接口：
- connect: 注册并连接一个服务器
- disconnect: 断开服务器连接
- list_tools: 列出指定服务器的工具
- list_all_tools: 列出所有已连接服务器的工具
- call_tool: 调用指定服务器的工具

设计依据：
- 传输层解耦：MCPServer 为 Protocol，具体实现由使用方注入
- 工具路由：通过 server_name 路由调用到正确的服务器
- 错误不抛上层：所有错误转为失败的 MCPToolResult
- 与 PolicyGate 集成：MCP 工具可注册到 ToolRegistry 或通过 PolicyGate 检查
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from src.mcp.types import (
    MCPError,
    MCPToolResult,
    MCPToolSchema,
    MCPServerConfig,
)


@runtime_checkable
class MCPServer(Protocol):
    """MCP 服务器接口协议。

    定义服务器需要实现的方法，便于适配不同的传输层（stdio / SSE / HTTP）。
    具体实现可以是：
    - StdioMCPServer: 通过子进程 stdio 通信
    - InProcessMCPServer: 进程内直接调用（用于测试）
    - SSEMCPServer: 通过 SSE 通信
    """

    name: str

    async def connect(self) -> None:
        """连接服务器。

        Raises:
            MCPError: 连接失败时。
        """
        ...

    async def disconnect(self) -> None:
        """断开服务器连接。

        Raises:
            MCPError: 断开失败时。
        """
        ...

    async def list_tools(self) -> list[MCPToolSchema]:
        """列出服务器提供的工具。

        Returns:
            工具 schema 列表。

        Raises:
            MCPError: 列出失败时。
        """
        ...

    async def call_tool(
        self, tool_name: str, args: dict[str, Any]
    ) -> MCPToolResult:
        """调用服务器上的工具。

        Args:
            tool_name: 工具名。
            args: 工具参数。

        Returns:
            工具调用结果。

        Raises:
            MCPError: 调用失败时。
        """
        ...


class MCPClient:
    """MCP 客户端。

    管理多个 MCP 服务器连接，提供统一的工具发现与调用接口。

    设计原则：
    - 服务器名唯一：重复注册抛 MCPError
    - 工具路由：通过 server_name 路由调用
    - 错误不抛上层：调用失败转为失败的 MCPToolResult
    - 连接状态跟踪：记录每个服务器的连接状态

    使用示例：
        client = MCPClient()
        client.register_server(InProcessMCPServer("math", ...))
        await client.connect("math")
        tools = await client.list_tools("math")
        result = await client.call_tool("math", "add", {"a": 1, "b": 2})
    """

    def __init__(self) -> None:
        """初始化空客户端。"""
        self._servers: dict[str, MCPServer] = {}
        self._connected: dict[str, bool] = {}
        self._configs: dict[str, MCPServerConfig] = {}
        # 工具名 -> 服务器名 的路由映射（list_tools 时自动填充）
        self._tool_to_server: dict[str, str] = {}

    # ------------------------------------------------------------
    # 服务器注册与连接管理
    # ------------------------------------------------------------

    def register_server(
        self,
        server: MCPServer,
        config: MCPServerConfig | None = None,
    ) -> "MCPClient":
        """注册服务器（未连接）。

        Args:
            server: 服务器实例，需有非空 name。
            config: 服务器配置（可选，用于记录元数据）。

        Returns:
            self，支持链式调用。

        Raises:
            MCPError: 服务器名为空或已存在同名服务器。
        """
        name = getattr(server, "name", "")
        if not name:
            raise MCPError("invalid_server", "服务器 name 不能为空")
        if name in self._servers:
            raise MCPError("server_exists", f"服务器已存在: {name}")
        self._servers[name] = server
        self._connected[name] = False
        if config is not None:
            self._configs[name] = config
        return self

    async def connect(self, server_name: str) -> None:
        """连接指定服务器。

        Args:
            server_name: 服务器名。

        Raises:
            MCPError: 服务器未注册或连接失败时。
        """
        server = self._require_server(server_name)
        if self._connected.get(server_name, False):
            return  # 已连接，幂等
        try:
            await server.connect()
            self._connected[server_name] = True
        except MCPError:
            raise
        except Exception as error:  # noqa: BLE001
            raise MCPError(
                "connection_failed",
                f"连接服务器 '{server_name}' 失败: {type(error).__name__}: {error}",
            ) from error

    async def connect_all(self) -> dict[str, bool]:
        """连接所有已注册且 enabled 的服务器。

        Returns:
            服务器名到连接结果的映射（True 表示成功）。
        """
        results: dict[str, bool] = {}
        for name, config in self._configs.items():
            if not config.enabled:
                results[name] = False
                continue
            try:
                await self.connect(name)
                results[name] = True
            except MCPError:
                results[name] = False
        # 没有配置的服务器也尝试连接
        for name in self._servers:
            if name in results:
                continue
            try:
                await self.connect(name)
                results[name] = True
            except MCPError:
                results[name] = False
        return results

    async def disconnect(self, server_name: str) -> None:
        """断开指定服务器连接。

        Args:
            server_name: 服务器名。

        Raises:
            MCPError: 服务器未注册或断开失败时。
        """
        server = self._require_server(server_name)
        if not self._connected.get(server_name, False):
            return  # 未连接，幂等
        try:
            await server.disconnect()
            self._connected[server_name] = False
        except MCPError:
            raise
        except Exception as error:  # noqa: BLE001
            raise MCPError(
                "disconnect_failed",
                f"断开服务器 '{server_name}' 失败: {type(error).__name__}: {error}",
            ) from error

    async def disconnect_all(self) -> None:
        """断开所有已连接的服务器。"""
        for name in list(self._servers.keys()):
            if self._connected.get(name, False):
                try:
                    await self.disconnect(name)
                except MCPError:
                    # 断开失败不中断其他服务器
                    pass

    def is_connected(self, server_name: str) -> bool:
        """检查服务器是否已连接。

        Args:
            server_name: 服务器名。

        Returns:
            是否已连接。
        """
        return self._connected.get(server_name, False)

    # ------------------------------------------------------------
    # 工具发现与调用
    # ------------------------------------------------------------

    async def list_tools(self, server_name: str) -> list[MCPToolSchema]:
        """列出指定服务器的工具。

        Args:
            server_name: 服务器名。

        Returns:
            工具 schema 列表（已填充 server_name 字段）。

        Raises:
            MCPError: 服务器未注册或未连接时。
        """
        server = self._require_connected(server_name)
        try:
            tools = await server.list_tools()
        except MCPError:
            raise
        except Exception as error:  # noqa: BLE001
            raise MCPError(
                "list_tools_failed",
                f"列出服务器 '{server_name}' 工具失败: "
                f"{type(error).__name__}: {error}",
            ) from error

        # 填充 server_name 便于路由，同时维护 tool -> server 映射
        for tool in tools:
            tool.server_name = server_name
            self._tool_to_server[tool.name] = server_name
        return tools

    async def list_all_tools(self) -> list[MCPToolSchema]:
        """列出所有已连接服务器的工具。

        Returns:
            所有已连接服务器的工具 schema 列表。
        """
        all_tools: list[MCPToolSchema] = []
        for name in self._servers:
            if not self._connected.get(name, False):
                continue
            try:
                tools = await self.list_tools(name)
                all_tools.extend(tools)
            except MCPError:
                # 单个服务器失败不中断其他服务器
                continue
        return all_tools

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        args: dict[str, Any],
    ) -> MCPToolResult:
        """调用指定服务器的工具。

        Args:
            server_name: 服务器名。
            tool_name: 工具名。
            args: 工具参数。

        Returns:
            工具调用结果。所有错误转为失败的 MCPToolResult，不抛异常。
        """
        try:
            server = self._require_connected(server_name)
        except MCPError as error:
            return MCPToolResult.failure_result(
                error.message,
                error_code=error.code,
                server_name=server_name,
            )

        try:
            return await server.call_tool(tool_name, args)
        except MCPError as error:
            return MCPToolResult.failure_result(
                error.message,
                error_code=error.code,
                server_name=server_name,
                tool_name=tool_name,
            )
        except Exception as error:  # noqa: BLE001
            return MCPToolResult.failure_result(
                f"工具调用抛出未预期异常: {type(error).__name__}: {error}",
                error_code="unexpected_error",
                server_name=server_name,
                tool_name=tool_name,
            )

    # ------------------------------------------------------------
    # 查询方法
    # ------------------------------------------------------------

    def list_servers(self) -> list[str]:
        """列出所有已注册的服务器名。

        Returns:
            服务器名列表。
        """
        return list(self._servers.keys())

    def get_server(self, server_name: str) -> MCPServer | None:
        """获取服务器实例。

        Args:
            server_name: 服务器名。

        Returns:
            服务器实例，不存在时返回 None。
        """
        return self._servers.get(server_name)

    def __len__(self) -> int:
        """返回已注册服务器数量。"""
        return len(self._servers)

    # ------------------------------------------------------------
    # stdio 便捷方法与按工具名路由
    # ------------------------------------------------------------

    def register_stdio(self, config: MCPServerConfig) -> "MCPClient":
        """从配置创建 StdioMCPServer 并注册（不连接）。

        便于从配置文件批量注册 stdio 服务器，后续可用 connect_all 或
        connect(name) 建立连接。重复名会抛 MCPError（由 register_server 处理）。

        Args:
            config: MCP 服务器配置。

        Returns:
            self，支持链式调用。
        """
        # 延迟导入避免循环依赖
        from src.mcp.stdio_server import StdioMCPServer

        server = StdioMCPServer(config)
        self.register_server(server, config)
        return self

    async def connect_config(self, config: MCPServerConfig) -> None:
        """从配置创建并连接 stdio MCP 服务器。

        若同名服务器尚未注册则先注册，再建立连接。

        Args:
            config: MCP 服务器配置。

        Raises:
            MCPError: 连接失败时。
        """
        if config.name not in self._servers:
            self.register_stdio(config)
        await self.connect(config.name)

    def has_tool(self, name: str) -> bool:
        """是否已加载指定工具（基于已发现的 tool -> server 映射）。

        Args:
            name: 工具名。

        Returns:
            工具是否已发现。
        """
        return name in self._tool_to_server

    def get_tool_server(self, tool_name: str) -> str | None:
        """查询工具所属的服务器名。

        Args:
            tool_name: 工具名。

        Returns:
            服务器名，未发现时返回 None。
        """
        return self._tool_to_server.get(tool_name)

    async def call_tool_by_name(
        self, tool_name: str, arguments: dict[str, Any]
    ) -> MCPToolResult:
        """按工具名路由调用（自动查找所属服务器）。

        供 MCPToolWrapper 使用：调用方只需工具名，路由由本方法完成。
        未找到工具时返回失败的 MCPToolResult（不抛异常）。

        Args:
            tool_name: 工具名。
            arguments: 工具参数。

        Returns:
            工具调用结果。
        """
        server_name = self._tool_to_server.get(tool_name)
        if server_name is None:
            return MCPToolResult.failure_result(
                f"未找到工具：{tool_name}",
                error_code="tool_not_found",
                tool_name=tool_name,
            )
        return await self.call_tool(server_name, tool_name, arguments)

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _require_server(self, server_name: str) -> MCPServer:
        """获取服务器，不存在时抛 MCPError。

        Args:
            server_name: 服务器名。

        Returns:
            服务器实例。

        Raises:
            MCPError: 服务器未注册时。
        """
        server = self._servers.get(server_name)
        if server is None:
            raise MCPError(
                "server_not_found",
                f"服务器未注册: {server_name}",
            )
        return server

    def _require_connected(self, server_name: str) -> MCPServer:
        """获取已连接的服务器，未注册或未连接时抛 MCPError。

        Args:
            server_name: 服务器名。

        Returns:
            服务器实例。

        Raises:
            MCPError: 服务器未注册或未连接时。
        """
        server = self._require_server(server_name)
        if not self._connected.get(server_name, False):
            raise MCPError(
                "server_not_connected",
                f"服务器未连接: {server_name}",
            )
        return server
