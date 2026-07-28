"""流式输出渲染器。

对应 spec SubTask 14.2：实现流式输出（实时展示推理与行动）。

设计依据：
- 流式输出基于事件流：StreamingRenderer 订阅 EventBus，把事件转为可读字符串
- 异步消费：通过 asyncio.Queue 与后台任务消费事件，避免阻塞主流程
- 格式可定制：EventFormatter 负责事件到字符串的转换，便于按需调整
- 终态感知：渲染到 RUN_COMPLETED/FAILED/CANCELLED 时停止
- 输出可注入：通过 output_callback 注入输出（默认 print），便于测试

使用示例：
    bus = EventBus()
    renderer = StreamingRenderer(bus)
    await renderer.start()  # 启动后台消费任务

    # 主流程发布事件
    bus.publish(ctx.make_event(EventType.RUN_STARTED, payload={"goal": "实现登录"}))

    await renderer.stop()  # 停止并等待后台任务结束
"""

from __future__ import annotations

import asyncio
from typing import Callable

from src.events.bus import EventBus
from src.events.consumers import QueueConsumer
from src.events.types import Event, EventType, TERMINAL_EVENT_TYPES


# 默认渲染的事件类型（按用户可读性筛选）
DEFAULT_RENDERED_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.RUN_STARTED,
        EventType.RUN_COMPLETED,
        EventType.RUN_FAILED,
        EventType.RUN_CANCELLED,
        EventType.AGENT_STATE_CHANGED,
        EventType.AGENT_DECISION,
        EventType.TOOL_CALLED,
        EventType.TOOL_RESULT,
        EventType.TASK_DECOMPOSED,
        EventType.SUBAGENT_DISPATCHED,
        EventType.SUBAGENT_COMPLETED,
        EventType.PROGRESS_UPDATED,
        EventType.ERROR,
    }
)


