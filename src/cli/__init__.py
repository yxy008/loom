"""CLI 用户入口模块。

对应 spec Task 14：实现 CLI 用户入口。

模块构成：
- cancel: 取消控制器（中断信号、安全终止）
- stream: 流式渲染器（订阅事件流，实时输出）
- app: 交互式命令行应用（REPL 循环）

设计依据：
- CLI 不直接耦合 AgentLoop/Orchestrator，通过 TaskRunner Protocol 注入
- 流式输出基于事件流：CLI 订阅 EventBus，实时渲染
- 取消信号统一由 CancelController 管理：Ctrl+C 触发协作式取消
- 命令系统：/exit /quit /cancel /help /status /history
"""

from src.cli.app import (
    CLIApp,
    CLICommand,
    COMMAND_ALIASES,
    RunResult,
    TaskRunner,
    finish_run,
    start_run,
)
from src.cli.cancel import CancelController, CancelRequested
from src.cli.runner import DefaultTaskRunner
from src.cli.stream import (
    DEFAULT_RENDERED_TYPES,
    EventFormatter,
    StreamingRenderer,
)

__all__ = [
    "CLIApp",
    "CLICommand",
    "COMMAND_ALIASES",
    "DefaultTaskRunner",
    "RunResult",
    "TaskRunner",
    "start_run",
    "finish_run",
    "CancelController",
    "CancelRequested",
    "EventFormatter",
    "StreamingRenderer",
    "DEFAULT_RENDERED_TYPES",
]
