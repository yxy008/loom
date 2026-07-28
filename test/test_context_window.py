"""ContextWindow 测试用例。

覆盖 src/context/window.py：
- char_budget 校验
- add_user / add_assistant / add_tool 消息添加
- pin_last / pin_by_index 关键信息标记
- build 空窗口
- build 全部保留（未超预算）
- build 裁剪超预算消息
- build pinned 消息始终保留
- build 至少保留最近一条消息
- 链式调用返回 self
- __len__ / pinned_count / char_budget 查询
"""

from __future__ import annotations

import pytest

from src.context.window import ContextWindow, Message


# ============================================================
# 初始化与参数校验测试
# ============================================================


def test_context_window_default_budget() -> None:
    """默认字符预算应为 8000。"""
    window = ContextWindow()
    assert window.char_budget == 8000


def test_context_window_custom_budget() -> None:
    """应支持自定义字符预算。"""
    window = ContextWindow(char_budget=4096)
    assert window.char_budget == 4096


def test_context_window_rejects_non_positive_budget() -> None:
    """非正数字符预算应抛 ValueError。"""
    with pytest.raises(ValueError, match="char_budget"):
        ContextWindow(char_budget=0)
    with pytest.raises(ValueError, match="char_budget"):
        ContextWindow(char_budget=-100)


# ============================================================
# 消息添加测试
# ============================================================


def test_context_window_add_user_message() -> None:
    """add_user 应添加 role=user 的消息。"""
    window = ContextWindow().add_user("你好")
    assert len(window) == 1
    messages = window.build()
    assert messages == [{"role": "user", "content": "你好"}]


def test_context_window_add_assistant_message() -> None:
    """add_assistant 应添加 role=assistant 的消息。"""
    window = ContextWindow().add_assistant("正在处理")
    messages = window.build()
    assert messages == [{"role": "assistant", "content": "正在处理"}]


def test_context_window_add_tool_message() -> None:
    """add_tool 应添加 role=tool 的消息，meta 不进入输出。"""
    window = ContextWindow().add_tool(
        "exit_code=0", meta={"tool_name": "shell", "call_id": "c1"}
    )
    messages = window.build()
    assert messages == [{"role": "tool", "content": "exit_code=0"}]


def test_context_window_add_message_with_preset_pin() -> None:
    """add_message 应支持添加预设 is_pinned 的 Message。"""
    window = ContextWindow().add_message(
        Message(role="user", content="重要交代", is_pinned=True)
    )
    assert window.pinned_count == 1
    messages = window.build()
    assert messages == [{"role": "user", "content": "重要交代"}]


def test_context_window_preserves_message_order() -> None:
    """build() 返回的消息应按时间顺序排列。"""
    window = (
        ContextWindow()
        .add_user("第一条")
        .add_assistant("第二条")
        .add_tool("第三条")
    )
    messages = window.build()
    assert [m["content"] for m in messages] == ["第一条", "第二条", "第三条"]
    assert [m["role"] for m in messages] == ["user", "assistant", "tool"]


# ============================================================
# pin 机制测试
# ============================================================


def test_context_window_pin_last() -> None:
    """pin_last 应标记最后一条消息为 pinned。"""
    window = ContextWindow().add_user("a").add_user("b").pin_last()
    assert window.pinned_count == 1


def test_context_window_pin_last_on_empty_does_nothing() -> None:
    """空窗口调用 pin_last 不应抛异常。"""
    window = ContextWindow()
    window.pin_last()
    assert window.pinned_count == 0


def test_context_window_pin_by_index() -> None:
    """pin_by_index 应支持正索引与负索引。"""
    window = ContextWindow().add_user("a").add_user("b").add_user("c")
    window.pin_by_index(0).pin_by_index(-1)
    assert window.pinned_count == 2


# ============================================================
# build 裁剪策略测试
# ============================================================


def test_context_window_build_empty_returns_empty_list() -> None:
    """空窗口 build() 应返回空列表。"""
    window = ContextWindow()
    assert window.build() == []


def test_context_window_build_keeps_all_when_under_budget() -> None:
    """未超预算时应保留全部消息。"""
    window = (
        ContextWindow(char_budget=1000)
        .add_user("短消息1")
        .add_assistant("短消息2")
        .add_tool("短消息3")
    )
    messages = window.build()
    assert len(messages) == 3