class EventFormatter:
    """事件格式化器：把 Event 转为可读字符串。

    每种事件类型对应一个格式化方法，方法返回单行字符串。
    未识别的事件类型返回通用格式。
    """

    def format(self, event: Event) -> str:
        """格式化事件为可读字符串。"""
        handler = self._handlers.get(event.event_type)
        if handler is not None:
            return handler(self, event)
        return self._format_default(event)

    # ------------------------------------------------------------
    # 各事件类型的格式化方法
    # ------------------------------------------------------------

    def _format_run_started(self, event: Event) -> str:
        goal = event.payload.get("goal", "")
        intent = event.payload.get("intent", "")
        target = goal or intent
        if target:
            return f"[RUN START] 开始执行任务：{target}"
        return "[RUN START] 任务开始"

    def _format_run_completed(self, event: Event) -> str:
        steps = event.payload.get("steps", "")
        time_used = event.payload.get("time_used", "")
        parts: list[str] = []
        if steps != "":
            parts.append(f"steps={steps}")
        if time_used != "":
            parts.append(f"time={time_used}s")
        suffix = f"（{', '.join(parts)}）" if parts else ""
        return f"[RUN DONE] 任务完成{suffix}"

    def _format_run_failed(self, event: Event) -> str:
        reason = event.payload.get("reason", "未知原因")
        return f"[RUN FAIL] 任务失败：{reason}"

    def _format_run_cancelled(self, event: Event) -> str:
        reason = event.payload.get("reason", "未知原因")
        return f"[RUN CANCEL] 任务已取消：{reason}"

    def _format_agent_state_changed(self, event: Event) -> str:
        old = event.payload.get("from", "")
        new = event.payload.get("to", "")
        return f"[STATE] {old} -> {new}"

    def _format_agent_decision(self, event: Event) -> str:
        kind = event.payload.get("action_kind", "")
        tool = event.payload.get("tool_name", "")
        reason = event.payload.get("reason", "")
        if kind == "tool_call" and tool:
            detail = f"调用工具 {tool}"
        elif kind == "stop":
            detail = "声明完成"
        elif kind == "fail":
            detail = "声明无法完成"
        else:
            detail = kind
        suffix = f"：{reason}" if reason else ""
        return f"[DECIDE] {detail}{suffix}"

    def _format_tool_called(self, event: Event) -> str:
        tool = event.payload.get("tool_name", "?")
        args = event.payload.get("args", {})
        args_str = ", ".join(f"{k}={v!r}" for k, v in args.items())
        if args_str:
            return f"[TOOL CALL] {tool}({args_str})"
        return f"[TOOL CALL] {tool}()"

    def _format_tool_result(self, event: Event) -> str:
        tool = event.payload.get("tool_name", "?")
        success = event.payload.get("success", True)
        output = event.payload.get("output", "")
        # 截断过长输出
        if len(output) > 120:
            output = output[:120] + "..."
        status = "OK" if success else "FAIL"
        if output:
            return f"[TOOL {status}] {tool}: {output}"
        return f"[TOOL {status}] {tool}"

    def _format_task_decomposed(self, event: Event) -> str:
        goal = event.payload.get("goal", "")
        count = event.payload.get("feature_count", 0)
        return f"[DECOMPOSE] 目标「{goal}」分解为 {count} 个功能项"

    def _format_subagent_dispatched(self, event: Event) -> str:
        feature = event.payload.get("feature_id", "?")
        desc = event.payload.get("description", "")
        return f"[DISPATCH] 子任务 {feature}: {desc}"

    def _format_subagent_completed(self, event: Event) -> str:
        feature = event.payload.get("feature_id", "?")
        status = event.payload.get("status", "?")
        complete = event.payload.get("is_complete", False)
        mark = "[OK]" if complete else "[FAIL]"
        return f"[SUBAGENT {mark}] {feature} 状态={status}"

    def _format_progress_updated(self, event: Event) -> str:
        ratio = event.payload.get("completion_ratio", "")
        done = event.payload.get("done", "")
        total = event.payload.get("total", "")
        if ratio != "":
            return f"[PROGRESS] 完成 {done}/{total}（{ratio:.0%}）"
        return f"[PROGRESS] 完成 {done}/{total}"

    def _format_log(self, event: Event) -> str:
        msg = event.payload.get("message", "")
        return f"[LOG] {msg}" if msg else "[LOG]"

    def _format_error(self, event: Event) -> str:
        msg = event.payload.get("message", "")
        return f"[ERROR] {msg}" if msg else "[ERROR]"

    def _format_default(self, event: Event) -> str:
        return f"[{event.event_type.value}] seq={event.sequence}"

    # 处理器表（在类构造后绑定）
    _handlers: dict[EventType, Callable[["EventFormatter", Event], str]] = {}


# 初始化处理器表（类定义后填充）
EventFormatter._handlers = {
    EventType.RUN_STARTED: EventFormatter._format_run_started,
    EventType.RUN_COMPLETED: EventFormatter._format_run_completed,
    EventType.RUN_FAILED: EventFormatter._format_run_failed,
    EventType.RUN_CANCELLED: EventFormatter._format_run_cancelled,
    EventType.AGENT_STATE_CHANGED: EventFormatter._format_agent_state_changed,
    EventType.AGENT_DECISION: EventFormatter._format_agent_decision,
    EventType.TOOL_CALLED: EventFormatter._format_tool_called,
    EventType.TOOL_RESULT: EventFormatter._format_tool_result,
    EventType.TASK_DECOMPOSED: EventFormatter._format_task_decomposed,
    EventType.SUBAGENT_DISPATCHED: EventFormatter._format_subagent_dispatched,
    EventType.SUBAGENT_COMPLETED: EventFormatter._format_subagent_completed,
    EventType.PROGRESS_UPDATED: EventFormatter._format_progress_updated,
    EventType.LOG: EventFormatter._format_log,
    EventType.ERROR: EventFormatter._format_error,
}


