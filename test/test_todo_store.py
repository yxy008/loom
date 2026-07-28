"""待办项存储（TodoStore）测试用例。

覆盖 src/tools/todo_store.py 的主要功能：
- TodoStore 单例：get_instance 返回同一实例
- write：用新列表替换；ID 自动生成（todo-001, todo-002...）；
  activeForm 缺省用 content；非法 status / priority / 空 content 抛 ValueError
- list_todos：返回浅拷贝
- is_empty / get_summary：空列表返回"（无待办项）"；非空返回含统计与分组
- clear：清空后 is_empty 为 True

注意：TodoStore 为全局单例，每个测试前调用 clear() 避免污染。
"""

from __future__ import annotations

import pytest

from src.tools.todo_store import TodoStore, TodoItem


@pytest.fixture(autouse=True)
def _clear_singleton() -> None:
    """每个测试前清空 TodoStore 单例，避免跨测试污染。"""
    TodoStore.get_instance().clear()


# ============================================================
# 单例测试
# ============================================================


def test_get_instance_returns_same_instance() -> None:
    """get_instance 应返回全局唯一实例。"""
    a = TodoStore.get_instance()
    b = TodoStore.get_instance()

    assert a is b


def test_get_instance_not_none() -> None:
    """get_instance 应返回非 None 实例。"""
    instance = TodoStore.get_instance()

    assert instance is not None


# ============================================================
# write 测试
# ============================================================


def test_write_replaces_all_todos() -> None:
    """write 应用新列表替换所有待办项。"""
    store = TodoStore.get_instance()
    store.write(
        [
            {"content": "任务A", "status": "pending", "priority": "high"},
        ]
    )
    assert len(store.list_todos()) == 1

    # 再次 write 应替换而非追加
    store.write(
        [
            {"content": "任务B", "status": "pending", "priority": "low"},
            {"content": "任务C", "status": "pending", "priority": "low"},
        ]
    )
    todos = store.list_todos()
    assert len(todos) == 2
    assert todos[0].content == "任务B"
    assert todos[1].content == "任务C"


def test_write_generates_sequential_ids() -> None:
    """write 应自动生成从 todo-001 开始的连续 ID。"""
    store = TodoStore.get_instance()
    items = store.write(
        [
            {"content": "任务1", "status": "pending", "priority": "high"},
            {"content": "任务2", "status": "pending", "priority": "medium"},
            {"content": "任务3", "status": "pending", "priority": "low"},
        ]
    )

    assert items[0].id == "todo-001"
    assert items[1].id == "todo-002"
    assert items[2].id == "todo-003"


def test_write_resets_ids_on_replace() -> None:
    """再次 write 后 ID 应从 todo-001 重新开始编号。"""
    store = TodoStore.get_instance()
    store.write(
        [
            {"content": "旧任务", "status": "completed", "priority": "high"},
            {"content": "旧任务2", "status": "completed", "priority": "high"},
        ]
    )

    items = store.write(
        [{"content": "新任务", "status": "pending", "priority": "low"}]
    )

    assert items[0].id == "todo-001"


def test_write_active_form_defaults_to_content() -> None:
    """activeForm 缺省时应使用 content 作为兜底。"""
    store = TodoStore.get_instance()
    items = store.write(
        [{"content": "实现功能", "status": "in_progress", "priority": "high"}]
    )

    assert items[0].activeForm == "实现功能"


def test_write_uses_explicit_active_form() -> None:
    """提供 activeForm 时应使用显式值。"""
    store = TodoStore.get_instance()
    items = store.write(
        [
            {
                "content": "实现功能",
                "status": "in_progress",
                "priority": "high",
                "activeForm": "正在编写代码",
            }
        ]
    )

    assert items[0].activeForm == "正在编写代码"


def test_write_invalid_status_raises() -> None:
    """非法 status 应抛 ValueError。"""
    store = TodoStore.get_instance()
    with pytest.raises(ValueError, match="status"):
        store.write(
            [
                {
                    "content": "任务",
                    "status": "invalid_status",
                    "priority": "high",
                }
            ]
        )


def test_write_invalid_priority_raises() -> None:
    """非法 priority 应抛 ValueError。"""
    store = TodoStore.get_instance()
    with pytest.raises(ValueError, match="priority"):
        store.write(
            [
                {
                    "content": "任务",
                    "status": "pending",
                    "priority": "urgent",
                }
            ]
        )


def test_write_empty_content_raises() -> None:
    """空 content 应抛 ValueError。"""
    store = TodoStore.get_instance()
    with pytest.raises(ValueError, match="content"):
        store.write(
            [
                {
                    "content": "   ",
                    "status": "pending",
                    "priority": "high",
                }
            ]
        )