def test_context_window_build_trims_old_unpinned_messages() -> None:
    """超预算时应按"最近优先"裁剪较早的未 pinned 消息。"""
    # 每条消息 10 字符，预算 25，应保留最后 2 条
    window = (
        ContextWindow(char_budget=25)
        .add_user("0123456789")  # 10 字符，将被裁剪
        .add_assistant("0123456789")  # 10 字符，保留
        .add_tool("0123456789")  # 10 字符，保留
    )
    messages = window.build()
    # 应保留最后两条（最近优先）
    assert len(messages) == 2
    assert messages[0]["content"] == "0123456789"
    assert messages[1]["content"] == "0123456789"


def test_context_window_build_pinned_always_retained() -> None:
    """pinned 消息应始终保留，即使整体超预算。"""
    # 预算只有 15，但有一条 pinned 消息 10 字符 + 一条普通消息 10 字符
    window = (
        ContextWindow(char_budget=15)
        .add_user("pinned_msg")  # 10 字符
        .pin_last()
        .add_assistant("normal_msg")  # 10 字符，超预算但作为最近一条仍保留
    )
    messages = window.build()
    # pinned 始终保留；最近一条非 pinned 也至少保留
    assert any(m["content"] == "pinned_msg" for m in messages)
    assert any(m["content"] == "normal_msg" for m in messages)


def test_context_window_build_keeps_at_least_latest_message() -> None:
    """即使最近一条未 pinned 消息超预算，也应至少保留它。"""
    # 预算 5，最近一条消息 20 字符，远超预算
    window = ContextWindow(char_budget=5).add_user("这是一条很长的消息超过预算")
    messages = window.build()
    # 至少保留最近一条
    assert len(messages) == 1
    assert messages[0]["content"] == "这是一条很长的消息超过预算"


def test_context_window_build_pinned_preserves_time_order() -> None:
    """pinned 消息与未 pinned 消息混合时应保持时间顺序。"""
    window = (
        ContextWindow(char_budget=1000)
        .add_user("u1")
        .add_assistant("a1")
        .pin_last()  # a1 pinned
        .add_tool("t1")
        .add_user("u2")
        .pin_last()  # u2 pinned
    )
    messages = window.build()
    # 应按时间顺序：u1, a1, t1, u2
    assert [m["content"] for m in messages] == ["u1", "a1", "t1", "u2"]


def test_context_window_build_skips_oversized_unpinned() -> None:
    """单条未 pinned 消息超过剩余预算应被跳过，不截断。"""
    # 预算 30：第一条 40 字符（超），第二条 10 字符，第三条 10 字符
    window = (
        ContextWindow(char_budget=30)
        .add_user("x" * 40)  # 40 字符，超预算，跳过
        .add_assistant("y" * 10)  # 10 字符，保留
        .add_tool("z" * 10)  # 10 字符，保留
    )
    messages = window.build()
    contents = [m["content"] for m in messages]
    # 第二条、第三条保留；第一条因单条超剩余预算被跳过，
    # 但若最近一条被跳过会强制保留，这里第一条不是最近一条，故不保留
    assert "y" * 10 in contents
    assert "z" * 10 in contents
    assert "x" * 40 not in contents


# ============================================================
# 链式调用与状态查询测试
# ============================================================


def test_context_window_add_methods_return_self() -> None:
    """所有 add 方法和 pin 方法应返回 self 以支持链式调用。"""
    window = ContextWindow()
    assert window.add_user("a") is window
    assert window.add_assistant("b") is window
    assert window.add_tool("c") is window
    assert window.add_message(Message(role="user", content="d")) is window
    assert window.pin_last() is window
    assert window.pin_by_index(0) is window


def test_context_window_len_returns_total_count() -> None:
    """__len__ 应返回已添加消息总数，包括被裁剪的。"""
    window = (
        ContextWindow(char_budget=10)
        .add_user("a")
        .add_user("b")
        .add_user("c")
    )
    assert len(window) == 3


def test_context_window_pinned_count() -> None:
    """pinned_count 应返回 pinned 消息数量。"""
    window = (
        ContextWindow()
        .add_user("a")
        .pin_last()
        .add_user("b")
        .add_user("c")
        .pin_last()
    )
    assert window.pinned_count == 2


def test_context_window_message_dataclass_defaults() -> None:
    """Message dataclass 的默认值应符合设计。"""
    msg = Message(role="user", content="hello")
    assert msg.is_pinned is False
    assert msg.meta == {}
    # 两个 Message 的 meta 不应共享底层 dict
    msg_a = Message(role="user", content="a")
    msg_b = Message(role="user", content="b")
    msg_a.meta["k"] = "v"
    assert msg_b.meta == {}