class StreamingRenderer:
    """流式渲染器：订阅事件流，实时输出可读字符串。

    工作流程：
    1. 创建时绑定 EventBus，注入 QueueConsumer
    2. start() 启动后台消费任务，从队列读取事件并格式化输出
    3. 主流程发布事件，渲染器实时输出
    4. 收到终态事件或调用 stop() 时停止后台任务

    属性说明：
    - bus: 关联的事件总线
    - formatter: 事件格式化器
    - output_callback: 输出回调（默认 print）
    - rendered_count: 已渲染的事件数
    """

    def __init__(
        self,
        bus: EventBus,
        *,
        formatter: EventFormatter | None = None,
        output_callback: Callable[[str], None] | None = None,
        rendered_types: frozenset[EventType] | None = None,
        queue_maxsize: int = 256,
    ) -> None:
        """初始化流式渲染器。

        Args:
            bus: 事件总线。
            formatter: 事件格式化器，None 时使用默认 EventFormatter。
            output_callback: 输出回调，None 时使用 print。
            rendered_types: 渲染的事件类型集合，None 时使用默认集合。
            queue_maxsize: 内部队列最大容量。
        """
        self._bus = bus
        self._formatter = formatter or EventFormatter()
        self._output_callback = output_callback or print
        self._rendered_types = rendered_types or DEFAULT_RENDERED_TYPES
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=queue_maxsize)
        self._consumer = QueueConsumer(self._queue)
        self._unsubscribe: Callable[[], None] | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopped = asyncio.Event()
        self._rendered_count = 0

    # ------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------

    @property
    def bus(self) -> EventBus:
        """返回关联的事件总线。"""
        return self._bus

    @property
    def formatter(self) -> EventFormatter:
        """返回事件格式化器。"""
        return self._formatter

    @property
    def rendered_count(self) -> int:
        """返回已渲染的事件数。"""
        return self._rendered_count

    def is_running(self) -> bool:
        """是否正在运行（后台任务未结束）。"""
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        """启动后台渲染任务。

        幂等：重复调用安全，不会创建多个后台任务。
        """
        if self._task is not None:
            return
        if self._unsubscribe is None:
            self._unsubscribe = self._bus.subscribe(self._consumer.consume)
        self._stopped.clear()
        self._task = asyncio.create_task(self._render_loop())

    async def stop(self) -> None:
        """停止后台渲染任务并等待结束。

        幂等：重复调用安全。
        """
        if self._task is None:
            return
        self._stopped.set()
        # 等待后台任务退出（_render_loop 用 0.1s 超时轮询 _stopped）
        try:
            await asyncio.wait_for(self._task, timeout=2.0)
        except asyncio.TimeoutError:
            # 超时强制取消
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        except asyncio.CancelledError:
            pass
        finally:
            self._task = None

    def close(self) -> None:
        """关闭渲染器：注销订阅。

        与 stop 的区别：stop 等待后台任务结束，close 仅注销订阅。
        通常先 stop 再 close。
        """
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    # ------------------------------------------------------------
    # 后台渲染循环
    # ------------------------------------------------------------

    async def _render_loop(self) -> None:
        """后台渲染循环：从队列读取事件并输出。"""
        while True:
            # 停止信号收到后，仍需排空队列中剩余事件
            if self._stopped.is_set() and self._queue.empty():
                break
            try:
                event = await asyncio.wait_for(self._queue.get(), timeout=0.1)
            except asyncio.TimeoutError:
                if self._stopped.is_set():
                    break
                continue
            except asyncio.CancelledError:
                break

            self._render_event(event)

            if event.event_type in TERMINAL_EVENT_TYPES:
                break

    def _render_event(self, event: Event) -> None:
        """渲染单个事件。

        不在渲染集合中的事件跳过。
        渲染异常被捕获，避免影响主流程。
        """
        if event.event_type not in self._rendered_types:
            return
        try:
            line = self._formatter.format(event)
            self._output_callback(line)
            self._rendered_count += 1
        except Exception:
            # 渲染异常不影响主流程
            pass

    # ------------------------------------------------------------
    # 同步渲染（用于测试与离线回放）
    # ------------------------------------------------------------

    def render_now(self, event: Event) -> None:
        """同步渲染单个事件（不经队列）。

        用于测试与离线回放，不依赖后台任务。

        Args:
            event: 待渲染的事件。
        """
        self._render_event(event)

    def render_history(self, run_id: str | None = None) -> None:
        """同步渲染历史事件。

        Args:
            run_id: 指定 run_id 时只渲染该 run 的事件，None 时渲染全部。
        """
        events = (
            self._bus.get_events_by_run(run_id) if run_id else self._bus.history
        )
        for event in events:
            self._render_event(event)
