"""取消控制器测试用例。

覆盖 src/cli/cancel.py 的主要功能：
- CancelRequested 异常
- CancelController 状态查询与设置（is_cancelled / reason）
- request_cancel / check_cancelled / reset
- on_cancel 回调（含已取消状态下立即调用）
- make_cancelled_event
- 上下文管理（__enter__ / __exit__）
"""

from __future__ import annotations

import pytest

from src.cli.cancel import CancelController, CancelRequested
from src.events.types import EventType, RunContext


# ============================================================
# CancelRequested 异常测试
# ============================================================


def test_cancel_requested_is_exception() -> None:
    """CancelRequested 应是 Exception 子类。"""
    exc = CancelRequested("用户取消")
    assert isinstance(exc, Exception)
    assert str(exc) == "用户取消"


def test_cancel_requested_default_message() -> None:
    """CancelRequested 默认无消息。"""
    exc = CancelRequested()
    assert isinstance(exc, Exception)


# ============================================================
# CancelController 状态测试
# ============================================================


def test_controller_initial_state() -> None:
    """新控制器初始状态应为未取消。"""
    controller = CancelController()
    assert not controller.is_cancelled
    assert controller.reason == ""
    assert not controller.signal_registered


def test_controller_request_cancel() -> None:
    """request_cancel 应设置取消标志与原因。"""
    controller = CancelController()
    controller.request_cancel(reason="测试取消")

    assert controller.is_cancelled
    assert controller.reason == "测试取消"


def test_controller_request_cancel_default_reason() -> None:
    """request_cancel 默认原因为用户请求取消。"""
    controller = CancelController()
    controller.request_cancel()

    assert controller.is_cancelled
    assert "用户请求取消" in controller.reason


def test_controller_request_cancel_idempotent() -> None:
    """重复 request_cancel 应忽略后续请求。"""
    controller = CancelController()
    controller.request_cancel(reason="第一次")
    controller.request_cancel(reason="第二次")

    assert controller.reason == "第一次"


def test_controller_check_cancelled_raises() -> None:
    """取消后 check_cancelled 应抛 CancelRequested。"""
    controller = CancelController()
    controller.request_cancel(reason="测试")

    with pytest.raises(CancelRequested, match="测试"):
        controller.check_cancelled()


def test_controller_check_cancelled_no_raise_when_not_cancelled() -> None:
    """未取消时 check_cancelled 不应抛异常。"""
    controller = CancelController()
    controller.check_cancelled()  # 不抛异常


def test_controller_reset() -> None:
    """reset 应清除取消状态。"""
    controller = CancelController()
    controller.request_cancel(reason="测试")
    assert controller.is_cancelled

    controller.reset()

    assert not controller.is_cancelled
    assert controller.reason == ""


# ============================================================
# on_cancel 回调测试
# ============================================================


def test_controller_on_cancel_triggered_on_request() -> None:
    """request_cancel 时应触发 on_cancel 回调。"""
    controller = CancelController()
    calls: list[str] = []
    controller.on_cancel(lambda: calls.append("callback"))

    controller.request_cancel(reason="测试")

    assert calls == ["callback"]


def test_controller_on_cancel_multiple_callbacks() -> None:
    """多个 on_cancel 回调都应被触发。"""
    controller = CancelController()
    calls: list[str] = []
    controller.on_cancel(lambda: calls.append("first"))
    controller.on_cancel(lambda: calls.append("second"))

    controller.request_cancel()

    assert calls == ["first", "second"]


def test_controller_on_cancel_after_already_cancelled() -> None:
    """已取消状态下注册回调应立即调用。"""
    controller = CancelController()
    controller.request_cancel()

    calls: list[str] = []
    controller.on_cancel(lambda: calls.append("immediate"))

    assert calls == ["immediate"]


def test_controller_on_cancel_exception_isolated() -> None:
    """回调异常不应影响其他回调或取消流程。"""
    controller = CancelController()
    calls: list[str] = []

    def bad_callback() -> None:
        raise RuntimeError("回调故障")

    controller.on_cancel(bad_callback)
    controller.on_cancel(lambda: calls.append("good"))

    controller.request_cancel()  # 不应抛异常

    assert calls == ["good"]
    assert controller.is_cancelled


# ============================================================
# make_cancelled_event 测试
# ============================================================


def test_controller_make_cancelled_event() -> None:
    """make_cancelled_event 应生成 RUN_CANCELLED 事件。"""
    controller = CancelController()
    controller.request_cancel(reason="用户取消")
    ctx = RunContext.new_run(session_id="s-001", run_id="run-001")

    event = controller.make_cancelled_event(ctx)

    assert event.event_type is EventType.RUN_CANCELLED
    assert event.run_id == "run-001"
    assert event.session_id == "s-001"
    assert event.payload["reason"] == "用户取消"
    assert event.is_terminal


def test_controller_make_cancelled_event_with_extra_payload() -> None:
    """make_cancelled_event 应合并 extra_payload。"""
    controller = CancelController()
    controller.request_cancel(reason="测试")
    ctx = RunContext.new_run(session_id="s-001")

    event = controller.make_cancelled_event(
        ctx, extra_payload={"steps_done": 5, "progress": "50%"}
    )

    assert event.payload["reason"] == "测试"
    assert event.payload["steps_done"] == 5
    assert event.payload["progress"] == "50%"


# ============================================================
# 上下文管理测试
# ============================================================


def test_controller_context_manager_registers_signal() -> None:
    """上下文管理器应注册信号处理（主线程）。"""
    controller = CancelController()
    with controller:
        # 在主线程中应能注册（测试环境可能跳过）
        pass
    # 退出后应注销
    assert not controller.signal_registered


def test_controller_context_manager_does_not_raise() -> None:
    """上下文管理器应正常工作，不抛异常。"""
    controller = CancelController()
    with controller as ctx:
        assert ctx is controller


# ============================================================
# 信号处理测试（仅验证不抛异常）
# ============================================================


def test_controller_register_unregister_signal_safe() -> None:
    """register/unregister 信号处理应安全（非主线程可能跳过）。"""
    controller = CancelController()
    controller.register_signal_handler()
    # 重复注册应安全
    controller.register_signal_handler()
    controller.unregister_signal_handler()
    # 重复注销应安全
    controller.unregister_signal_handler()
    assert not controller.signal_registered


def test_controller_signal_handler_requests_cancel() -> None:
    """_signal_handler 应触发 request_cancel。"""
    controller = CancelController()
    # 直接调用 _signal_handler 模拟 Ctrl+C
    controller._signal_handler(signum=2, frame=None)

    assert controller.is_cancelled
    assert "signum=2" in controller.reason
