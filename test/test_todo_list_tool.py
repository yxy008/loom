"""TodoList 工具测试用例。

覆盖 src/tools/todo_list.py 的主要功能：
- TodoListTool.name / risk_level
- execute：返回当前待办摘要；空列表返回"（无待办项）"
- 风险等级 READONLY

注意：TodoStore 为全局单例，每个测试前 clear() 避免污染。
"""

from __future__ import annotations

import pytest

from src.tools.base import RiskLevel, ToolResult
from src.tools.todo_list import TodoListTool
from src.tools.todo_store import TodoStore
from src.tools.todo_write import TodoWriteTool


@pytest.fixture(autouse=True)
def _clear_singleton() -> None:
    """每个测试前清空 TodoStore 单例。"""
    TodoStore.get_instance().clear()


# ============================================================
# 基本属性测试
# ============================================================


def test_tool_name_is_todo_list() -> None:
    """工具名应为 todo_list。"""
    assert TodoListTool.name == "todo_list"


def test_tool_risk_level_is_readonly() -> None:
    """风险等级应为 READONLY。"""
    assert TodoListTool.risk_level == RiskLevel.READONLY


def test_tool_parameters_schema_empty() -> None:
    """TodoListTool 无参数。"""
    assert TodoListTool.parameters_schema == {}


# ============================================================
# execute 测试
# ============================================================


@pytest.mark.asyncio
async def test_execute_empty_returns_placeholder() -> None:
    """空列表时 execute 应返回"（无待办项）"。"""
    tool = TodoListTool()
    result = await tool.execute({})

    assert result.success is True
    assert isinstance(result, ToolResult)
    assert result.output == "（无待办项）"
    assert result.metadata.get("todo_count") == 0


@pytest.mark.asyncio
async def test_execute_returns_summary_when_has_todos() -> None:
    """有待办时 execute 应返回含统计的摘要。"""
    store = TodoStore.get_instance()
    store.write(
        [
            {"content": "任务A", "status": "completed", "priority": "high"},
            {"content": "任务B", "status": "in_progress", "priority": "medium"},
        ]
    )

    tool = TodoListTool()
    result = await tool.execute({})

    assert result.success is True
    assert "共 2 个待办项" in result.output
    assert "任务A" in result.output
    assert "任务B" in result.output
    assert result.metadata.get("todo_count") == 2


@pytest.mark.asyncio
async def test_execute_does_not_modify_store() -> None:
    """execute 不应修改 TodoStore 状态。"""
    store = TodoStore.get_instance()
    store.write(
        [{"content": "任务", "status": "pending", "priority": "high"}]
    )

    tool = TodoListTool()
    await tool.execute({})

    # 状态不变
    todos = store.list_todos()
    assert len(todos) == 1
    assert todos[0].content == "任务"


@pytest.mark.asyncio
async def test_execute_shares_store_with_write_tool() -> None:
    """TodoListTool 应与 TodoWriteTool 共用同一份 TodoStore。"""
    write_tool = TodoWriteTool()
    await write_tool.execute(
        {
            "todos": [
                {
                    "content": "共享任务",
                    "status": "pending",
                    "priority": "high",
                }
            ]
        }
    )

    list_tool = TodoListTool()
    result = await list_tool.execute({})

    assert "共享任务" in result.output
