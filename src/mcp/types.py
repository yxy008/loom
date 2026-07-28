"""MCP 数据结构。

对应 spec SubTask 9.1：标准化能力发现与调用的数据结构。

设计依据：
- MCPToolSchema 与 Function Calling schema 兼容，便于注入 PromptBuilder
- MCPToolResult 与 ToolResult 字段对齐，便于 PolicyGate / Registry 适配
- MCPServerConfig 描述服务器启动方式（command/args/env），支持 stdio 传输
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# ============================================================
# MCP 错误
# ============================================================


class MCPError(Exception):
    """MCP 错误基类。

    携带错误码便于归因。MCPClient 捕获后转为失败的 MCPToolResult。
    """

    def __init__(self, code: str, message: str) -> None:
        """初始化 MCP 错误。

        Args:
            code: 错误码（如 server_not_found、tool_not_found、connection_failed）。
            message: 错误描述。
        """
        self.code = code
        self.message = message
        super().__init__(message)


# ============================================================
# MCP 工具 schema 与结果
# ============================================================


@dataclass
class MCPToolSchema:
    """MCP 工具的 schema 描述。

    与 Function Calling schema 兼容，可直接注入 PromptBuilder。

    属性说明：
    - name: 工具名（在所属服务器内唯一）
    - description: 工具描述
    - input_schema: 输入参数的 JSON Schema
    - server_name: 所属服务器名（由 MCPClient 填充，便于路由调用）
    """

    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    server_name: str = ""

    def to_function_schema(self) -> dict[str, Any]:
        """转换为 Function Calling 兼容的 schema。

        Returns:
            schema dict，含 name / description / parameters。
        """
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.input_schema,
        }


@dataclass
class MCPToolResult:
    """MCP 工具调用结果。

    字段与 ToolResult 对齐，便于适配为 Observation。

    属性说明：
    - success: 调用是否成功
    - output: 主要输出
    - error: 失败时的错误信息
    - metadata: 附加元数据
    """

    success: bool
    output: str = ""
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success_result(cls, output: str, **metadata: Any) -> "MCPToolResult":
        """构造成功结果。"""
        return cls(success=True, output=output, metadata=dict(metadata))

    @classmethod
    def failure_result(cls, error: str, **metadata: Any) -> "MCPToolResult":
        """构造失败结果。"""
        return cls(success=False, error=error, metadata=dict(metadata))


# ============================================================
# MCP 服务器配置
# ============================================================


@dataclass
class MCPServerConfig:
    """MCP 服务器配置。

    描述如何启动与连接一个 MCP 服务器。
    当前支持 stdio 传输（command + args + env），
    未来可扩展 SSE / HTTP 传输。

    属性说明：
    - name: 服务器名（唯一标识，用于路由工具调用）
    - command: 启动命令（stdio 传输时使用）
    - args: 命令参数
    - env: 环境变量
    - transport: 传输类型（"stdio" / "sse" / "http"，当前只实现 stdio）
    - enabled: 是否启用（False 时跳过连接）
    - cwd: 子进程工作目录（可选，None 时继承当前进程工作目录）
    """

    name: str
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    transport: str = "stdio"
    enabled: bool = True
    cwd: str | None = None


# ============================================================
# MCP 工具定义与资源（轻量数据载体，便于跨层传递）
# ============================================================


@dataclass
class MCPToolDef:
    """MCP 工具定义（轻量数据载体）。

    与 MCPToolSchema 字段对齐，但不含方法，便于在 ToolWrapper、
    配置加载等场景作为纯数据传递。

    属性说明：
    - name: 工具名（如 "search_messages"）
    - description: 工具描述
    - input_schema: JSON Schema 输入定义
    - server_name: 所属服务器名
    """

    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)
    server_name: str = ""

    @classmethod
    def from_schema(cls, schema: "MCPToolSchema") -> "MCPToolDef":
        """从 MCPToolSchema 构造 MCPToolDef。

        Args:
            schema: 已发现工具的 schema（含 server_name）。

        Returns:
            等价的 MCPToolDef 实例。
        """
        return cls(
            name=schema.name,
            description=schema.description,
            input_schema=dict(schema.input_schema),
            server_name=schema.server_name,
        )


@dataclass
class MCPResource:
    """MCP 资源。

    描述 MCP 服务器暴露的资源（如文件、数据库表等）。
    当前仅作数据载体，资源读取能力后续按需实现。

    属性说明：
    - uri: 资源 URI（如 "file:///path/to/file"）
    - name: 资源名
    - description: 资源描述
    - server_name: 所属服务器名
    """

    uri: str
    name: str
    description: str = ""
    server_name: str = ""
