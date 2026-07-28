"""MCP（Model Context Protocol）客户端模块。

对应 spec Task 9：MCP 接入与 Skills 系统。

提供标准化的外部能力发现与调用接口：
- MCPClient: 管理多个 MCP 服务器连接，统一暴露工具发现与调用
- MCPServer: 服务器接口协议，可适配 stdio / SSE / HTTP 等传输层
- StdioMCPServer: 基于 stdio + JSON-RPC 2.0 的传输层实现
- MCPToolWrapper: 把 MCP 工具适配为 ToolBase 接口，注册到工具注册表
- 数据结构: MCPToolSchema / MCPToolResult / MCPToolDef / MCPResource / MCPServerConfig
- 配置加载: load_mcp_config 从 .loom/mcp.json 加载服务器配置

设计依据：
- 标准化能力发现：通过 list_tools 统一暴露外部工具 schema
- 调用回路一致：call_tool 返回 MCPToolResult，可适配为 ToolResult / Observation
- 传输层解耦：MCPServer 为 Protocol，具体实现（stdio/in-process）由使用方注入
- 零额外依赖：仅使用标准库 asyncio / json / subprocess
"""

from src.mcp.client import MCPClient
from src.mcp.config_loader import DEFAULT_CONFIG_PATH, load_mcp_config
from src.mcp.stdio_server import StdioMCPServer
from src.mcp.tool_wrapper import MCPToolWrapper
from src.mcp.types import (
    MCPError,
    MCPResource,
    MCPServerConfig,
    MCPToolDef,
    MCPToolResult,
    MCPToolSchema,
)

__all__ = [
    "MCPClient",
    "MCPError",
    "MCPResource",
    "MCPServerConfig",
    "MCPToolDef",
    "MCPToolResult",
    "MCPToolSchema",
    "MCPToolWrapper",
    "StdioMCPServer",
    "DEFAULT_CONFIG_PATH",
    "load_mcp_config",
]
