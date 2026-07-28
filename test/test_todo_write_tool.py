"""TodoWrite 工具测试用例。

覆盖 src/tools/todo_write.py 的主要功能：
- TodoWriteTool.name / risk_level
- validate_args：缺 todos 抛异常；todos 非数组抛异常；空数组抛异常；
  每项需含非空 content 与合法 status / priority
- execute：成功写入返回 ToolResult.success_result，output 含待办摘要

注意：TodoStore 为全局单例，每个测试前 clear() 避免污染。
"""

from __future__ import annotations

import pytest

from src.tools.base import ParameterValidationError, RiskLevel, ToolResult
from src.tools.todo_store import TodoStore
from src.tools.todo_write import TodoWriteTool


@pytest.fixture(autouse=True)
def _clear_singleton() -> None:
    """每个测试前清空 TodoStore 单例。"""
    TodoStore.get_instance().clear()


# ============================================================
# 基本属性测试
# ============================================================


def test_tool_name_is_todo_write() -> None:
    """工具名应为 todo_write。"""
    assert TodoWriteTool.name == "todo_write"


def test_tool_risk_level_is_reversible() -> None:
    """风险等级应为 REVERSIBLE。"""
    assert TodoWriteTool.risk_level == RiskLevel.REVERSIBLE


# ============================================================
# validate_args 测试
# ============================================================


def test_validate_args_passes_with_valid_todos() -> None:
    """合法的 todos 数组应通过校验。"""
    tool = TodoWriteTool()
    tool.validate_args(
        {
            "todos": [
                {
                    "content": "实现功能",
                    "status": "pending",
                    "priority": "high",
                }
            ]
        }
    )


def test_validate_args_fails_when_todos_missing() -> None:
    """缺少 todos 应抛 ParameterValidationError。"""
    tool = TodoWriteTool()
    with pytest.raises(ParameterValidationError):
        tool.validate_args({})


def test_validate_args_fails_when_todos_not_array() -> None:
    """todos 非数组应抛 ParameterValidationError（基类类型校验先拦截）。"""
    tool = TodoWriteTool()
    with pytest.raises(ParameterValidationError, match="todos"):
        tool.validate_args({"todos": "不是数组"})


def test_validate_args_fails_when_todos_empty() -> None:
    """空数组应抛 ParameterValidationError（源码要求至少一个待办项）。"""
    tool = TodoWriteTool()
    with pytest.raises(ParameterValidationError, match="不能为空数组"):
        tool.validate_args({"todos": []})


def test_validate_args_fails_when_item_not_dict() -> None:
    """待办项非对象应抛 ParameterValidationError。"""
    tool = TodoWriteTool()
    with pytest.raises(ParameterValidationError, match="必须为对象"):
        tool.validate_args({"todos": ["不是对象"]})


def test_validate_args_fails_when_content_empty() -> None:
    """content 为空应抛 ParameterValidationError。"""
    tool = TodoWriteTool()
    with pytest.raises(ParameterValidationError, match="content"):
        tool.validate_args(
            {
                "todos": [
                    {
                        "content": "  ",
                        "status": "pending",
                        "priority": "high",
                    }
                ]
            }
        )


def test_validate_args_fails_when_status_invalid() -> None:
    """非法 status 应抛 ParameterValidationError。"""
    tool = TodoWriteTool()
    with pytest.raises(ParameterValidationError, match="status"):
        tool.validate_args(
            {
                "todos": [
                    {
                        "content": "任务",
                        "status": "invalid",
                        "priority": "high",
                    }
                ]
            }
        )


def test_validate_args_fails_when_priority_invalid() -> None:
    """非法 priority 应抛 ParameterValidationError。"""
    tool = TodoWriteTool()
    with pytest.raises(ParameterValidationError, match="priority"):
        tool.validate_args(
            {
                "todos": [
                    {
                        "content": "任务",
                        "status": "pending",
                        "priority": "urgent",
                    }
                ]
            }
        )


def test_validate_args_accepts_optional_active_form() -> None:
    """提供 activeForm 时应通过校验。"""
    tool = TodoWriteTool()
    tool.validate_args(
        {
            "todos": [
                {
                    "content": "任务",
                    "status": "in_progress",
                    "priority": "high",
                    "activeForm": "正在执行",
                }
            ]
        }
    )


# ============================================================
# execute 测试
# ============================================================


@pytest.mark.asyncio
async def test_execute_success_returns_summary() -> None:
    """成功写入应返回 success_result，output 含待办摘要。"""
    tool = TodoWriteTool()
    result = await tool.execute(
        {
            "todos": [
                {
                    "content": "实现登录功能",
                    "status": "in_progress",
                    "priority": "high",
                }
            ]
        }
    )

    assert result.success is True
    assert isinstance(result, ToolResult)
    assert "实现登录功能" in result.output
    assert result.metadata.get("todo_count") == 1


@pytest.mark.asyncio
async def test_execute_writes_to_store() -> None:
    """execute 应将待办写入 TodoStore。"""
    tool = TodoWriteTool()
    store = TodoStore.get_instance()
    assert store.is_empty()

    await tool.execute(
        {
            "todos": [
                {
                    "content": "任务A",
                    "status": "pending",
                    "priority": "high",
                }
            ]
        }
    )

    assert not store.is_empty()
    todos = store.list_todos()
    assert len(todos) == 1
    assert todos[0].content == "任务A"


@pytest.mark.asyncio
async def test_execute_replaces_existing_todos() -> None:
    """execute 应替换已有待办而非追加。"""
    tool = TodoWriteTool()
    store = TodoStore.get_instance()
    store.write(
        [{"content": "旧任务", "status": "completed", "priority": "low"}]
    )

    await tool.execute(
        {
            "todos": [
                {
                    "content": "新任务",
                    "status": "pending",
                    "priority": "high",
                }
            ]
        }
    )

    todos = store.list_todos()
    assert len(todos) == 1
    assert todos[0].content == "新任务"


@pytest.mark.asyncio
async def test_execute_multiple_todos() -> None:
    """写入多个待办时摘要应包含所有项。"""
    tool = TodoWriteTool()
    result = await tool.execute(
        {
            "todos": [
                {"content": "任务A", "status": "completed", "priority": "high"},
                {"content": "任务B", "status": "in_progress", "priority": "medium"},
                {"content": "任务C", "status": "pending", "priority": "low"},
            ]
        }
    )

    assert result.success is True
    assert result.metadata.get("todo_count") == 3
    assert "共 3 个待办项" in result.output
