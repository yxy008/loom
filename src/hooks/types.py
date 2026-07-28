"""Hooks 类型定义。

定义 Hook 事件类型与单个 Hook 的配置结构。

设计依据：
- Hook 事件类型用枚举约束，不允许模型或配置自由发挥
- HookConfig 只描述"在什么事件下匹配什么工具名后执行什么命令"
- matcher 支持 "*" 通配，表示对所有工具生效
- blocking 仅对 pre 类 hook 生效：返回拦截结果时跳过工具执行
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class HookEvent(Enum):
    """Hook 事件类型。

    事件触发时机：
    - PRE_TOOL_USE: 工具执行前（可拦截工具调用）
    - POST_TOOL_USE: 工具执行后
    - SESSION_START: 会话开始
    - SESSION_END: 会话结束
    - TASK_START: 任务开始
    - TASK_END: 任务结束
    """

    PRE_TOOL_USE = "pre_tool_use"
    POST_TOOL_USE = "post_tool_use"
    SESSION_START = "session_start"
    SESSION_END = "session_end"
    TASK_START = "task_start"
    TASK_END = "task_end"


@dataclass
class HookConfig:
    """单个 Hook 配置。

    属性说明：
    - event: 触发事件
    - matcher: 工具名匹配（如 "file_write" 或 "*" 表示所有工具）
    - command: 要执行的 shell 命令
    - blocking: 是否阻塞。pre hook 阻塞时返回拦截结果，跳过工具执行；
        post hook 的 blocking 字段无实际效果（工具已执行完毕）
    """

    event: HookEvent
    matcher: str
    command: str
    blocking: bool = True

    def matches(self, tool_name: str) -> bool:
        """判断此 Hook 是否匹配指定工具名。

        匹配规则：
        - matcher == "*"：匹配所有工具
        - 否则要求完全相等（区分大小写）

        Args:
            tool_name: 工具名。

        Returns:
            True 表示匹配。
        """
        if self.matcher == "*":
            return True
        return self.matcher == tool_name
