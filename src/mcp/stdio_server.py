"""stdio 传输的 MCP 服务器实现。

对应任务：MCP 协议接入（stdio 传输）。

通过子进程的 stdin/stdout 收发 JSON-RPC 2.0 消息，符合 MCP 协议规范：
- connect: 启动子进程，发送 initialize 握手 + notifications/initialized 通知
- list_tools: 发送 tools/list 获取工具列表
- call_tool: 发送 tools/call 调用工具
- disconnect: 终止子进程并关闭流

设计依据：
- 实现 MCPServer Protocol，可注册到 MCPClient（不破坏现有注入式架构）
- 仅依赖标准库 asyncio / json / os，零额外依赖
- 错误统一转为 MCPError，调用失败转为 MCPToolResult.failure_result
- 后台排空 stderr，避免管道缓冲区写满导致子进程阻塞
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from src.mcp.types import (
    MCPError,
    MCPToolResult,
    MCPToolSchema,
    MCPServerConfig,
)


# MCP 协议版本
_MCP_PROTOCOL_VERSION = "2024-11-05"
# 客户端信息
_CLIENT_INFO: dict[str, str] = {"name": "loom", "version": "1.0.0"}
# 单次请求默认超时（秒）
_REQUEST_TIMEOUT: float = 30.0
# 终止子进程后等待退出的超时（秒）
_TERMINATE_TIMEOUT: float = 5.0


class StdioMCPServer:
    """基于 stdio 的 MCP 服务器实现。

    通过 asyncio 子进程与 MCP 服务器通信，使用 JSON-RPC 2.0 over stdio 协议。
    实现 MCPServer Protocol，可注册到 MCPClient。

    属性说明：
    - name: 服务器名（取自配置，用于路由）
    - _config: 服务器配置
    - _process: 子进程对象（连接后非 None）
    - _request_id: JSON-RPC 请求 id 自增计数器
    - _stderr_task: 后台排空 stderr 的任务
    """

    def __init__(self, config: MCPServerConfig) -> None:
        """初始化。

        Args:
            config: 服务器配置（含 command / args / env / cwd）。
        """
        self.name = config.name
        self._config = config
        self._process: asyncio.subprocess.Process | None = None
        self._request_id = 0
        self._stderr_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------
    # MCPServer Protocol 实现
    # ------------------------------------------------------------

    async def connect(self) -> None:
        """启动子进程并发送 initialize 握手。

        幂等：已启动且未结束时直接返回。

        Raises:
            MCPError: 启动失败或握手失败时。
        """
        # 已启动且未结束，幂等返回
        if self._process is not None and self._process.returncode is None:
            return

        # 构造环境变量：继承当前进程环境，再叠加配置的 env
        env = dict(os.environ)
        env.update(self._config.env)

        # 启动子进程
        try:
            self._process = await asyncio.create_subprocess_exec(
                self._config.command,
                *self._config.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=self._config.cwd,
            )
        except FileNotFoundError as error:
            raise MCPError(
                "connection_failed",
                f"启动 MCP 服务器 '{self.name}' 失败，命令不存在："
                f"{self._config.command}",
            ) from error
        except OSError as error:
            raise MCPError(
                "connection_failed",
                f"启动 MCP 服务器 '{self.name}' 失败：{error}",
            ) from error

        # 后台排空 stderr，防止子进程因 stderr 缓冲区写满而阻塞
        self._start_stderr_drain()

        # 发送 initialize 握手
        try:
            await self._send_request(
                "initialize",
                {
                    "protocolVersion": _MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": _CLIENT_INFO,
                },
            )
            # 握手成功后发送 notifications/initialized 通知（无 id，不等待响应）
            await self._send_notification("notifications/initialized", {})
        except MCPError:
            await self._kill_process()
            raise
        except Exception as error:  # noqa: BLE001
            await self._kill_process()
            raise MCPError(
                "connection_failed",
                f"MCP 服务器 '{self.name}' initialize 握手失败："
                f"{type(error).__name__}: {error}",
            ) from error

    async def disconnect(self) -> None:
        """终止子进程并清理资源。幂等。"""
        await self._kill_process()

    async def list_tools(self) -> list[MCPToolSchema]:
        """列出服务器提供的工具。

        Returns:
            工具 schema 列表（已填充 server_name）。

        Raises:
            MCPError: 未连接或列出失败时。
        """
        response = await self._send_request("tools/list", {})
        # 检查 JSON-RPC 错误
        self._raise_on_rpc_error(response, "tools/list")
        result = response.get("result", {})
        if not isinstance(result, dict):
            return []
        tools_data = result.get("tools", [])
        if not isinstance(tools_data, list):
            return []
        schemas: list[MCPToolSchema] = []
        for item in tools_data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", ""))
            if not name:
                continue
            input_schema = item.get("inputSchema", {})
            if not isinstance(input_schema, dict):
                input_schema = {}
            schemas.append(
                MCPToolSchema(
                    name=name,
                    description=str(item.get("description", "")),
                    input_schema=input_schema,
                    server_name=self.name,
                )
            )
        return schemas

    async def call_tool(
        self, tool_name: str, args: dict[str, Any]
    ) -> MCPToolResult:
        """调用工具。

        Args:
            tool_name: 工具名。
            args: 工具参数。

        Returns:
            工具调用结果。JSON-RPC 错误或超时转为失败结果。
        """
        try:
            response = await self._send_request(
                "tools/call",
                {"name": tool_name, "arguments": args},
            )
        except MCPError as error:
            return MCPToolResult.failure_result(
                error.message,
                error_code=error.code,
                server_name=self.name,
                tool_name=tool_name,
            )

        # 检查 JSON-RPC 错误
        if "error" in response:
            err = response["error"]
            if not isinstance(err, dict):
                err = {}
            return MCPToolResult.failure_result(
                str(err.get("message", "MCP 调用错误")),
                error_code=str(err.get("code", "rpc_error")),
                server_name=self.name,
                tool_name=tool_name,
            )

        result = response.get("result", {})
        if not isinstance(result, dict):
            result = {}
        is_error = bool(result.get("isError", False))
        content = result.get("content", [])
        if not isinstance(content, list):
            content = []
        # 把 content 数组拼接为文本
        text_parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    text_parts.append(str(item.get("text", "")))
                else:
                    text_parts.append(
                        json.dumps(item, ensure_ascii=False)
                    )
            else:
                text_parts.append(str(item))
        output = "\n".join(text_parts)
        if is_error:
            return MCPToolResult.failure_result(
                output or "MCP 工具返回错误",
                server_name=self.name,
                tool_name=tool_name,
            )
        return MCPToolResult.success_result(
            output,
            server_name=self.name,
            tool_name=tool_name,
        )

    # ------------------------------------------------------------
    # JSON-RPC 传输
    # ------------------------------------------------------------

    async def _send_request(
        self, method: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        """发送 JSON-RPC 请求并等待匹配 id 的响应。

        Args:
            method: JSON-RPC 方法名。
            params: 方法参数。

        Returns:
            完整的响应 dict（含 result 或 error）。

        Raises:
            MCPError: 未连接、超时、流关闭或解析失败时。
        """
        if self._process is None or self._process.returncode is not None:
            raise MCPError(
                "server_not_connected",
                f"MCP 服务器 '{self.name}' 未连接或已退出",
            )
        if self._process.stdin is None or self._process.stdout is None:
            raise MCPError(
                "server_not_connected",
                f"MCP 服务器 '{self.name}' stdio 不可用",
            )

        self._request_id += 1
        current_id = self._request_id
        request: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": current_id,
            "method": method,
            "params": params,
        }
        line = json.dumps(request, ensure_ascii=False) + "\n"
        try:
            self._process.stdin.write(line.encode("utf-8"))
            await self._process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as error:
            raise MCPError(
                "connection_closed",
                f"MCP 服务器 '{self.name}' 写入失败：{error}",
            ) from error

        # 读取响应（跳过通知），带超时
        try:
            response = await asyncio.wait_for(
                self._read_response(current_id),
                timeout=_REQUEST_TIMEOUT,
            )
        except asyncio.TimeoutError as error:
            raise MCPError(
                "request_timeout",
                f"MCP 服务器 '{self.name}' 请求 '{method}' 超时"
                f"（{_REQUEST_TIMEOUT:.0f}s）",
            ) from error
        return response

    async def _read_response(self, expected_id: int) -> dict[str, Any]:
        """读取 JSON-RPC 响应，跳过通知，匹配 id。

        Args:
            expected_id: 期望的响应 id。

        Returns:
            匹配 id 的响应 dict。

        Raises:
            MCPError: 流结束或 JSON 解析失败时。
        """
        if self._process is None or self._process.stdout is None:
            raise MCPError(
                "connection_closed",
                f"MCP 服务器 '{self.name}' stdout 不可用",
            )
        while True:
            raw = await self._process.stdout.readline()
            if not raw:
                raise MCPError(
                    "connection_closed",
                    f"MCP 服务器 '{self.name}' 关闭了输出流",
                )
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                # 跳过非 JSON 行（可能是服务器输出的日志）
                continue
            if not isinstance(msg, dict):
                continue
            # 跳过通知（无 id 字段）
            if "id" not in msg:
                continue
            if msg.get("id") == expected_id:
                return msg
            # 其他 id 的响应（不应出现），继续等待

    async def _send_notification(
        self, method: str, params: dict[str, Any]
    ) -> None:
        """发送 JSON-RPC 通知（无 id，不等待响应）。

        Args:
            method: 方法名。
            params: 参数。
        """
        if self._process is None or self._process.stdin is None:
            return
        notification: dict[str, Any] = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params,
        }
        line = json.dumps(notification, ensure_ascii=False) + "\n"
        try:
            self._process.stdin.write(line.encode("utf-8"))
            await self._process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            # 通知失败不阻断，后续请求会暴露真实错误
            pass

    @staticmethod
    def _raise_on_rpc_error(
        response: dict[str, Any], method: str
    ) -> None:
        """检查响应是否含 JSON-RPC error 字段，有则抛 MCPError。

        Args:
            response: JSON-RPC 响应。
            method: 触发请求的方法名（用于错误信息）。

        Raises:
            MCPError: 响应含 error 字段时。
        """
        if "error" in response:
            err = response["error"]
            if not isinstance(err, dict):
                err = {}
            raise MCPError(
                str(err.get("code", "rpc_error")),
                f"调用 '{method}' 失败：{err.get('message', '未知错误')}",
            )

    # ------------------------------------------------------------
    # stderr 排空与子进程清理
    # ------------------------------------------------------------

    def _start_stderr_drain(self) -> None:
        """启动后台任务排空 stderr，避免管道缓冲区写满阻塞子进程。"""
        if self._process is None or self._process.stderr is None:
            return
        if self._stderr_task is not None and not self._stderr_task.done():
            return
        self._stderr_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        """持续读取并丢弃 stderr 内容。

        避免子进程 stderr 缓冲区写满导致写入阻塞、进而引发死锁。
        读取到空行（EOF）时退出。
        """
        if self._process is None or self._process.stderr is None:
            return
        stderr = self._process.stderr
        while True:
            try:
                line = await stderr.readline()
            except Exception:  # noqa: BLE001
                # 读取异常（如流已关闭），退出排空循环
                break
            if not line:
                break  # EOF

    async def _kill_process(self) -> None:
        """终止子进程、取消 stderr 排空任务并关闭流。"""
        # 先取消 stderr 排空任务
        if self._stderr_task is not None and not self._stderr_task.done():
            self._stderr_task.cancel()
            try:
                await self._stderr_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._stderr_task = None

        process = self._process
        self._process = None
        if process is None:
            return
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            except Exception:  # noqa: BLE001
                pass
            try:
                await asyncio.wait_for(
                    process.wait(), timeout=_TERMINATE_TIMEOUT
                )
            except asyncio.TimeoutError:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                except Exception:  # noqa: BLE001
                    pass
        # 关闭流（stdin 是 StreamWriter 有 close，stdout/stderr 是 StreamReader
        # 没有 close 方法，用 getattr 安全调用）
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is None:
                continue
            close = getattr(stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass
