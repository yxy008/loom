"""WorkBaseline 与 BaselineManager 测试用例。

覆盖 src/session/baseline.py 的主要功能：
- WorkBaseline 序列化与恢复（to_dict / from_dict / restore_progress）
- BaselineManager:
  - save_baseline（保存基线、写入文件）
  - load_baseline（按 ID 加载、不存在返回 None）
  - load_latest_baseline（会话最近基线）
  - list_baselines（按 session_id 过滤、按时间戳降序）
  - restore_info（恢复信息：commit_hash / progress / task_intent / notes / workspace_path）
"""

from __future__ import annotations

import json
from pathlib import Path

from src.session.baseline import BaselineManager, WorkBaseline
from src.session.progress import Progress, ProgressStatus
from src.session.types import Session


# ============================================================
# 测试辅助
# ============================================================


def _make_session(
    session_id: str = "s-001",
    *,
    project_id: str = "p-001",
    task_intent: str = "实现 API",
    workspace_path: str = "/workspace",
) -> Session:
    """构造测试用 Session。"""
    return Session.create(
        session_id=session_id,
        project_id=project_id,
        task_intent=task_intent,
        workspace_path=workspace_path,
    )


def _make_progress_with_items(session_id: str = "s-001") -> Progress:
    """构造带两个项的 Progress，其中一项已完成。"""
    progress = Progress(session_id=session_id)
    progress.add_item("i-001", "实现 API")
    progress.add_item("i-002", "编写测试")
    progress.mark_completed("i-001", evidence="API 已实现")
    return progress


# ============================================================
# WorkBaseline 序列化测试
# ============================================================


def test_work_baseline_to_dict_contains_all_fields() -> None:
    """to_dict 应包含所有字段。"""
    progress = _make_progress_with_items()
    bl = WorkBaseline(
        baseline_id="bl-001",
        session_id="s-001",
        timestamp="2026-01-01T00:00:00",
        commit_hash="abc123",
        progress_state=progress.to_dict(),
        workspace_path="/workspace",
        task_intent="实现 API",
        notes="已完成 API 实现",
        metadata={"k": "v"},
    )

    data = bl.to_dict()
    assert data["baseline_id"] == "bl-001"
    assert data["session_id"] == "s-001"
    assert data["timestamp"] == "2026-01-01T00:00:00"
    assert data["commit_hash"] == "abc123"
    assert data["workspace_path"] == "/workspace"
    assert data["task_intent"] == "实现 API"
    assert data["notes"] == "已完成 API 实现"
    assert data["metadata"]["k"] == "v"
    assert "progress_state" in data


def test_work_baseline_from_dict_roundtrip() -> None:
    """WorkBaseline 应支持往返。"""
    progress = _make_progress_with_items()
    original = WorkBaseline(
        baseline_id="bl-001",
        session_id="s-001",
        timestamp="2026-01-01",
        commit_hash="abc123",
        progress_state=progress.to_dict(),
        workspace_path="/ws",
        task_intent="实现 API",
        notes="备注",
        metadata={"k": "v"},
    )

    restored = WorkBaseline.from_dict(original.to_dict())
    assert restored.baseline_id == "bl-001"
    assert restored.session_id == "s-001"
    assert restored.timestamp == "2026-01-01"
    assert restored.commit_hash == "abc123"
    assert restored.workspace_path == "/ws"
    assert restored.task_intent == "实现 API"
    assert restored.notes == "备注"
    assert restored.metadata["k"] == "v"
    assert len(restored.progress_state["items"]) == 2


def test_work_baseline_from_dict_missing_optional_fields() -> None:
    """from_dict 缺省可选字段应使用默认值。"""
    data = {
        "baseline_id": "bl-001",
        "session_id": "s-001",
        "timestamp": "2026-01-01",
        "commit_hash": "abc123",
    }
    bl = WorkBaseline.from_dict(data)
    assert bl.progress_state == {}
    assert bl.workspace_path == ""
    assert bl.task_intent == ""
    assert bl.notes == ""
    assert bl.metadata == {}


def test_work_baseline_restore_progress_empty_returns_none() -> None:
    """progress_state 为空时 restore_progress 应返回 None。"""
    bl = WorkBaseline(
        baseline_id="bl-001",
        session_id="s-001",
        timestamp="2026-01-01",
        commit_hash="abc123",
    )
    assert bl.restore_progress() is None


def test_work_baseline_restore_progress_with_state() -> None:
    """带 progress_state 时 restore_progress 应恢复 Progress。"""
    progress = _make_progress_with_items()
    bl = WorkBaseline(
        baseline_id="bl-001",
        session_id="s-001",
        timestamp="2026-01-01",
        commit_hash="abc123",
        progress_state=progress.to_dict(),
    )

    restored = bl.restore_progress()
    assert restored is not None
    assert restored.session_id == "s-001"
    assert len(restored) == 2
    assert restored.get_item("i-001").status is ProgressStatus.COMPLETED


# ============================================================
# BaselineManager: save / load
# ============================================================


def test_save_baseline_creates_file(tmp_path: Path) -> None:
    """save_baseline 应在 baselines 目录下创建 JSON 文件。"""
    manager = BaselineManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()

    bl = manager.save_baseline(
        session, progress, commit_hash="abc123", notes="备注",
    )

    assert bl.baseline_id.startswith("bl-")
    assert bl.session_id == "s-001"
    assert bl.commit_hash == "abc123"
    assert bl.notes == "备注"
    assert bl.task_intent == "实现 API"
    assert bl.workspace_path == "/workspace"
    file_path = tmp_path / "baselines" / f"{bl.baseline_id}.json"
    assert file_path.is_file()


def test_save_baseline_with_metadata(tmp_path: Path) -> None:
    """save_baseline 应保存 metadata。"""
    manager = BaselineManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()

    bl = manager.save_baseline(
        session, progress, commit_hash="abc123",
        metadata={"author": "tester"},
    )
    assert bl.metadata["author"] == "tester"


def test_load_baseline_returns_none_when_not_exist(tmp_path: Path) -> None:
    """加载不存在的基线应返回 None。"""
    manager = BaselineManager(base_dir=tmp_path)
    assert manager.load_baseline("bl-not-exist") is None


def test_load_baseline_returns_object(tmp_path: Path) -> None:
    """load_baseline 应返回 WorkBaseline 对象。"""
    manager = BaselineManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()
    bl = manager.save_baseline(
        session, progress, commit_hash="abc123", notes="备注",
    )

    loaded = manager.load_baseline(bl.baseline_id)
    assert loaded is not None
    assert loaded.baseline_id == bl.baseline_id
    assert loaded.commit_hash == "abc123"
    assert loaded.notes == "备注"


# ============================================================
# BaselineManager: list / latest
# ============================================================


def test_list_baselines_empty(tmp_path: Path) -> None:
    """无基线时 list_baselines 应返回空列表。"""
    manager = BaselineManager(base_dir=tmp_path)
    assert manager.list_baselines() == []


def test_list_baselines_all(tmp_path: Path) -> None:
    """list_baselines 不传 session_id 应返回全部。"""
    manager = BaselineManager(base_dir=tmp_path)
    s1 = _make_session("s-001")
    s2 = _make_session("s-002")
    progress = _make_progress_with_items()
    manager.save_baseline(s1, progress, commit_hash="h1")
    manager.save_baseline(s2, progress, commit_hash="h2")

    all_bls = manager.list_baselines()
    assert len(all_bls) == 2


def test_list_baselines_filter_by_session(tmp_path: Path) -> None:
    """list_baselines 按 session_id 过滤。"""
    manager = BaselineManager(base_dir=tmp_path)
    s1 = _make_session("s-001")
    s2 = _make_session("s-002")
    progress = _make_progress_with_items()
    manager.save_baseline(s1, progress, commit_hash="h1")
    manager.save_baseline(s2, progress, commit_hash="h2")
    manager.save_baseline(s1, progress, commit_hash="h3")

    s1_bls = manager.list_baselines(session_id="s-001")
    assert len(s1_bls) == 2
    for bl in s1_bls:
        assert bl.session_id == "s-001"


def test_list_baselines_sorted_desc_by_timestamp(tmp_path: Path) -> None:
    """list_baselines 应按时间戳降序排列。"""
    manager = BaselineManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()
    manager.save_baseline(session, progress, commit_hash="h1")
    manager.save_baseline(session, progress, commit_hash="h2")

    bls = manager.list_baselines()
    assert len(bls) == 2
    assert bls[0].timestamp >= bls[1].timestamp


def test_load_latest_baseline(tmp_path: Path) -> None:
    """load_latest_baseline 应返回会话最近基线。"""
    manager = BaselineManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()
    manager.save_baseline(session, progress, commit_hash="h1", notes="first")
    manager.save_baseline(session, progress, commit_hash="h2", notes="second")

    latest = manager.load_latest_baseline("s-001")
    assert latest is not None
    assert latest.commit_hash == "h2"
    assert latest.notes == "second"


def test_load_latest_baseline_none(tmp_path: Path) -> None:
    """无基线时 load_latest_baseline 应返回 None。"""
    manager = BaselineManager(base_dir=tmp_path)
    assert manager.load_latest_baseline("s-001") is None


# ============================================================
# BaselineManager: restore_info
# ============================================================


def test_restore_info_returns_none_when_no_baseline(tmp_path: Path) -> None:
    """无基线时 restore_info 应返回 None。"""
    manager = BaselineManager(base_dir=tmp_path)
    assert manager.restore_info("s-001") is None


def test_restore_info_returns_full_dict(tmp_path: Path) -> None:
    """restore_info 应返回完整恢复信息。"""
    manager = BaselineManager(base_dir=tmp_path)
    session = _make_session(task_intent="实现 API", workspace_path="/ws")
    progress = _make_progress_with_items()
    manager.save_baseline(
        session, progress, commit_hash="abc123", notes="备注",
        metadata={"k": "v"},
    )

    info = manager.restore_info("s-001")
    assert info is not None
    assert info["commit_hash"] == "abc123"
    assert info["task_intent"] == "实现 API"
    assert info["notes"] == "备注"
    assert info["workspace_path"] == "/ws"
    assert "timestamp" in info
    assert "baseline_id" in info
    # progress 字段应为恢复的 Progress 对象
    assert isinstance(info["progress"], Progress)
    assert info["progress"].session_id == "s-001"
    assert len(info["progress"]) == 2


def test_restore_info_returns_latest(tmp_path: Path) -> None:
    """restore_info 应返回最近一次基线。"""
    manager = BaselineManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()
    manager.save_baseline(session, progress, commit_hash="h1")
    manager.save_baseline(session, progress, commit_hash="h2")

    info = manager.restore_info("s-001")
    assert info is not None
    assert info["commit_hash"] == "h2"


def test_restore_info_no_progress_returns_none_progress(tmp_path: Path) -> None:
    """基线无 progress_state 时 restore_info 的 progress 字段应为 None。"""
    manager = BaselineManager(base_dir=tmp_path)
    # 直接写入一个无 progress_state 的基线文件
    bl = WorkBaseline(
        baseline_id="bl-manual",
        session_id="s-001",
        timestamp="2026-01-01",
        commit_hash="abc123",
    )
    file_path = tmp_path / "baselines" / f"{bl.baseline_id}.json"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(
        json.dumps(bl.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    info = manager.restore_info("s-001")
    assert info is not None
    assert info["commit_hash"] == "abc123"
    assert info["progress"] is None
