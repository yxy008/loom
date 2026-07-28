"""TodoWrite 工具：让模型管理任务清单。

对标 Claude Code 的 TodoWrite：用新列表替换当前所有待办项。
长任务必须先用此工具规划步骤，每完成一步就更新状态。

设计依据：
- 抽取靠模型，治理靠代码：模型提供待办内容，参数校验与 ID 生成由代码执行
- 风险等级 REVERSIBLE：仅修改内存中的待办状态，可再次调用恢复
- 不向上抛异常：参数非法或写入失败时返回失败的 ToolResult
"""

from __future__ import annotations

from typing import Any

from src.tools.base import (
    ParameterValidationError,
    RiskLevel,
    ToolBase,
    ToolResult,
)
from src.tools.todo_store import (
    VALID_PRIORITIES,
    VALID_STATUSES,
    TodoStore,
)


class TodoWriteTool(ToolBase):
    """TodoWrite 工具：让模型管理任务清单。

    用新列表替换当前所有待办项（语义同 Claude Code TodoWrite）。
    风险等级：REVERSIBLE（仅修改内存中的待办状态，可再次调用恢复）。

    参数：
    - todos: 待办项数组，每项含 content / status / priority / activeForm
      status 取值：pending / in_progress / completed
      priority 取值：high / medium / low
    """

    name = "todo_write"
    description = (
        "管理任务待办清单。用新列表替换当前所有待办项。"
        "长任务必须先用此工具规划步骤，每完成一步就更新状态。"
    )
    parameters_schema = {
        "todos": {
            "type": "array",
            "description": (
                "待办项列表，每项需含 content / status / priority / activeForm。"
                "status 取值：pending / in_progress / completed；"
                "priority 取值：high / medium / low。"
            ),
            "required": True,
        }
    }
    risk_level = RiskLevel.REVERSIBLE

    def __init__(self, store: TodoStore | None = None) -> None:
        """初始化工具。

        Args:
            store: 自定义 TodoStore 实例。None 时使用全局单例，
                保证与 TodoListTool / decider 注入共用同一份列表。
        """
        self._store = store if store is not None else TodoStore.get_instance()

    def validate_args(self, args: dict[str, Any]) -> None:
        """校验 todos 数组与每项字段。

        在基类 type / required 校验之上，追加对数组每项的深度校验：
        - 每项必须为 dict，含非空 content
        - status 必须为 pending / in_progress / completed
        - priority 必须为 high / medium / low

        Args:
            args: 待校验的参数 dict。

        Raises:
            ParameterValidationError: 参数不合法时。
        """
        # 先调用基类校验 type / required
        super().validate_args(args)

        todos = args.get("todos")
        if not isinstance(todos, list):
            raise ParameterValidationError("参数 'todos' 必须为数组")
        if len(todos) == 0:
            raise ParameterValidationError(
                "参数 'todos' 不能为空数组（至少需要一个待办项）"
            )

        for index, item in enumerate(todos):
            if not isinstance(item, dict):
                raise ParameterValidationError(
                    f"待办项第 {index + 1} 项必须为对象，"
                    f"得到 {type(item).__name__}"
                )
            content = str(item.get("content", "")).strip()
            if not content:
                raise ParameterValidationError(
                    f"待办项第 {index + 1} 项 content 不能为空"
                )
            status = str(item.get("status", "")).strip()
            if status not in VALID_STATUSES:
                raise ParameterValidationError(
                    f"待办项第 {index + 1} 项 status 必须为 "
                    f"{sorted(VALID_STATUSES)} 之一，得到 {status!r}"
                )
            priority = str(item.get("priority", "")).strip()
            if priority not in VALID_PRIORITIES:
                raise ParameterValidationError(
                    f"待办项第 {index + 1} 项 priority 必须为 "
                    f"{sorted(VALID_PRIORITIES)} 之一，得到 {priority!r}"
                )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """用新列表替换所有待办项。

        Args:
            args: 含 todos 数组的参数 dict（已通过 validate_args 校验）。

        Returns:
            ToolResult，output 为更新后的待办摘要文本。
            写入失败时返回 failure_result。
        """
        todos: list[dict[str, Any]] = args["todos"]
        try:
            self._store.write(todos)
        except ValueError as error:
            # validate_args 已拦截大部分非法情况，此处兜底
            return ToolResult.failure_result(
                f"更新待办清单失败：{error}",
                exit_code=1,
                retry_kind="deterministic",
            )

        summary = self._store.get_summary()
        return ToolResult.success_result(
            summary,
            todo_count=len(self._store.list_todos()),
        )
