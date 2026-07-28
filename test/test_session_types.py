"""Session 数据结构测试用例。

覆盖 src/session/types.py 的主要功能：
- SessionStatus 枚举
- SessionMeta 默认值与序列化
- HistoryEntry 序列化
- SessionHistory add_entry
- Session create 工厂方法
- Session 序列化与反序列化
- Session.record_event
- Session.is_active / is_terminated
"""

from __future__ import annotations

import pytest

from src.session.types import (
    HistoryEntry,
    Session,
    SessionHistory,
    SessionMeta,
    SessionStatus,
)


# ============================================================
# SessionStatus 测试
# ============================================================


def test_session_status_values() -> None:
    """SessionStatus 应有四个状态。"""
    assert SessionStatus.ACTIVE.value == "active"
    assert SessionStatus.PAUSED.value == "paused"
    assert SessionStatus.COMPLETED.value == "completed"
    assert SessionStatus.TERMINATED.value == "terminated"


# ============================================================
# SessionMeta 测试
# ============================================================


def test_session_meta_defaults() -> None:
    """SessionMeta 默认 run_id 应等于 session_id，created_at 应非空。"""
    meta = SessionMeta(session_id="s-001")
    assert meta.run_id == "s-001"
    assert meta.created_at != ""
    assert meta.project_id == ""
    assert meta.parent_session_id is None
    assert meta.contract_id is None


def test_session_meta_custom_values() -> None:
    """SessionMeta 应支持自定义所有字段。"""
    meta = SessionMeta(
        session_id="s-001",
        run_id="r-001",
        project_id="proj",
        created_at="2026-01-01T00:00:00",
        parent_session_id="s-000",
        contract_id="c-001",
    )
    assert meta.run_id == "r-001"
    assert meta.project_id == "proj"
    assert meta.parent_session_id == "s-000"
    assert meta.contract_id == "c-001"


def test_session_meta_roundtrip() -> None:
    """SessionMeta 应支持 to_dict / from_dict 往返。"""
    original = SessionMeta(
        session_id="s-001",
        project_id="proj",
        contract_id="c-001",
        parent_session_id="s-000",
    )
    restored = SessionMeta.from_dict(original.to_dict())
    assert restored.session_id == "s-001"
    assert restored.project_id == "proj"
    assert restored.contract_id == "c-001"
    assert restored.parent_session_id == "s-000"


# ============================================================
# HistoryEntry 测试
# ============================================================


def test_history_entry_to_dict() -> None:
    """HistoryEntry.to_dict 应包含所有字段。"""
    entry = HistoryEntry(
        timestamp="2026-01-01T00:00:00",
        event_type="step",
        description="执行了工具调用",
        metadata={"tool": "shell"},
    )
    data = entry.to_dict()
    assert data["timestamp"] == "2026-01-01T00:00:00"
    assert data["event_type"] == "step"
    assert data["description"] == "执行了工具调用"
    assert data["metadata"]["tool"] == "shell"


def test_history_entry_roundtrip() -> None:
    """HistoryEntry 应支持往返。"""
    original = HistoryEntry(
        timestamp="2026-01-01",
        event_type="decision",
        description="决定重试",
        metadata={"reason": "timeout"},
    )
    restored = HistoryEntry.from_dict(original.to_dict())
    assert restored.timestamp == original.timestamp
    assert restored.event_type == original.event_type
    assert restored.metadata == original.metadata


# ============================================================
# SessionHistory 测试
# ============================================================


def test_session_history_add_entry() -> None:
    """add_entry 应添加条目并返回。"""
    history = SessionHistory()
    entry = history.add_entry("step", "执行了第一步")

    assert len(history) == 1
    assert entry.event_type == "step"
    assert entry.description == "执行了第一步"
    assert entry.timestamp != ""


def test_session_history_add_entry_with_metadata() -> None:
    """add_entry 应支持 metadata。"""
    history = SessionHistory()
    history.add_entry("error", "工具失败", metadata={"tool": "shell", "code": 1})

    entry = history.entries[0]
    assert entry.metadata["tool"] == "shell"
    assert entry.metadata["code"] == 1


