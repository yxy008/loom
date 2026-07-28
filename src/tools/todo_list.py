"""TodoList 工具：查看当前待办清单。

对标 Claude Code 的查询能力：让模型随时回看当前任务清单与完成进度。
不修改任何状态，仅返回 TodoStore 的摘要文本。

设计依据：
- 风险等级 READONLY：仅读取待办列表，无副作用
- 复用 TodoStore.get_summary：保证查询输出与 decider 注入的 prompt 内容一致
"""

from __future__ import annotations

from typing import Any

from src.tools.base import RiskLevel, ToolBase, ToolResult
from src.tools.todo_store import TodoStore


class TodoListTool(ToolBase):
    """TodoList 工具：查看当前待办清单及完成进度。

    风险等级：READONLY。

    参数：无（直接返回当前 TodoStore 的摘要）。
    """

    name = "todo_list"
    description = "查看当前任务待办清单及完成进度。"
    parameters_schema: dict[str, dict[str, Any]] = {}
    risk_level = RiskLevel.READONLY

    def __init__(self, store: TodoStore | None = None) -> None:
        """初始化工具。

        Args:
            store: 自定义 TodoStore 实例。None 时使用全局单例，
                保证与 TodoWriteTool / decider 注入共用同一份列表。
        """
        self._store = store if store is not None else TodoStore.get_instance()

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """返回当前待办清单摘要。

        Args:
            args: 无参数（保留以匹配 ToolBase 接口）。

        Returns:
            ToolResult，output 为 TodoStore.get_summary 的输出。
        """
        summary = self._store.get_summary()
        return ToolResult.success_result(
            summary,
            todo_count=len(self._store.list_todos()),
        )
