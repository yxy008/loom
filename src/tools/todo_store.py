"""待办项存储（TodoStore）。

对标 Claude Code 的 TodoWrite 工具底层存储：让模型能自己管理任务清单。
- 全局单例，跨工具实例共享同一份待办列表
- write 用新列表替换所有待办项（语义同 Claude Code TodoWrite）
- get_summary 返回摘要文本，供 decider 注入 prompt 与工具输出复用

设计依据：
- 任务状态不靠模型自述：status 由模型通过工具调用显式更新，存储由代码管理
- ID 由存储生成：模型只提供 content / status / priority / activeForm，避免冲突
- 非法取值在 write 时抛 ValueError，由上层工具捕获转为 ToolError
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


# 合法的 status 取值
VALID_STATUSES: frozenset[str] = frozenset({"pending", "in_progress", "completed"})

# 合法的 priority 取值
VALID_PRIORITIES: frozenset[str] = frozenset({"high", "medium", "low"})


@dataclass
class TodoItem:
    """单个待办项。

    属性说明：
    - id: 唯一 ID（如 "todo-001"），由 TodoStore 生成
    - content: 任务内容描述
    - status: 状态（pending / in_progress / completed）
    - priority: 优先级（high / medium / low）
    - activeForm: 当前正在执行的具体动作描述，用于 in_progress 项的动态展示
    """

    id: str
    content: str
    status: str
    priority: str
    activeForm: str = ""


class TodoStore:
    """全局待办存储，单例模式。

    通过 get_instance() 获取全局唯一实例，保证 TodoWriteTool / TodoListTool
    以及 decider 注入用的是同一份待办列表。

    设计原则：
    - write 用新列表整体替换：与 Claude Code 语义一致，避免增量更新冲突
    - ID 由存储生成：模型只提供内容字段，ID 由内部计数器分配
    - 非法 status / priority 在 write 时抛 ValueError，由上层工具转为 ToolError
    """

    _instance: "TodoStore | None" = None

    def __init__(self) -> None:
        """初始化空存储。"""
        self._todos: list[TodoItem] = []
        self._next_id: int = 1

    # ------------------------------------------------------------
    # 单例访问
    # ------------------------------------------------------------

    @classmethod
    def get_instance(cls) -> "TodoStore":
        """获取全局唯一实例。

        Returns:
            全局唯一的 TodoStore 实例。
        """
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ------------------------------------------------------------
    # 写操作
    # ------------------------------------------------------------

    def write(self, todos: list[dict[str, Any]]) -> list[TodoItem]:
        """用新列表替换所有待办项。

        Args:
            todos: 待办项 dict 列表，每项需含 content / status / priority，
                activeForm 可选（缺省时用 content 兜底）。

        Returns:
            替换后的 TodoItem 列表（带生成的 ID）。

        Raises:
            ValueError: 当某项的 status 或 priority 取值非法，或 content 为空时。
        """
        new_items: list[TodoItem] = []
        # 替换后 ID 从 1 开始连续编号
        next_id = 1
        for raw in todos:
            content = str(raw.get("content", "")).strip()
            status = str(raw.get("status", "")).strip()
            priority = str(raw.get("priority", "")).strip()
            # activeForm 缺省时用 content 兜底，保证展示字段非空
            active_form = str(raw.get("activeForm") or content).strip()

            if not content:
                raise ValueError("待办项 content 不能为空")
            if status not in VALID_STATUSES:
                raise ValueError(
                    f"待办项 status 必须为 {sorted(VALID_STATUSES)} 之一，"
                    f"得到 {status!r}"
                )
            if priority not in VALID_PRIORITIES:
                raise ValueError(
                    f"待办项 priority 必须为 {sorted(VALID_PRIORITIES)} 之一，"
                    f"得到 {priority!r}"
                )

            new_items.append(
                TodoItem(
                    id=f"todo-{next_id:03d}",
                    content=content,
                    status=status,
                    priority=priority,
                    activeForm=active_form,
                )
            )
            next_id += 1

        self._todos = new_items
        self._next_id = next_id
        return list(self._todos)

    # ------------------------------------------------------------
    # 读操作
    # ------------------------------------------------------------

    def list_todos(self) -> list[TodoItem]:
        """返回当前待办列表（浅拷贝，避免外部修改内部状态）。

        Returns:
            TodoItem 列表。
        """
        return list(self._todos)

    def is_empty(self) -> bool:
        """返回待办列表是否为空。"""
        return len(self._todos) == 0

    def get_summary(self) -> str:
        """返回待办摘要文本（用于注入 prompt 与工具输出）。

        输出格式：
            共 N 个待办项：X 完成，Y 进行中，Z 待办。
            [进行中]
              - (priority) content -> activeForm
            [待办]
              ...
            [已完成]
              ...

        Returns:
            摘要字符串。空列表时返回 "（无待办项）"。
        """
        if not self._todos:
            return "（无待办项）"

        counts = {"completed": 0, "in_progress": 0, "pending": 0}
        for item in self._todos:
            counts[item.status] = counts.get(item.status, 0) + 1

        lines: list[str] = [
            f"共 {len(self._todos)} 个待办项："
            f"{counts['completed']} 完成，"
            f"{counts['in_progress']} 进行中，"
            f"{counts['pending']} 待办。"
        ]
        # 按状态分组输出：进行中优先，其次待办，最后完成
        order = ["in_progress", "pending", "completed"]
        status_label = {
            "in_progress": "进行中",
            "pending": "待办",
            "completed": "已完成",
        }
        for status in order:
            items = [it for it in self._todos if it.status == status]
            if not items:
                continue
            lines.append(f"\n[{status_label[status]}]")
            for it in items:
                active = f" -> {it.activeForm}" if it.activeForm else ""
                lines.append(f"  - ({it.priority}) {it.content}{active}")

        return "\n".join(lines)

    # ------------------------------------------------------------
    # 清空
    # ------------------------------------------------------------

    def clear(self) -> None:
        """清空待办列表。"""
        self._todos = []
        self._next_id = 1
