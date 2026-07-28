"""JSON-RPC 2.0 协议实现。

定义请求、响应、错误、事件推送的消息格式。
所有 WebSocket 通信都基于此协议。

消息类型：
1. 请求（有 id）：客户端 -> 服务端，期望得到响应
2. 响应（有 id，有 result 或 error）：服务端 -> 客户端
3. 通知（无 id）：服务端 -> 客户端，单向事件推送

示例：
    请求： {"jsonrpc":"2.0","id":"1","method":"task.run","params":{...}}
    响应： {"jsonrpc":"2.0","id":"1","result":{...}}
    通知： {"jsonrpc":"2.0","method":"task.progress","params":{...}}
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


# JSON-RPC 标准错误码
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

# 自定义错误码（-32000 ~ -32099 保留给应用）
TASK_NOT_FOUND = -32000
TASK_ALREADY_RUNNING = -32001
SESSION_NOT_FOUND = -32002
MODEL_SWITCH_FAILED = -32003


@dataclass
class JSONRPCRequest:
    """JSON-RPC 2.0 请求。

    属性：
    - id: 请求 ID（字符串或数字），None 时为通知
    - method: 方法名
    - params: 参数（dict 或 list）
    """

    id: str | int | None
    method: str
    params: Any = None

    @property
    def is_notification(self) -> bool:
        """是否为通知（无 id，不需要响应）。"""
        return self.id is None


@dataclass
class JSONRPCResponse:
    """JSON-RPC 2.0 响应。

    属性：
    - id: 对应请求的 ID
    - result: 成功结果（与 error 互斥）
    - error: 错误信息（与 result 互斥）
    """

    id: str | int | None
    result: Any = None
    error: "JSONRPCError | None" = None

    def to_dict(self) -> dict[str, Any]:
        """转为 dict 用于 JSON 序列化。"""
        d: dict[str, Any] = {"jsonrpc": "2.0", "id": self.id}
        if self.error is not None:
            d["error"] = self.error.to_dict()
        else:
            d["result"] = self.result
        return d


@dataclass
class JSONRPCError:
    """JSON-RPC 2.0 错误。

    属性：
    - code: 错误码
    - message: 错误消息
    - data: 附加数据（可选）
    """

    code: int
    message: str
    data: Any = None

    def to_dict(self) -> dict[str, Any]:
        """转为 dict。"""
        d: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.data is not None:
            d["data"] = self.data
        return d


@dataclass
class JSONRPCNotification:
    """JSON-RPC 2.0 通知（事件推送）。

    属性：
    - method: 事件名（如 task.progress）
    - params: 事件参数
    """

    method: str
    params: Any = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """转为 dict。"""
        return {
            "jsonrpc": "2.0",
            "method": self.method,
            "params": self.params,
        }


def parse_message(raw: str) -> JSONRPCRequest | JSONRPCResponse | JSONRPCNotification:
    """解析原始 JSON 字符串为 JSON-RPC 消息。

    Args:
        raw: 原始 JSON 字符串。

    Returns:
        JSONRPCRequest / JSONRPCResponse / JSONRPCNotification 之一。

    Raises:
        ValueError: 当 JSON 解析失败或消息格式不符合 JSON-RPC 2.0 时。
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON 解析失败：{e}") from e

    if not isinstance(data, dict):
        raise ValueError("消息必须是 JSON 对象")

    if data.get("jsonrpc") != "2.0":
        raise ValueError("不支持的 JSON-RPC 版本（要求 2.0）")

    # 请求：有 method
    if "method" in data:
        return JSONRPCRequest(
            id=data.get("id"),
            method=data["method"],
            params=data.get("params"),
        )

    # 响应：有 id 且有 result 或 error
    if "id" in data and ("result" in data or "error" in data):
        error = None
        if "error" in data and isinstance(data["error"], dict):
            err = data["error"]
            error = JSONRPCError(
                code=err.get("code", INTERNAL_ERROR),
                message=err.get("message", ""),
                data=err.get("data"),
            )
        return JSONRPCResponse(
            id=data["id"],
            result=data.get("result"),
            error=error,
        )

    raise ValueError("无法识别的 JSON-RPC 消息格式")


def make_response(
    req_id: str | int | None,
    result: Any = None,
    error: JSONRPCError | None = None,
) -> str:
    """构造 JSON-RPC 响应字符串。

    Args:
        req_id: 请求 ID。
        result: 成功结果。
        error: 错误信息。

    Returns:
        JSON 字符串。
    """
    resp = JSONRPCResponse(id=req_id, result=result, error=error)
    return json.dumps(resp.to_dict(), ensure_ascii=False)


def make_notification(method: str, params: Any = None) -> str:
    """构造 JSON-RPC 通知字符串。

    Args:
        method: 事件名。
        params: 事件参数。

    Returns:
        JSON 字符串。
    """
    notif = JSONRPCNotification(method=method, params=params or {})
    return json.dumps(notif.to_dict(), ensure_ascii=False)


def make_error_response(
    req_id: str | int | None,
    code: int,
    message: str,
    data: Any = None,
) -> str:
    """构造错误响应字符串。

    Args:
        req_id: 请求 ID。
        code: 错误码。
        message: 错误消息。
        data: 附加数据。

    Returns:
        JSON 字符串。
    """
    return make_response(req_id, error=JSONRPCError(code, message, data))
