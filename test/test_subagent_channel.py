"""Agent 间消息通道测试用例。

覆盖 src/subagent/channel.py 的主要功能：
- register / unregister / is_registered / list_agents
- send / receive（异步）
- send_nowait / try_receive（同步）
- 接收方未注册错误
- 队列满处理
- receive 超时
- create_message 工厂方法
- get_history 历史查询
- clear_history / close
"""

from __future__ import annotations

import asyncio

import pytest

from src.subagent.channel import MessageChannel
from src.subagent.types import Message, MessageType


# ============================================================
# 注册与注销测试
# ============================================================


def test_channel_register() -> None:
    """register 应添加 Agent 队列。"""
    channel = MessageChannel()
    channel.register("orchestrator")

    assert channel.is_registered("orchestrator") is True
    assert channel.is_registered("sub-001") is False
    assert channel.list_agents() == ["orchestrator"]


def test_channel_register_duplicate_raises() -> None:
    """重复注册同一 agent_id 应抛 ValueError。"""
    channel = MessageChannel()
    channel.register("orchestrator")

    with pytest.raises(ValueError, match="已注册"):
        channel.register("orchestrator")


def test_channel_unregister() -> None:
    """unregister 应释放队列。"""
    channel = MessageChannel()
    channel.register("orchestrator")
    channel.register("sub-001")

    channel.unregister("orchestrator")

    assert channel.is_registered("orchestrator") is False
    assert channel.is_registered("sub-001") is True
    assert "orchestrator" not in channel.list_agents()


def test_channel_unregister_not_registered_no_error() -> None:
    """unregister 未注册的 agent_id 不应抛异常。"""
    channel = MessageChannel()
    # 不抛异常
    channel.unregister("not-exist")


def test_channel_list_agents() -> None:
    """list_agents 应返回所有已注册 Agent。"""
    channel = MessageChannel()
    channel.register("a")
    channel.register("b")
    channel.register("c")

    agents = channel.list_agents()
    assert set(agents) == {"a", "b", "c"}


# ============================================================
# 异步发送与接收测试
# ============================================================


@pytest.mark.asyncio
async def test_channel_send_and_receive() -> None:
    """send 与 receive 应正确投递消息。"""
    channel = MessageChannel()
    channel.register("orchestrator")
    channel.register("sub-001")

    msg = Message(
        message_id="m-001",
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        timestamp="2026-07-04T10:00:00",
        message_type=MessageType.REQUEST,
        payload={"task": "实现 API"},
    )
    await channel.send(msg)

    received = await channel.receive("sub-001")
    assert received is msg
    assert received.from_id == "orchestrator"
    assert received.to_id == "sub-001"
    assert received.payload == {"task": "实现 API"}


@pytest.mark.asyncio
async def test_channel_send_unregistered_receiver_raises() -> None:
    """send 到未注册接收方应抛 ValueError。"""
    channel = MessageChannel()
    channel.register("orchestrator")

    msg = Message(
        message_id="m-001",
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        timestamp="2026-07-04T10:00:00",
        message_type=MessageType.REQUEST,
    )
    with pytest.raises(ValueError, match="接收方未注册"):
        await channel.send(msg)


@pytest.mark.asyncio
async def test_channel_receive_unregistered_raises() -> None:
    """receive 未注册 Agent 应抛 ValueError。"""
    channel = MessageChannel()
    with pytest.raises(ValueError, match="Agent 未注册"):
        await channel.receive("not-exist")


@pytest.mark.asyncio
async def test_channel_receive_timeout() -> None:
    """receive 超时应抛 asyncio.TimeoutError。"""
    channel = MessageChannel()
    channel.register("sub-001")

    with pytest.raises(asyncio.TimeoutError):
        await channel.receive("sub-001", timeout=0.05)


# ============================================================
# 同步发送与接收测试
# ============================================================


