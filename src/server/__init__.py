"""Agent Loom 后端服务模块。

把现有 Agent 核心（ModelClient / AgentLoop / ContractBuilder / ToolRegistry）
包装成 HTTP/WebSocket 服务，供 IDE 插件（VSCode / JetBrains）接入。

设计原则：
- 不修改现有 src/cli/、src/agent/ 等核心模块
- 复用 DefaultTaskRunner 与 CLIApp 的事件流机制
- 通过 JSON-RPC 2.0 协议与客户端通信
- EventBus 事件自动转发到 WebSocket 连接

启动方式：
    python -m src.server
    python -m src.server --host 0.0.0.0 --port 8765
"""

from src.server.app import create_app, run_server
from src.server.protocol import (
    JSONRPCError,
    JSONRPCRequest,
    JSONRPCResponse,
    parse_message,
)

__all__ = [
    "create_app",
    "run_server",
    "JSONRPCRequest",
    "JSONRPCResponse",
    "JSONRPCError",
    "parse_message",
]
