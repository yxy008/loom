"""统一事件流模块。

对应 spec Task 15：实现事件模型与服务边界。

模块构成：
- types: 事件类型枚举、Event 数据结构、RunContext 运行上下文
- bus: 事件总线（发布订阅、历史查询）
- consumers: 事件消费端协议（CLI、日志、回调、队列）

设计依据：
- Run ID 贯穿一次调度的所有事件，便于跨会话追踪与回放
- 事件模型为统一信源：CLI、日志、回调都从同一事件流消费
- 事件载荷为结构化 dict，便于序列化与回放
- 事件不抛异常：发布失败由总线捕获，不影响主流程
"""

from src.events.bus import EventBus
from src.events.consumers import (
    CallbackConsumer,
    EventConsumer,
    LogConsumer,
    QueueConsumer,
)
from src.events.types import (
    EVENT_CATEGORIES,
    Event,
    EventType,
    RunContext,
)

__all__ = [
    "Event",
    "EventType",
    "EVENT_CATEGORIES",
    "RunContext",
    "EventBus",
    "EventConsumer",
    "LogConsumer",
    "CallbackConsumer",
    "QueueConsumer",
]