def test_session_history_roundtrip() -> None:
    """SessionHistory 应支持往返。"""
    original = SessionHistory()
    original.add_entry("step", "第一步")
    original.add_entry("step", "第二步")

    restored = SessionHistory.from_dict(original.to_dict())
    assert len(restored) == 2
    assert restored.entries[0].description == "第一步"
    assert restored.entries[1].description == "第二步"


def test_session_history_len() -> None:
    """__len__ 应返回条目数。"""
    history = SessionHistory()
    assert len(history) == 0
    history.add_entry("step", "第一步")
    assert len(history) == 1


# ============================================================
# Session 测试
# ============================================================


def test_session_create_factory() -> None:
    """create 工厂方法应正确创建 Session。"""
    session = Session.create(
        session_id="s-001",
        project_id="proj",
        task_intent="实现 API",
        workspace_path="/workspace",
        contract_id="c-001",
    )
    assert session.session_id == "s-001"
    assert session.project_id == "proj"
    assert session.task_intent == "实现 API"
    assert session.workspace_path == "/workspace"
    assert session.status is SessionStatus.ACTIVE
    assert session.meta.contract_id == "c-001"


def test_session_defaults() -> None:
    """Session 默认状态应为 ACTIVE，历史为空。"""
    session = Session(meta=SessionMeta(session_id="s-001"))
    assert session.status is SessionStatus.ACTIVE
    assert len(session.history) == 0
    assert session.task_intent == ""
    assert session.workspace_path == ""


def test_session_is_active() -> None:
    """ACTIVE 状态时 is_active 应为 True。"""
    session = Session(meta=SessionMeta(session_id="s-001"))
    assert session.is_active() is True
    assert session.is_terminated() is False


def test_session_is_terminated() -> None:
    """COMPLETED 与 TERMINATED 时 is_terminated 应为 True。"""
    session = Session(
        meta=SessionMeta(session_id="s-001"),
        status=SessionStatus.COMPLETED,
    )
    assert session.is_terminated() is True
    assert session.is_active() is False

    session2 = Session(
        meta=SessionMeta(session_id="s-002"),
        status=SessionStatus.TERMINATED,
    )
    assert session2.is_terminated() is True


def test_session_record_event() -> None:
    """record_event 应添加历史条目。"""
    session = Session(meta=SessionMeta(session_id="s-001"))
    session.record_event("step", "执行了工具调用", metadata={"tool": "shell"})

    assert len(session.history) == 1
    assert session.history.entries[0].event_type == "step"
    assert session.history.entries[0].metadata["tool"] == "shell"


def test_session_roundtrip() -> None:
    """Session 应支持 to_dict / from_dict 往返。"""
    original = Session.create(
        session_id="s-001",
        project_id="proj",
        task_intent="测试任务",
        workspace_path="/workspace",
    )
    original.record_event("step", "第一步")
    original.record_event("step", "第二步")

    restored = Session.from_dict(original.to_dict())
    assert restored.session_id == "s-001"
    assert restored.project_id == "proj"
    assert restored.task_intent == "测试任务"
    assert restored.workspace_path == "/workspace"
    assert restored.status is SessionStatus.ACTIVE
    assert len(restored.history) == 2


def test_session_roundtrip_with_terminated_status() -> None:
    """Session 往复应保留 COMPLETED 状态。"""
    original = Session(
        meta=SessionMeta(session_id="s-001"),
        status=SessionStatus.COMPLETED,
    )
    restored = Session.from_dict(original.to_dict())
    assert restored.status is SessionStatus.COMPLETED


def test_session_properties() -> None:
    """session_id / run_id / project_id 属性应正确。"""
    session = Session(
        meta=SessionMeta(
            session_id="s-001",
            run_id="r-001",
            project_id="proj",
        )
    )
    assert session.session_id == "s-001"
    assert session.run_id == "r-001"
    assert session.project_id == "proj"


def test_session_with_parent() -> None:
    """Session 应支持父会话标识（子 Agent 协作）。"""
    session = Session.create(
        session_id="s-002",
        parent_session_id="s-001",
    )
    assert session.meta.parent_session_id == "s-001"
