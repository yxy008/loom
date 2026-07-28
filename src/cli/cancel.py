"""任务取消控制器。

对应 spec SubTask 14.3：实现任务取消（中断信号、安全终止、进度保存）。

设计依据：
- 取消信号统一管理：用户按 Ctrl+C 或调用 request_cancel 都触发同一状态
- 协作式取消：长任务通过 is_cancelled 检查标志位，主动清理后退出
- 不强杀任务：避免资源未释放、状态未保存
- 取消可被消费端感知：通过事件流发布 RUN_CANCELLED 事件

取消流程：
1. 用户按 Ctrl+C 或调用 request_cancel()
2. CancelController 设置取消标志位
3. 运行中的任务在检查点（如每步开始、工具调用前）调用 check_cancelled()
4. 任务捕获 CancelRequested 异常，执行清理（保存进度、释放资源）
5. 发布 RUN_CANCELLED 事件，CLI 输出取消提示
"""

from __future__ import annotations

import signal
from typing import Any, Callable

from src.events.types import Event, EventType, RunContext


class CancelRequested(Exception):
    """取消请求异常。

    在任务执行过程中由 check_cancelled 抛出，
    用于在协程中传播取消信号。
    """


class CancelController:
    """任务取消控制器。

    管理取消标志位与信号处理：
    - request_cancel: 请求取消（设置标志位）
    - is_cancelled: 查询取消状态
    - check_cancelled: 在检查点调用，被取消时抛 CancelRequested
    - register_signal_handler: 注册 Ctrl+C 信号处理
    - unregister_signal_handler: 注销信号处理

    使用示例：
        controller = CancelController()
        controller.register_signal_handler()

        try:
            # 长任务循环
            while working:
                controller.check_cancelled()
                await do_step()
        except CancelRequested:
            await save_progress()
            print("任务已取消，进度已保存")
        finally:
            controller.unregister_signal_handler()
    """

    def __init__(self) -> None:
        """初始化取消控制器。"""
        self._cancelled: bool = False
        self._reason: str = ""
        self._signal_registered: bool = False
        self._previous_handler: Any = None
        # 取消回调：取消时调用，用于通知其他组件
        self._callbacks: list[Callable[[], None]] = []

    # ------------------------------------------------------------
    # 状态查询与设置
    # ------------------------------------------------------------

    @property
    def is_cancelled(self) -> bool:
        """是否已被取消。"""
        return self._cancelled

    @property
    def reason(self) -> str:
        """取消原因。"""
        return self._reason

    def request_cancel(self, reason: str = "用户请求取消") -> None:
        """请求取消任务。

        设置取消标志位并触发回调。不会抛异常，由任务自行检查。

        Args:
            reason: 取消原因。
        """
        if self._cancelled:
            # 已取消，重复请求忽略
            return
        self._cancelled = True
        self._reason = reason
        self._trigger_callbacks()

    def check_cancelled(self) -> None:
        """检查取消状态，被取消时抛 CancelRequested。

        在长任务的检查点调用（如每步开始、工具调用前）。
        """
        if self._cancelled:
            raise CancelRequested(self._reason)

    def reset(self) -> None:
        """重置取消状态。

        用于复用控制器或取消后重新开始。
        不影响信号处理注册状态。
        """
        self._cancelled = False
        self._reason = ""

    # ------------------------------------------------------------
    # 取消回调
    # ------------------------------------------------------------

    def on_cancel(self, callback: Callable[[], None]) -> None:
        """注册取消回调。

        回调在 request_cancel 时同步调用。
        已取消状态下注册会立即调用。

        Args:
            callback: 取消回调，无参数无返回。
        """
        if self._cancelled:
            callback()
            return
        self._callbacks.append(callback)

    def _trigger_callbacks(self) -> None:
        """触发所有取消回调（异常被捕获，不影响其他回调）。"""
        for callback in list(self._callbacks):
            try:
                callback()
            except Exception:
                # 回调异常不影响取消流程
                pass

    # ------------------------------------------------------------
    # 信号处理
    # ------------------------------------------------------------

    def register_signal_handler(self) -> None:
        """注册 Ctrl+C（SIGINT）信号处理。

        注册后用户按 Ctrl+C 会触发 request_cancel，而不是直接抛 KeyboardInterrupt。
        重复注册安全（先注销旧处理）。
        """
        if self._signal_registered:
            return
        try:
            self._previous_handler = signal.signal(
                signal.SIGINT, self._signal_handler
            )
            self._signal_registered = True
        except (ValueError, OSError):
            # 非主线程无法注册信号处理，忽略
            # 测试环境也可能失败
            pass

    def unregister_signal_handler(self) -> None:
        """注销信号处理，恢复之前的处理。"""
        if not self._signal_registered:
            return
        try:
            signal.signal(signal.SIGINT, self._previous_handler or signal.SIG_DFL)
        except (ValueError, OSError):
            pass
        finally:
            self._signal_registered = False
            self._previous_handler = None

    def _signal_handler(self, signum: int, frame: Any) -> None:
        """SIGINT 信号处理：请求取消。

        首次 Ctrl+C 请求取消；连续 Ctrl+C（已取消状态）时恢复默认行为，
        允许用户强制中断。
        """
        if self._cancelled:
            # 已取消，用户再次按 Ctrl+C，恢复默认行为（强制中断）
            self.unregister_signal_handler()
            return
        self.request_cancel(reason=f"收到中断信号（signum={signum}）")

    @property
    def signal_registered(self) -> bool:
        """是否已注册信号处理。"""
        return self._signal_registered

    # ------------------------------------------------------------
    # 取消事件生成
    # ------------------------------------------------------------

    def make_cancelled_event(
        self,
        ctx: RunContext,
        *,
        extra_payload: dict[str, Any] | None = None,
    ) -> Event:
        """生成 RUN_CANCELLED 事件。

        Args:
            ctx: 运行上下文。
            extra_payload: 附加载荷（如已完成的步数）。

        Returns:
            RUN_CANCELLED 事件。
        """
        payload: dict[str, Any] = {"reason": self._reason}
        if extra_payload:
            payload.update(extra_payload)
        return ctx.make_event(EventType.RUN_CANCELLED, payload=payload)

    # ------------------------------------------------------------
    # 上下文管理（便于在 try/finally 中使用）
    # ------------------------------------------------------------

    def __enter__(self) -> "CancelController":
        """进入上下文：注册信号处理。"""
        self.register_signal_handler()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """退出上下文：注销信号处理。"""
        self.unregister_signal_handler()
