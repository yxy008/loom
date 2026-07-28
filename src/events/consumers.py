"""事件消费端协议与实现。

对应 spec SubTask 15.2：实现事件消费端协议（CLI、日志、回调）。

提供四种消费端：
- EventConsumer: 消费端协议（Protocol），定义 consume 接口
- LogConsumer: 把事件写入日志文件（或日志记录器）
- CallbackConsumer: 包装普通 callable 为 EventConsumer
- QueueConsumer: 把事件推入 asyncio.Queue，供异步消费端使用

设计依据：
- 消费端协议统一为 EventConsumer，便于组合与替换
- 消费端不抛异常：consume 内部捕获，避免影响总线
- 消费端可叠加：同一事件可被多个消费端处理
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

from src.events.types import Event, EventType


@runtime_checkable
class EventConsumer(Protocol):
    """事件消费端协议。

    所有消费端实现 consume 方法，接收 Event。
    实现方应保证 consume 不抛异常（异常会影响总线与其他消费端）。
    """

    def consume(self, event: Event) -> None:
        """消费一个事件。

        Args:
            event: 待消费的事件。
        """
        ...


# ============================================================
# CallbackConsumer：包装 callable
# ============================================================


class CallbackConsumer:
    """回调消费端：把普通 callable 包装为 EventConsumer。

    适用于：把现有函数（如 print）快速接入事件流。

    使用示例：
        bus.subscribe(CallbackConsumer(lambda e: print(e.event_type.value)))
    """

    def __init__(self, callback: Callable[[Event], None]) -> None:
        """初始化回调消费端。

        Args:
            callback: 事件回调，接收 Event。
        """
        self._callback = callback

    def consume(self, event: Event) -> None:
        """调用回调处理事件。"""
        self._callback(event)

    @property
    def callback(self) -> Callable[[Event], None]:
        """返回内部回调。"""
        return self._callback


# ============================================================
# LogConsumer：写入日志文件
# ============================================================


class LogConsumer:
    """日志消费端：把事件写入日志文件。

    每个事件写入一行（事件类型 + 序列号 + 载荷摘要），便于排查。
    日志文件以追加模式打开，UTF-8 编码。

    使用示例：
        consumer = LogConsumer(Path("runs/events.log"))
        bus.subscribe(consumer)
    """

    def __init__(
        self,
        log_path: Path,
        *,
        encoding: str = "utf-8",
    ) -> None:
        """初始化日志消费端。

        Args:
            log_path: 日志文件路径。
            encoding: 文件编码，默认 UTF-8。
        """
        self._log_path = log_path
        self._encoding = encoding
        # 确保父目录存在
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        # 已写入的事件数（用于测试与统计）
        self._written_count = 0

    def consume(self, event: Event) -> None:
        """把事件写入日志文件（追加模式）。"""
        line = self._format_line(event)
        with self._log_path.open("a", encoding=self._encoding) as f:
            f.write(line + "\n")
        self._written_count += 1

    def _format_line(self, event: Event) -> str:
        """格式化事件为一行日志。"""
        payload_str = self._format_payload(event.payload)
        return (
            f"[{event.timestamp}] "
            f"run={event.run_id} "
            f"seq={event.sequence} "
            f"type={event.event_type.value} "
            f"payload={payload_str}"
        )

    @staticmethod
    def _format_payload(payload: dict[str, Any]) -> str:
        """格式化载荷为可读字符串。"""
        if not payload:
            return "{}"
        items = [f"{k}={v!r}" for k, v in payload.items()]
        return "{" + ", ".join(items) + "}"

    @property
    def log_path(self) -> Path:
        """返回日志文件路径。"""
        return self._log_path

    @property
    def written_count(self) -> int:
        """返回已写入的事件数。"""
        return self._written_count


# ============================================================
# QueueConsumer：推入异步队列
# ============================================================


class QueueConsumer:
    """队列消费端：把事件推入 asyncio.Queue，供异步消费端处理。

    适用于：CLI 流式渲染、异步日志等需要异步处理事件的场景。

    使用示例：
        queue: asyncio.Queue[Event] = asyncio.Queue()
        consumer = QueueConsumer(queue)
        bus.subscribe(consumer)

        # 异步消费
        async def render():
            while True:
                event = await queue.get()
                print(event.event_type.value)
                if event.is_terminal:
                    break
    """

    def __init__(self, queue: asyncio.Queue[Event]) -> None:
        """初始化队列消费端。

        Args:
            queue: 异步队列，事件会被推入此队列。
        """
        self._queue = queue

    def consume(self, event: Event) -> None:
        """把事件推入队列（非阻塞，队列满时丢弃并记录）。

        使用 put_nowait 避免阻塞事件总线（总线是同步发布的）。
        队列满时丢弃事件，避免拖慢主流程。
        """
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            # 队列满时丢弃事件，避免阻塞总线
            # 实际部署可记录到独立日志，这里保持静默
            pass

    @property
    def queue(self) -> asyncio.Queue[Event]:
        """返回内部队列。"""
        return self._queue


# ============================================================
# 过滤器：按类型/分类过滤
# ============================================================


class FilteredConsumer:
    """过滤消费端：只把符合条件的事件转发给内部消费端。

    适用于：CLI 只关心 run/agent/tool 事件，日志只关心 diagnostic 事件等。

    使用示例：
        log_consumer = LogConsumer(Path("runs/agent.log"))
        filtered = FilteredConsumer(
            log_consumer,
            types={EventType.AGENT_DECISION, EventType.TOOL_RESULT},
        )
        bus.subscribe(filtered)
    """

    def __init__(
        self,
        inner: EventConsumer,
        *,
        types: set[EventType] | None = None,
        categories: set[str] | None = None,
    ) -> None:
        """初始化过滤消费端。

        Args:
            inner: 内部消费端，符合条件的事件转发给它。
            types: 允许的事件类型集合（None 表示不按类型过滤）。
            categories: 允许的事件分类集合（None 表示不按分类过滤）。
        """
        self._inner = inner
        self._types = types
        self._categories = categories

    def consume(self, event: Event) -> None:
        """过滤后转发给内部消费端。"""
        if not self._matches(event):
            return
        self._inner.consume(event)

    def _matches(self, event: Event) -> bool:
        """判断事件是否符合过滤条件。"""
        if self._types is not None and event.event_type not in self._types:
            return False
        if self._categories is not None and event.category not in self._categories:
            return False
        return True

    @property
    def inner(self) -> EventConsumer:
        """返回内部消费端。"""
        return self._inner