def test_channel_send_nowait_success() -> None:
    """send_nowait 在队列未满时应成功。"""
    channel = MessageChannel()
    channel.register("sub-001")

    msg = Message(
        message_id="m-001",
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        timestamp="2026-07-04T10:00:00",
        message_type=MessageType.REQUEST,
    )
    result = channel.send_nowait(msg)
    assert result is True


def test_channel_send_nowait_unregistered_returns_false() -> None:
    """send_nowait 到未注册接收方应返回 False。"""
    channel = MessageChannel()
    msg = Message(
        message_id="m-001",
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        timestamp="2026-07-04T10:00:00",
        message_type=MessageType.REQUEST,
    )
    result = channel.send_nowait(msg)
    assert result is False


def test_channel_send_nowait_queue_full_returns_false() -> None:
    """队列满时 send_nowait 应返回 False。"""
    channel = MessageChannel(max_queue_size=1)
    channel.register("sub-001")

    msg1 = Message(
        message_id="m-001",
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        timestamp="2026-07-04T10:00:00",
        message_type=MessageType.REQUEST,
    )
    msg2 = Message(
        message_id="m-002",
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        timestamp="2026-07-04T10:00:01",
        message_type=MessageType.REQUEST,
    )
    assert channel.send_nowait(msg1) is True
    assert channel.send_nowait(msg2) is False  # 队列已满


def test_channel_try_receive_empty_returns_none() -> None:
    """try_receive 在无消息时应返回 None。"""
    channel = MessageChannel()
    channel.register("sub-001")

    assert channel.try_receive("sub-001") is None


def test_channel_try_receive_unregistered_returns_none() -> None:
    """try_receive 未注册 Agent 应返回 None。"""
    channel = MessageChannel()
    assert channel.try_receive("not-exist") is None


def test_channel_send_nowait_then_try_receive() -> None:
    """send_nowait 后 try_receive 应取到消息。"""
    channel = MessageChannel()
    channel.register("sub-001")

    msg = Message(
        message_id="m-001",
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        timestamp="2026-07-04T10:00:00",
        message_type=MessageType.REQUEST,
        payload={"x": 1},
    )
    assert channel.send_nowait(msg) is True

    received = channel.try_receive("sub-001")
    assert received is msg
    assert received.payload == {"x": 1}


# ============================================================
# create_message 工厂方法测试
# ============================================================


def test_channel_create_message_default_id() -> None:
    """create_message 未提供 message_id 时应自动生成。"""
    msg = MessageChannel.create_message(
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        message_type=MessageType.REQUEST,
        payload={"task": "x"},
    )
    assert msg.message_id.startswith("msg-")
    assert msg.from_id == "orchestrator"
    assert msg.to_id == "sub-001"
    assert msg.session_id == "s-001"
    assert msg.run_id == "r-001"
    assert msg.message_type is MessageType.REQUEST
    assert msg.payload == {"task": "x"}
    assert msg.timestamp != ""


def test_channel_create_message_explicit_id() -> None:
    """create_message 显式 message_id 应被采用。"""
    msg = MessageChannel.create_message(
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        message_type=MessageType.EVENT,
        payload=None,
        message_id="m-explicit",
    )
    assert msg.message_id == "m-explicit"
    assert msg.payload == {}


# ============================================================
# 历史与审计测试
# ============================================================


@pytest.mark.asyncio
async def test_channel_get_history_by_session() -> None:
    """按 session_id 过滤历史。"""
    channel = MessageChannel()
    channel.register("sub-001")
    channel.register("sub-002")

    msg1 = MessageChannel.create_message(
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        message_type=MessageType.REQUEST,
    )
    msg2 = MessageChannel.create_message(
        from_id="orchestrator",
        to_id="sub-002",
        session_id="s-002",
        run_id="r-002",
        message_type=MessageType.REQUEST,
    )
    await channel.send(msg1)
    await channel.send(msg2)

    history = channel.get_history(session_id="s-001")
    assert len(history) == 1
    assert history[0] is msg1


