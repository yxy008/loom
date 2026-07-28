"""子 Agent 协作模块。

对应 spec Task 13：实现多 Agent 协作。

模块结构：
- types: 子 Agent 数据结构（SubAgentStatus / SubAgentResult / Message）
- subagent: SubAgent 生命周期管理（创建/执行/回收/释放）
- channel: Agent 间消息通道（带 session_id / run_id）
- concurrency: 并发控制器（并发执行 + 结果收集）

设计依据：
- T4 独立控制：子 Agent 终态由 AgentResult 决定，不由子 Agent 自述
- 错误隔离：单个子 Agent 失败不影响其他子 Agent
- 会话身份贯穿：所有消息携带 session_id 与 run_id
- 资源可释放：子 Agent 终态后释放消息队列等资源
"""

from src.subagent.channel import MessageChannel
from src.subagent.concurrency import ConcurrencyController
from src.subagent.subagent import SubAgent
from src.subagent.types import (
    SUBAGENT_TRANSITIONS,
    TERMINAL_SUBAGENT_STATES,
    Message,
    MessageType,
    SubAgentResult,
    SubAgentStatus,
    can_subagent_transition,
)

__all__ = [
    "ConcurrencyController",
    "Message",
    "MessageChannel",
    "MessageType",
    "SUBAGENT_TRANSITIONS",
    "SubAgent",
    "SubAgentResult",
    "SubAgentStatus",
    "TERMINAL_SUBAGENT_STATES",
    "can_subagent_transition",
]
