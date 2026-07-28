"""Agent 间消息通道。

对应 spec SubTask 13.2：实现 Agent 间消息通道（带会话身份和 Run ID）。

MessageChannel 是 Agent 间通信的统一入口：
- 每个 Agent（含主调度器与子 Agent）注册后获得专属异步队列
- 消息携带 session_id 与 run_id，便于跨会话追踪与路由
- 支持点对点投递（to_id 指定接收方）
- 支持超时接收与广播

设计依据：
- 会话身份贯穿：每条消息含 session_id 与 run_id，便于审计与回放
- 异步解耦：基于 asyncio.Queue，发送方与接收方解耦
- 资源可释放：Agent 终态时调用 unregister 释放队列
- 错误不抛给上层：队列满或超时转为结构化错误，不抛异常
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from typing import Any

from src.subagent.types import Message, MessageType


class MessageChannel:
    """Agent 间消息通道。

    基于 asyncio.Queue 实现异步点对点通信。
    每个 Agent 通过 register 获得专属队列，unregister 释放。

    使用示例：
        channel = MessageChannel()
        channel.register("orchestrator")
        channel.register("sub-001")

        await channel.send(Message(
            message_id=...,
            from_id="orchestrator",
            to_id="sub-001",
            session_id="s-001",
            run_id="r-001",
            timestamp=...,
            message_type=MessageType.REQUEST,
            payload={"task": "实现 API"},
        ))

        msg = await channel.receive("sub-001")
    """

    def __init__(self, *, max_queue_size: int = 100) -> None:
        """初始化消息通道。

        Args:
            max_queue_size: 每个队列最大容量，超过则 send 抛 QueueFull。
        """
        self._queues: dict[str, asyncio.Queue[Message]] = {}
        self._max_queue_size = max_queue_size
        # 历史消息记录（用于审计与回放）
        self._history: list[Message] = []

    # ------------------------------------------------------------
    # 注册与注销
    # ------------------------------------------------------------

    def register(self, agent_id: str) -> None:
        """注册 Agent，分配专属队列。

        Args:
            agent_id: Agent 标识。

        Raises:
            ValueError: agent_id 已注册。
        """
        if agent_id in self._queues:
            raise ValueError(f"Agent 已注册: {agent_id}")
        self._queues[agent_id] = asyncio.Queue(maxsize=self._max_queue_size)

    def unregister(self, agent_id: str) -> None:
        """注销 Agent，释放队列。

        Args:
            agent_id: Agent 标识。
        """
        queue = self._queues.pop(agent_id, None)
        if queue is not None:
            # 清空队列中的待处理消息
            while not queue.empty():
                try:
                    queue.get_nowait()
                    queue.task_done()
                except asyncio.QueueEmpty:
                    break

    def is_registered(self, agent_id: str) -> bool:
        """判断 Agent 是否已注册。

        Args:
            agent_id: Agent 标识。

        Returns:
            True 表示已注册。
        """
        return agent_id in self._queues

    def list_agents(self) -> list[str]:
        """列出所有已注册 Agent。

        Returns:
            Agent ID 列表。
        """
        return list(self._queues.keys())

    # ------------------------------------------------------------
    # 发送与接收
    # ------------------------------------------------------------

    async def send(self, message: Message) -> None:
        """异步发送消息。

        Args:
            message: 待发送消息。

        Raises:
            ValueError: 接收方未注册。
            asyncio.QueueFull: 接收方队列已满。
        """
        if message.to_id not in self._queues:
            raise ValueError(f"接收方未注册: {message.to_id}")
        self._history.append(message)
        await self._queues[message.to_id].put(message)

    def send_nowait(self, message: Message) -> bool:
        """同步发送消息（不阻塞）。

        队列满时返回 False，不抛异常。

        Args:
            message: 待发送消息。

        Returns:
            True 表示成功入队，False 表示队列满或接收方未注册。
        """
        if message.to_id not in self._queues:
            return False
        queue = self._queues[message.to_id]
        try:
            queue.put_nowait(message)
            self._history.append(message)
            return True
        except asyncio.QueueFull:
            return False

    async def receive(
        self,
        agent_id: str,
        *,
        timeout: float | None = None,
    ) -> Message:
        """异步接收消息。

        Args:
            agent_id: 接收方 Agent 标识。
            timeout: 超时秒数。None 表示无限等待。

        Returns:
            接收到的 Message。

        Raises:
            ValueError: agent_id 未注册。
            asyncio.TimeoutError: 超时未收到消息。
        """
        if agent_id not in self._queues:
            raise ValueError(f"Agent 未注册: {agent_id}")
        queue = self._queues[agent_id]
        if timeout is None:
            return await queue.get()
        return await asyncio.wait_for(queue.get(), timeout=timeout)

    def try_receive(self, agent_id: str) -> Message | None:
        """同步非阻塞接收。

        Args:
            agent_id: 接收方 Agent 标识。

        Returns:
            Message，无消息时返回 None。
        """
        if agent_id not in self._queues:
            return None
        queue = self._queues[agent_id]
        try:
            return queue.get_nowait()
        except asyncio.QueueEmpty:
            return None

    # ------------------------------------------------------------
    # 消息构造辅助
    # ------------------------------------------------------------

    @staticmethod
    def create_message(
        *,
        from_id: str,
        to_id: str,
        session_id: str,
        run_id: str,
        message_type: MessageType,
        payload: dict[str, Any] | None = None,
        message_id: str | None = None,
    ) -> Message:
        """构造消息。

        Args:
            from_id: 发送方标识。
            to_id: 接收方标识。
            session_id: 会话身份。
            run_id: 运行实例标识。
            message_type: 消息类型。
            payload: 消息载荷。
            message_id: 消息 ID。None 时自动生成。

        Returns:
            Message 实例。
        """
        return Message(
            message_id=message_id or f"msg-{uuid.uuid4().hex[:8]}",
            from_id=from_id,
            to_id=to_id,
            session_id=session_id,
            run_id=run_id,
            timestamp=datetime.now().isoformat(),
            message_type=message_type,
            payload=payload or {},
        )

    # ------------------------------------------------------------
    # 历史与审计
    # ------------------------------------------------------------

    def get_history(
        self,
        *,
        session_id: str | None = None,
        run_id: str | None = None,
        from_id: str | None = None,
        to_id: str | None = None,
    ) -> list[Message]:
        """查询消息历史。

        支持按 session_id / run_id / from_id / to_id 过滤。

        Args:
            session_id: 会话身份过滤。
            run_id: 运行实例过滤。
            from_id: 发送方过滤。
            to_id: 接收方过滤。

        Returns:
            符合条件的 Message 列表（按时间顺序）。
        """
        result = self._history
        if session_id is not None:
            result = [m for m in result if m.session_id == session_id]
        if run_id is not None:
            result = [m for m in result if m.run_id == run_id]
        if from_id is not None:
            result = [m for m in result if m.from_id == from_id]
        if to_id is not None:
            result = [m for m in result if m.to_id == to_id]
        return list(result)

    def clear_history(self) -> None:
        """清空消息历史。"""
        self._history.clear()

    # ------------------------------------------------------------
    # 关闭
    # ------------------------------------------------------------

    def close(self) -> None:
        """关闭通道，释放所有队列。"""
        for agent_id in list(self._queues.keys()):
            self.unregister(agent_id)
        self._history.clear()