@pytest.mark.asyncio
async def test_channel_get_history_by_run_id() -> None:
    """按 run_id 过滤历史。"""
    channel = MessageChannel()
    channel.register("sub-001")

    msg1 = MessageChannel.create_message(
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        message_type=MessageType.REQUEST,
    )
    msg2 = MessageChannel.create_message(
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-002",
        message_type=MessageType.RESPONSE,
    )
    await channel.send(msg1)
    await channel.send(msg2)

    history = channel.get_history(run_id="r-002")
    assert len(history) == 1
    assert history[0] is msg2


@pytest.mark.asyncio
async def test_channel_get_history_by_from_id() -> None:
    """按 from_id 过滤历史。"""
    channel = MessageChannel()
    channel.register("sub-001")
    channel.register("orchestrator")

    msg1 = MessageChannel.create_message(
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        message_type=MessageType.REQUEST,
    )
    msg2 = MessageChannel.create_message(
        from_id="sub-001",
        to_id="orchestrator",
        session_id="s-001",
        run_id="r-001",
        message_type=MessageType.RESPONSE,
    )
    await channel.send(msg1)
    await channel.send(msg2)

    history = channel.get_history(from_id="sub-001")
    assert len(history) == 1
    assert history[0] is msg2


@pytest.mark.asyncio
async def test_channel_get_history_by_to_id() -> None:
    """按 to_id 过滤历史。"""
    channel = MessageChannel()
    channel.register("sub-001")
    channel.register("sub-002")

    msg1 = MessageChannel.create_message(
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        message_type=MessageType.REQUEST,
    )
    msg2 = MessageChannel.create_message(
        from_id="orchestrator",
        to_id="sub-002",
        session_id="s-001",
        run_id="r-001",
        message_type=MessageType.REQUEST,
    )
    await channel.send(msg1)
    await channel.send(msg2)

    history = channel.get_history(to_id="sub-002")
    assert len(history) == 1
    assert history[0] is msg2


@pytest.mark.asyncio
async def test_channel_get_history_combined_filter() -> None:
    """组合过滤条件应同时满足。"""
    channel = MessageChannel()
    channel.register("sub-001")

    msg1 = MessageChannel.create_message(
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        message_type=MessageType.REQUEST,
    )
    msg2 = MessageChannel.create_message(
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-002",  # 不同 session
        run_id="r-001",
        message_type=MessageType.REQUEST,
    )
    await channel.send(msg1)
    await channel.send(msg2)

    history = channel.get_history(session_id="s-001", run_id="r-001")
    assert len(history) == 1
    assert history[0] is msg1


def test_channel_clear_history() -> None:
    """clear_history 应清空历史。"""
    channel = MessageChannel()
    channel.register("sub-001")
    channel.send_nowait(
        MessageChannel.create_message(
            from_id="orchestrator",
            to_id="sub-001",
            session_id="s-001",
            run_id="r-001",
            message_type=MessageType.REQUEST,
        )
    )
    assert len(channel.get_history()) == 1

    channel.clear_history()
    assert len(channel.get_history()) == 0


# ============================================================
# 关闭测试
# ============================================================


def test_channel_close_releases_all() -> None:
    """close 应释放所有队列。"""
    channel = MessageChannel()
    channel.register("a")
    channel.register("b")
    channel.register("c")

    channel.close()

    assert channel.list_agents() == []
    assert channel.is_registered("a") is False


def test_channel_close_clears_history() -> None:
    """close 应清空历史。"""
    channel = MessageChannel()
    channel.register("sub-001")
    channel.send_nowait(
        MessageChannel.create_message(
            from_id="orchestrator",
            to_id="sub-001",
            session_id="s-001",
            run_id="r-001",
            message_type=MessageType.REQUEST,
        )
    )

    channel.close()

    assert len(channel.get_history()) == 0
