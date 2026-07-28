"""Agent Loom 后端服务 FastAPI 应用。

复用现有 Agent 核心（DefaultTaskRunner + CLIApp 的事件流机制），
通过 WebSocket 把事件推送到 IDE 客户端。

设计：
- REST 端点：健康检查、会话管理、模型管理
- WebSocket 端点：双向通信，JSON-RPC 2.0 协议
- 每个 WebSocket 连接独立维护一个 EventBus 与 CancelController
- 任务在后台 asyncio.Task 中执行，不阻塞 WebSocket 消息循环
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any

from src.agent.decider import ModelDecider
from src.cli.cancel import CancelController
from src.cli.runner import DefaultTaskRunner
from src.config.settings import AppConfig, load_config, load_env
from src.contract.builder import ContractBuilder
from src.events.bus import EventBus
from src.events.types import Event, EventType
from src.model.client import ModelClient
from src.server.protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    TASK_NOT_FOUND,
    JSONRPCError,
    make_error_response,
    make_notification,
    make_response,
    parse_message,
)
from src.session.checkpoint import CheckpointManager
from src.skills.loader import SkillsLoader
from src.tools.ask_user_tool import AskUserTool
from src.tools.edit import FileEditTool, FileMultiEditTool
from src.tools.file import FileReadTool, FileWriteTool
from src.tools.finish_task import FinishTaskTool, GiveUpTool
from src.tools.registry import ToolRegistry
from src.tools.search import GlobTool, GrepTool
from src.tools.shell import ShellTool
from src.tools.skill_list_tool import SkillListTool
from src.tools.skill_tool import SkillTool
from src.tools.task_tool import TaskTool
from src.tools.todo_list import TodoListTool
from src.tools.todo_write import TodoWriteTool
from src.tools.web_fetch import WebFetchTool
from src.tools.web_search import WebSearchTool


# 默认配置
DEFAULT_HOST = "localhost"
DEFAULT_PORT = 8765
DEFAULT_CHECKPOINT_DIR = ".checkpoints"
# 默认 Skills 加载目录
DEFAULT_SKILLS_DIR = os.path.join(".loom", "skills")


# ============================================================
# 组件构造（复用 CLI 入口的逻辑）
# ============================================================


def build_tool_registry(
    skills_loader: SkillsLoader | None = None,
    *,
    model_client: ModelClient | None = None,
) -> ToolRegistry:
    """构造默认的工具注册表。

    Args:
        skills_loader: 已加载好 Skills 的 SkillsLoader 实例。None 时创建
            空 loader，此时 skill / skill_list 工具仍可调用但无 skill 可用。
        model_client: 模型调用客户端，注入到 TaskTool 供子代理使用。
            None 时 TaskTool 调用会返回失败结果。
            注意：服务器模式不注入 input_callback，AskUserTool 在非交互
            模式下会返回失败结果。
    """
    if skills_loader is None:
        skills_loader = _build_default_skills_loader()

    registry = ToolRegistry()
    registry.register(FileReadTool())
    registry.register(FileWriteTool())
    registry.register(FileEditTool())
    registry.register(FileMultiEditTool())
    registry.register(GrepTool())
    registry.register(GlobTool())
    registry.register(ShellTool())
    registry.register(TodoWriteTool())
    registry.register(TodoListTool())
    registry.register(SkillTool(loader=skills_loader))
    registry.register(SkillListTool(loader=skills_loader))
    registry.register(WebSearchTool())
    registry.register(WebFetchTool())
    # Task 工具：让模型能委派子任务给独立子代理（需注入 ModelClient）
    registry.register(TaskTool(model_client=model_client))
    # AskUser 工具：服务器模式非交互，不注入 input_callback，
    # 模型调用时会得到"非交互模式"失败提示
    registry.register(AskUserTool(input_callback=None))
    # finish_task / give_up：让模型通过 native function calling 声明完成/放弃
    registry.register(FinishTaskTool())
    registry.register(GiveUpTool())
    return registry


def _build_default_skills_loader() -> SkillsLoader:
    """构造默认的 SkillsLoader，从 .loom/skills 目录加载 skills。

    目录不存在或加载失败时返回空 loader，不抛异常。

    Returns:
        已加载默认目录 skills 的 SkillsLoader。
    """
    loader = SkillsLoader()
    if os.path.isdir(DEFAULT_SKILLS_DIR):
        try:
            loader.load_from_dir(DEFAULT_SKILLS_DIR)
        except FileNotFoundError:
            pass
    return loader


def build_runner(
    config: AppConfig | None = None,
) -> tuple[DefaultTaskRunner, ModelClient]:
    """构造 DefaultTaskRunner 与 ModelClient。

    Args:
        config: 应用配置。None 时从环境变量加载。

    Returns:
        (runner, model_client) 元组。
    """
    if config is None:
        load_env()
        config = load_config()

    model_client = ModelClient(config)
    tool_registry = build_tool_registry(model_client=model_client)
    decider = ModelDecider(
        model_client=model_client,
        tool_schemas=tool_registry.get_schemas(),
    )
    contract_builder = ContractBuilder(model_client=model_client)
    checkpoint_manager = CheckpointManager(base_dir=Path(DEFAULT_CHECKPOINT_DIR))

    runner = DefaultTaskRunner(
        decider=decider,
        tool_registry=tool_registry,
        contract_builder=contract_builder,
        project_id="loom-server",
        model_client=model_client,
        checkpoint_manager=checkpoint_manager,
    )

    return runner, model_client


# ============================================================
# 事件桥接：EventBus -> WebSocket
# ============================================================


def event_to_notification(event: Event) -> str | None:
    """把 EventBus 中的 Event 转为 JSON-RPC 通知字符串。

    Args:
        event: EventBus 中的事件。

    Returns:
        JSON-RPC 通知字符串，无法识别的事件类型返回 None。
    """
    et = event.event_type
    payload = event.payload or {}

    if et == EventType.RUN_STARTED:
        return make_notification(
            "task.started",
            {
                "run_id": event.run_id,
                "session_id": event.session_id,
                "intent": payload.get("intent", ""),
            },
        )
    if et == EventType.RUN_COMPLETED:
        return make_notification(
            "task.completed",
            {
                "run_id": event.run_id,
                "is_complete": True,
                "summary": payload.get("summary", {}),
            },
        )
    if et == EventType.RUN_FAILED:
        return make_notification(
            "task.failed",
            {
                "run_id": event.run_id,
                "reason": payload.get("reason", ""),
            },
        )
    if et == EventType.RUN_CANCELLED:
        return make_notification(
            "task.cancelled",
            {"run_id": event.run_id},
        )
    if et == EventType.TOOL_CALLED:
        return make_notification(
            "task.progress",
            {
                "run_id": event.run_id,
                "step": payload.get("step", 0),
                "action": "tool_call",
                "tool": payload.get("tool_name", ""),
            },
        )
    if et == EventType.TOOL_RESULT:
        return make_notification(
            "task.observation",
            {
                "run_id": event.run_id,
                "tool": payload.get("tool_name", ""),
                "success": payload.get("success", False),
                "output": str(payload.get("output", ""))[:2000],  # 截断长输出
            },
        )
    if et == EventType.AGENT_DECISION:
        return make_notification(
            "task.progress",
            {
                "run_id": event.run_id,
                "step": payload.get("step", 0),
                "action": payload.get("action", ""),
            },
        )

    return None


# ============================================================
# WebSocket 消息处理
# ============================================================


class ConnectionManager:
    """WebSocket 连接管理器。

    管理所有活跃的 WebSocket 连接，支持广播。
    每个连接维护独立的 EventBus 与 CancelController。
    """

    def __init__(self) -> None:
        self._connections: dict[Any, dict[str, Any]] = {}

    async def connect(self, websocket: Any) -> dict[str, Any]:
        """接受新连接并初始化上下文。

        Returns:
            连接上下文 dict，含 runner/bus/cancel/current_run_id。
        """
        await websocket.accept()
        runner, model_client = build_runner()
        ctx: dict[str, Any] = {
            "runner": runner,
            "model_client": model_client,
            "bus": EventBus(),
            "cancel": CancelController(),
            "current_run_id": None,
            "current_task": None,
        }
        self._connections[websocket] = ctx
        return ctx

    def disconnect(self, websocket: Any) -> dict[str, Any] | None:
        """断开连接并返回上下文。"""
        return self._connections.pop(websocket, None)

    def get_context(self, websocket: Any) -> dict[str, Any] | None:
        """获取连接上下文。"""
        return self._connections.get(websocket)


# 全局连接管理器
manager = ConnectionManager()


async def handle_websocket_message(
    websocket: Any,
    raw: str,
    ctx: dict[str, Any],
) -> str | None:
    """处理 WebSocket 收到的消息。

    Args:
        websocket: WebSocket 连接对象。
        raw: 原始消息字符串。
        ctx: 连接上下文。

    Returns:
        需要发送回客户端的响应字符串，None 表示无需响应。
    """
    try:
        msg = parse_message(raw)
    except ValueError as e:
        return make_error_response(None, INVALID_REQUEST, str(e))

    # 只处理请求，不处理响应
    from src.server.protocol import JSONRPCRequest

    if not isinstance(msg, JSONRPCRequest):
        return None

    req_id = msg.id
    method = msg.method
    params = msg.params or {}

    try:
        if method == "task.run":
            return await _handle_task_run(websocket, ctx, req_id, params)
        if method == "task.cancel":
            return await _handle_task_cancel(ctx, req_id, params)
        if method == "session.list":
            return _handle_session_list(ctx, req_id)
        if method == "session.resume":
            return _handle_session_resume(ctx, req_id, params)
        if method == "model.switch":
            return _handle_model_switch(ctx, req_id, params)
        if method == "model.info":
            return _handle_model_info(ctx, req_id)
        if method == "context.compact":
            return _handle_context_compact(ctx, req_id, params)
        return make_error_response(
            req_id,
            METHOD_NOT_FOUND,
            f"未知方法：{method}",
        )
    except Exception as e:  # noqa: BLE001
        return make_error_response(
            req_id,
            INTERNAL_ERROR,
            f"内部错误：{e}",
        )


async def _handle_task_run(
    websocket: Any,
    ctx: dict[str, Any],
    req_id: str | int | None,
    params: Any,
) -> str:
    """处理 task.run 请求。

    在后台启动任务，立即返回 run_id。
    后续事件通过 task.started/task.progress/task.completed 推送。
    """
    if not isinstance(params, dict) or "user_input" not in params:
        return make_error_response(
            req_id,
            INVALID_PARAMS,
            "缺少参数：user_input",
        )

    user_input = str(params["user_input"])
    session_id = params.get("session_id")

    if ctx["current_task"] is not None and not ctx["current_task"].done():
        return make_error_response(
            req_id,
            INVALID_REQUEST,
            "已有任务在运行中，请先取消或等待完成",
        )

    runner: DefaultTaskRunner = ctx["runner"]
    bus: EventBus = ctx["bus"]
    cancel: CancelController = ctx["cancel"]

    # 恢复会话
    if session_id:
        runner.set_resume_session(session_id)

    # 生成 run_id
    run_id = uuid.uuid4().hex[:12]
    ctx["current_run_id"] = run_id

    # 在后台启动任务
    async def _run_task() -> None:
        """后台任务：执行并推送事件。"""
        try:
            # 启动事件转发协程
            forward_task = asyncio.create_task(
                _forward_events(websocket, bus, ctx)
            )
            result = await runner.run(user_input, bus, cancel)
            ctx["last_result"] = {
                "run_id": result.run_id,
                "session_id": result.session_id,
                "is_complete": result.is_complete,
                "is_cancelled": result.is_cancelled,
                "failure_reason": result.failure_reason,
                "summary": result.summary,
            }
            # 等待事件转发完成
            await asyncio.sleep(0.1)
            forward_task.cancel()
            try:
                await forward_task
            except asyncio.CancelledError:
                pass
        except Exception as e:  # noqa: BLE001
            await _safe_send(
                websocket,
                make_notification(
                    "task.failed",
                    {"run_id": run_id, "reason": str(e)},
                ),
            )
        finally:
            ctx["current_run_id"] = None
            ctx["current_task"] = None

    ctx["current_task"] = asyncio.create_task(_run_task())

    return make_response(
        req_id,
        {
            "run_id": run_id,
            "session_id": session_id or "auto",
            "status": "started",
        },
    )


async def _handle_task_cancel(
    ctx: dict[str, Any],
    req_id: str | int | None,
    params: Any,
) -> str:
    """处理 task.cancel 请求。"""
    cancel: CancelController = ctx["cancel"]
    cancel.request_cancel(reason="客户端请求取消")
    return make_response(req_id, {"status": "cancel_requested"})


def _handle_session_list(
    ctx: dict[str, Any],
    req_id: str | int | None,
) -> str:
    """处理 session.list 请求。"""
    runner: DefaultTaskRunner = ctx["runner"]
    cp_manager = runner.checkpoint_manager
    if cp_manager is None:
        return make_response(req_id, {"sessions": []})

    checkpoints = cp_manager.list_checkpoints()
    sessions = []
    seen = set()
    for cp in checkpoints:
        if cp.session_id not in seen:
            seen.add(cp.session_id)
            sessions.append(
                {
                    "session_id": cp.session_id,
                    "checkpoint_id": cp.checkpoint_id,
                    "timestamp": cp.timestamp,
                    "label": cp.label or "",
                }
            )
    return make_response(req_id, {"sessions": sessions})


def _handle_session_resume(
    ctx: dict[str, Any],
    req_id: str | int | None,
    params: Any,
) -> str:
    """处理 session.resume 请求。"""
    if not isinstance(params, dict) or "session_id" not in params:
        return make_error_response(
            req_id,
            INVALID_PARAMS,
            "缺少参数：session_id",
        )

    session_id = str(params["session_id"])
    runner: DefaultTaskRunner = ctx["runner"]
    runner.set_resume_session(session_id)
    return make_response(req_id, {"status": "resumed", "session_id": session_id})


def _handle_model_switch(
    ctx: dict[str, Any],
    req_id: str | int | None,
    params: Any,
) -> str:
    """处理 model.switch 请求。"""
    if not isinstance(params, dict) or "provider" not in params:
        return make_error_response(
            req_id,
            INVALID_PARAMS,
            "缺少参数：provider",
        )

    provider = str(params["provider"])
    model_client: ModelClient = ctx["model_client"]
    registry = model_client.registry
    if not registry.has(provider):
        return make_error_response(
            req_id,
            INVALID_PARAMS,
            f"未注册的 Provider：{provider}（已注册：{', '.join(registry.registered())}）",
        )

    config = model_client.config
    old = config.primary_model.provider
    config.primary_model.provider = provider
    return make_response(
        req_id,
        {"status": "switched", "old": old, "new": provider},
    )


def _handle_model_info(
    ctx: dict[str, Any],
    req_id: str | int | None,
) -> str:
    """处理 model.info 请求。"""
    model_client: ModelClient = ctx["model_client"]
    config = model_client.config
    primary = config.primary_model
    secondary = config.secondary_model
    info = {
        "primary": {
            "provider": primary.provider,
            "name": primary.name,
            "model": primary.model,
            "base_url": primary.base_url,
            "api_key": primary.api_key[:8] + "..." if primary.api_key else "",
        },
        "secondary": None,
        "providers": list(model_client.registry.registered()),
    }
    if secondary is not None:
        info["secondary"] = {
            "provider": secondary.provider,
            "name": secondary.name,
            "model": secondary.model,
            "base_url": secondary.base_url,
        }
    return make_response(req_id, info)


def _handle_context_compact(
    ctx: dict[str, Any],
    req_id: str | int | None,
    params: Any,
) -> str:
    """处理 context.compact 请求。"""
    keep = 10
    if isinstance(params, dict) and "keep" in params:
        try:
            keep = int(params["keep"])
        except (ValueError, TypeError):
            return make_error_response(
                req_id,
                INVALID_PARAMS,
                "参数 keep 必须是整数",
            )

    bus: EventBus = ctx["bus"]
    history = bus.history
    total = len(history)
    if total <= keep:
        return make_response(
            req_id,
            {"status": "no_action", "total": total, "keep": keep},
        )

    removed = total - keep
    kept_events = history[keep:]
    bus.clear_history()
    for event in kept_events:
        bus._history.append(event)  # noqa: SLF001
    return make_response(
        req_id,
        {"status": "compacted", "removed": removed, "kept": keep},
    )


# ============================================================
# 事件转发
# ============================================================


async def _forward_events(
    websocket: Any,
    bus: EventBus,
    ctx: dict[str, Any],
) -> None:
    """持续把 EventBus 中的新事件转发到 WebSocket。

    通过轮询 history 的长度变化检测新事件。
    """
    last_index = 0
    while True:
        history = bus.history
        current_len = len(history)
        if current_len > last_index:
            for event in history[last_index:]:
                notif = event_to_notification(event)
                if notif is not None:
                    await _safe_send(websocket, notif)
            last_index = current_len
        await asyncio.sleep(0.05)  # 50ms 轮询间隔


async def _safe_send(websocket: Any, message: str) -> None:
    """安全发送 WebSocket 消息，连接断开时不抛异常。"""
    try:
        await websocket.send_text(message)
    except Exception:  # noqa: BLE001
        pass


# ============================================================
# FastAPI 应用
# ============================================================


def create_app() -> Any:
    """创建 FastAPI 应用。

    Returns:
        FastAPI 应用实例。
    """
    from fastapi import FastAPI, WebSocket, WebSocketDisconnect
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    app = FastAPI(
        title="Agent Loom Server",
        description="Agent Loom 后端服务，供 IDE 插件接入",
        version="0.1.0",
    )

    # CORS：允许 IDE 插件跨域访问
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ------------------------------------------------------------
    # REST 端点
    # ------------------------------------------------------------

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        """健康检查。"""
        return {"status": "ok", "service": "agent-loom", "version": "0.1.0"}

    @app.get("/api/models")
    async def get_models() -> dict[str, Any]:
        """查看当前模型配置。"""
        load_env()
        config = load_config()
        primary = config.primary_model
        return {
            "primary": {
                "provider": primary.provider,
                "name": primary.name,
                "model": primary.model,
                "base_url": primary.base_url,
                "api_key": primary.api_key[:8] + "..." if primary.api_key else "",
            },
            "secondary": (
                {
                    "provider": config.secondary_model.provider,
                    "name": config.secondary_model.name,
                    "model": config.secondary_model.model,
                    "base_url": config.secondary_model.base_url,
                }
                if config.secondary_model
                else None
            ),
        }

    @app.get("/api/models/providers")
    async def get_providers() -> dict[str, Any]:
        """列出已注册的 Provider。"""
        runner, _ = build_runner()
        # build_runner 内部创建了 model_client，用其 registry
        # 但这里只是查询，简化处理：直接列默认 Provider
        from src.model.providers import default_registry

        registry = default_registry()
        return {"providers": list(registry.registered())}

    @app.get("/api/sessions")
    async def list_sessions() -> dict[str, Any]:
        """列出所有历史会话（REST 端点，供前端初始化加载）。

        从默认 checkpoint 目录读取，按时间倒序返回，去重同 session_id。
        """
        cp_manager = CheckpointManager(base_dir=Path(DEFAULT_CHECKPOINT_DIR))
        checkpoints = cp_manager.list_checkpoints()
        sessions: list[dict[str, Any]] = []
        seen: set[str] = set()
        for cp in checkpoints:
            if cp.session_id in seen:
                continue
            seen.add(cp.session_id)
            sessions.append(
                {
                    "session_id": cp.session_id,
                    "checkpoint_id": cp.checkpoint_id,
                    "timestamp": cp.timestamp,
                    "label": cp.label or "",
                }
            )
        return {"sessions": sessions}

    # ------------------------------------------------------------
    # WebSocket 端点
    # ------------------------------------------------------------

    @app.websocket("/ws/chat")
    async def websocket_chat(websocket: WebSocket) -> None:
        """WebSocket 双向通信端点。

        协议：JSON-RPC 2.0
        客户端发送请求，服务端返回响应或推送事件通知。
        """
        ctx = await manager.connect(websocket)
        try:
            while True:
                raw = await websocket.receive_text()
                response = await handle_websocket_message(websocket, raw, ctx)
                if response is not None:
                    await _safe_send(websocket, response)
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            # 取消正在运行的任务
            task = ctx.get("current_task")
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            manager.disconnect(websocket)

    # ------------------------------------------------------------
    # 静态前端页面（Web UI）
    # ------------------------------------------------------------

    # 静态资源目录：src/server/static/
    static_dir = Path(__file__).parent / "static"

    @app.get("/")
    async def index() -> Any:
        """返回前端聊天页面。"""
        return FileResponse(static_dir / "index.html")

    # 挂载静态文件目录（如需额外资源文件，目前前端单页已内嵌 CSS/JS）
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    return app


def run_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> None:
    """启动后端服务。

    Args:
        host: 监听地址。
        port: 监听端口。
    """
    import uvicorn

    app = create_app()
    print(f"[Agent Loom Server] 启动中... http://{host}:{port}")
    print(f"[Agent Loom Server] Web UI: http://{host}:{port}/")
    print(f"[Agent Loom Server] WebSocket: ws://{host}:{port}/ws/chat")
    print(f"[Agent Loom Server] 健康检查: http://{host}:{port}/api/health")
    uvicorn.run(app, host=host, port=port, log_level="info")
