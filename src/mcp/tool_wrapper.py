"""MCP 工具包装器：把 MCP 工具适配为 ToolBase 接口。

对应任务：MCP 工具集成到工具注册表。

MCPToolWrapper 持有一个 MCPToolDef 与 MCPClient 引用：
- execute: 通过 MCPClient.call_tool_by_name 路由调用，把 MCPToolResult 转为 ToolResult
- get_schema: 返回 MCP 工具的原始 JSON Schema（让模型看到真实参数定义）

设计依据：
- 参数校验委托给 MCP 服务器：MCP input_schema 是标准 JSON Schema，
  与 ToolBase 的 parameters_schema 格式不同，这里不做本地校验，
  validate_args 在空 parameters_schema 下直接通过
- 风险等级默认 READONLY：MCP 工具行为未知，按最保守处理
- 调用失败不抛异常：MCPClient.call_tool_by_name 已转为 MCPToolResult，
  这里再转为 ToolResult.failure_result，与现有工具错误处理一致
"""

from __future__ import annotations

from typing import Any

from src.mcp.client import MCPClient
from src.mcp.types import MCPToolDef
from src.tools.base import RiskLevel, ToolBase, ToolResult


class MCPToolWrapper(ToolBase):
    """MCP 工具包装器：把 MCP 工具适配为 ToolBase 接口。

    用 MCPToolDef 初始化，保存 MCPClient 引用。execute 时通过客户端
    按工具名路由调用对应 MCP 服务器，并把 MCPToolResult 转为 ToolResult。

    属性说明：
    - name: 工具名（取自 tool_def）
    - description: 工具描述（取自 tool_def）
    - parameters_schema: 空字典（参数校验委托给 MCP 服务器）
    - risk_level: READONLY（MCP 工具行为未知，按最保守处理）
    - _client: MCPClient 引用
    - _input_schema: MCP 工具的原始 JSON Schema
    - _server_name: 工具所属服务器名
    """

    def __init__(self, tool_def: MCPToolDef, client: MCPClient) -> None:
        """用 MCPToolDef 初始化，保存 client 引用。

        Args:
            tool_def: MCP 工具定义（含 name / description / input_schema / server_name）。
            client: 已连接的 MCPClient，用于路由调用。
        """
        self.name = tool_def.name
        self.description = tool_def.description
        self._client = client
        self._input_schema = tool_def.input_schema
        self._server_name = tool_def.server_name
        # parameters_schema 留空：MCP input_schema 是标准 JSON Schema，
        # 与 ToolBase 的 parameters_schema 格式不同，校验委托给 MCP 服务器
        self.parameters_schema: dict[str, dict[str, Any]] = {}
        self.risk_level = RiskLevel.READONLY

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """调用 MCP 客户端执行工具。

        通过 MCPClient.call_tool_by_name 按工具名路由到所属服务器，
        把返回的 MCPToolResult 转为 ToolResult。

        Args:
            args: 已通过 validate_args 校验的参数 dict（本工具不做校验）。

        Returns:
            ToolResult，含 success / output / error。
        """
        result = await self._client.call_tool_by_name(self.name, args)
        if result.success:
            return ToolResult.success_result(
                result.output,
                server_name=self._server_name,
            )
        return ToolResult.failure_result(
            result.error or "MCP 工具调用失败",
            server_name=self._server_name,
        )

    def get_schema(self) -> dict[str, Any]:
        """返回 Function Calling 兼容的工具 schema。

        覆盖基类实现，直接使用 MCP 工具的原始 JSON Schema 作为 parameters，
        让模型看到真实的参数定义（基类 _normalize_parameters_schema 会丢失信息）。

        Returns:
            schema dict，含 name / description / parameters。
        """
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self._input_schema,
        }