def test_write_empty_list_clears_store() -> None:
    """空列表 write 应清空存储。"""
    store = TodoStore.get_instance()
    store.write(
        [{"content": "任务", "status": "pending", "priority": "high"}]
    )
    assert not store.is_empty()

    store.write([])

    assert store.is_empty()
    assert store.list_todos() == []


def test_write_returns_list_of_todo_items() -> None:
    """write 应返回 TodoItem 列表。"""
    store = TodoStore.get_instance()
    items = store.write(
        [{"content": "任务", "status": "pending", "priority": "high"}]
    )

    assert len(items) == 1
    assert isinstance(items[0], TodoItem)


# ============================================================
# list_todos 测试
# ============================================================


def test_list_todos_returns_copy() -> None:
    """list_todos 应返回浅拷贝，修改返回值不影响内部状态。"""
    store = TodoStore.get_instance()
    store.write(
        [{"content": "任务", "status": "pending", "priority": "high"}]
    )

    todos = store.list_todos()
    todos.clear()

    # 内部状态不受影响
    assert len(store.list_todos()) == 1


def test_list_todos_empty_returns_empty_list() -> None:
    """空存储时 list_todos 应返回空列表。"""
    store = TodoStore.get_instance()

    assert store.list_todos() == []


# ============================================================
# is_empty 测试
# ============================================================


def test_is_empty_true_when_no_todos() -> None:
    """无待办时 is_empty 应返回 True。"""
    store = TodoStore.get_instance()

    assert store.is_empty() is True


def test_is_empty_false_after_write() -> None:
    """写入待办后 is_empty 应返回 False。"""
    store = TodoStore.get_instance()
    store.write(
        [{"content": "任务", "status": "pending", "priority": "high"}]
    )

    assert store.is_empty() is False


# ============================================================
# get_summary 测试
# ============================================================


def test_get_summary_empty_returns_placeholder() -> None:
    """空列表时 get_summary 应返回"（无待办项）"。"""
    store = TodoStore.get_instance()

    assert store.get_summary() == "（无待办项）"


def test_get_summary_contains_count_and_stats() -> None:
    """非空时 get_summary 应含总数与完成/进行中/待办统计。"""
    store = TodoStore.get_instance()
    store.write(
        [
            {"content": "任务A", "status": "completed", "priority": "high"},
            {"content": "任务B", "status": "in_progress", "priority": "medium"},
            {"content": "任务C", "status": "pending", "priority": "low"},
        ]
    )

    summary = store.get_summary()

    assert "共 3 个待办项" in summary
    assert "1 完成" in summary
    assert "1 进行中" in summary
    assert "1 待办" in summary


def test_get_summary_groups_by_status() -> None:
    """get_summary 应按状态分组输出。"""
    store = TodoStore.get_instance()
    store.write(
        [
            {"content": "进行中任务", "status": "in_progress", "priority": "high"},
            {"content": "待办任务", "status": "pending", "priority": "low"},
            {"content": "已完成任务", "status": "completed", "priority": "medium"},
        ]
    )

    summary = store.get_summary()

    assert "[进行中]" in summary
    assert "进行中任务" in summary
    assert "[待办]" in summary
    assert "待办任务" in summary
    assert "[已完成]" in summary
    assert "已完成任务" in summary


def test_get_summary_includes_priority_and_active_form() -> None:
    """get_summary 应包含优先级与 activeForm。"""
    store = TodoStore.get_instance()
    store.write(
        [
            {
                "content": "实现功能",
                "status": "in_progress",
                "priority": "high",
                "activeForm": "正在编码",
            }
        ]
    )

    summary = store.get_summary()

    assert "(high)" in summary
    assert "实现功能" in summary
    assert "正在编码" in summary


# ============================================================
# clear 测试
# ============================================================


def test_clear_empties_store() -> None:
    """clear 后 is_empty 应为 True。"""
    store = TodoStore.get_instance()
    store.write(
        [
            {"content": "任务A", "status": "pending", "priority": "high"},
            {"content": "任务B", "status": "pending", "priority": "low"},
        ]
    )
    assert not store.is_empty()

    store.clear()

    assert store.is_empty()
    assert store.list_todos() == []


def test_clear_resets_id_counter() -> None:
    """clear 后 ID 计数器应重置，下次 write 从 todo-001 开始。"""
    store = TodoStore.get_instance()
    store.write(
        [
            {"content": "任务A", "status": "pending", "priority": "high"},
            {"content": "任务B", "status": "pending", "priority": "low"},
        ]
    )
    store.clear()

    items = store.write(
        [{"content": "新任务", "status": "pending", "priority": "high"}]
    )

    assert items[0].id == "todo-001"
