"""事件总线：发布订阅与历史查询。

对应 spec SubTask 15.1：定义统一事件流（Run ID、事件类型、载荷）。

EventBus 是统一事件流的中央枢纽：
- 发布端（Agent Loop、Orchestrator、CLI 等）通过 publish 发布事件
- 消费端（CLI 渲染器、日志、回调）通过 subscribe 订阅事件
- 历史查询：按 run_id / session_id / event_type / category 检索历史事件

设计依据：
- 事件不抛异常：消费端异常由总线捕获，不影响主流程与其他消费端
- 同步发布：保证事件顺序，简化并发模型；异步消费由消费端自行处理
- 历史保留：所有发布过的事件保留在内存，便于回放与查询
- 终态事件感知：发布终态事件后标记 run 结束
"""

from __future__ import annotations

from typing import Any, Callable

from src.events.types import (
    EVENT_CATEGORIES,
    Event,
    EventType,
    TERMINAL_EVENT_TYPES,
)


class EventBus:
    """事件总线：发布订阅 + 历史查询。

    使用示例：
        bus = EventBus()
        bus.subscribe(lambda e: print(e.event_type.value, e.payload))

        ctx = RunContext.new_run(session_id="s-001")
        bus.publish(ctx.make_event(EventType.RUN_STARTED, payload={"goal": "实现登录"}))
        bus.publish(ctx.make_event(EventType.RUN_COMPLETED))
    """

    def __init__(self) -> None:
        """初始化事件总线。"""
        # 消费端列表：每个 consumer 是一个 callable，接收 Event
        self._consumers: list[Callable[[Event], None]] = []
        # 历史事件（按发布顺序）
        self._history: list[Event] = []
        # 已结束的 run_id 集合（发布过终态事件）
        self._terminated_runs: set[str] = set()

    # ------------------------------------------------------------
    # 订阅
    # ------------------------------------------------------------

    def subscribe(self, consumer: Callable[[Event], None]) -> Callable[[], None]:
        """订阅事件。

        Args:
            consumer: 事件消费回调，接收 Event。

        Returns:
            取消订阅函数，调用后移除该订阅。
        """
        self._consumers.append(consumer)

        def unsubscribe() -> None:
            """取消订阅。"""
            try:
                self._consumers.remove(consumer)
            except ValueError:
                # 已移除，忽略
                pass

        return unsubscribe

    @property
    def consumer_count(self) -> int:
        """返回当前订阅数。"""
        return len(self._consumers)

    def clear_subscribers(self) -> None:
        """清空所有订阅（不影响历史事件）。"""
        self._consumers.clear()

    # ------------------------------------------------------------
    # 发布
    # ------------------------------------------------------------

    def publish(self, event: Event) -> None:
        """发布事件。

        事件会：
        1. 追加到历史
        2. 通知所有订阅者（异常被捕获，不影响其他订阅者）
        3. 终态事件标记 run 结束

        Args:
            event: 待发布的事件。
        """
        self._history.append(event)
        if event.event_type in TERMINAL_EVENT_TYPES:
            self._terminated_runs.add(event.run_id)

        for consumer in list(self._consumers):
            try:
                consumer(event)
            except Exception:
                # 消费端异常不影响主流程与其他消费端
                # 实际部署可注入日志记录器，这里保持静默避免循环
                pass

    def publish_many(self, events: list[Event]) -> None:
        """批量发布事件（按列表顺序）。"""
        for event in events:
            self.publish(event)

    # ------------------------------------------------------------
    # 历史查询
    # ------------------------------------------------------------

    @property
    def history(self) -> list[Event]:
        """返回历史事件列表（按发布顺序）。"""
        return list(self._history)

    def get_events_by_run(self, run_id: str) -> list[Event]:
        """按 run_id 检索事件。"""
        return [e for e in self._history if e.run_id == run_id]

    def get_events_by_session(self, session_id: str) -> list[Event]:
        """按 session_id 检索事件。"""
        return [e for e in self._history if e.session_id == session_id]

    def get_events_by_type(self, event_type: EventType) -> list[Event]:
        """按事件类型检索。"""
        return [e for e in self._history if e.event_type is event_type]

    def get_events_by_category(self, category: str) -> list[Event]:
        """按事件分类检索。

        Args:
            category: 分类名（run/agent/tool/orchestration/progress/diagnostic）。

        Returns:
            该分类下的所有事件；未知分类返回空列表。
        """
        types = EVENT_CATEGORIES.get(category)
        if not types:
            return []
        return [e for e in self._history if e.event_type in types]

    def get_terminal_events(self, run_id: str) -> list[Event]:
        """检索指定 run 的终态事件。"""
        return [
            e
            for e in self._history
            if e.run_id == run_id and e.event_type in TERMINAL_EVENT_TYPES
        ]

    def is_run_terminated(self, run_id: str) -> bool:
        """判断 run 是否已结束（发布过终态事件）。"""
        return run_id in self._terminated_runs

    # ------------------------------------------------------------
    # 统计与清理
    # ------------------------------------------------------------

    def count(self) -> int:
        """返回历史事件总数。"""
        return len(self._history)

    def count_by_type(self) -> dict[EventType, int]:
        """按类型统计事件数。"""
        stats: dict[EventType, int] = {}
        for event in self._history:
            stats[event.event_type] = stats.get(event.event_type, 0) + 1
        return stats

    def summary(self) -> dict[str, Any]:
        """返回总线摘要。"""
        return {
            "total_events": len(self._history),
            "consumer_count": len(self._consumers),
            "terminated_runs": sorted(self._terminated_runs),
            "by_type": {
                t.value: c for t, c in self.count_by_type().items()
            },
        }

    def clear_history(self) -> None:
        """清空历史事件（不影响订阅者）。"""
        self._history.clear()
        self._terminated_runs.clear()
