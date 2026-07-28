"""Checkpoint 与 Handoff 测试用例。

覆盖 src/session/checkpoint.py 的主要功能：
- Checkpoint 序列化与恢复（to_dict / from_dict / restore_session / restore_progress）
- Handoff 序列化与恢复（to_dict / from_dict / restore_progress）
- CheckpointManager:
  - save_checkpoint / load_checkpoint
  - list_checkpoints（按 session_id 过滤、按时间戳降序）
  - latest_checkpoint
  - create_handoff（自动填充 context）
  - load_handoff
  - list_handoffs（按 from/to 过滤）
  - apply_handoff（恢复 Session 与 Progress）
"""

from __future__ import annotations

from pathlib import Path

from src.session.checkpoint import Checkpoint, CheckpointManager, Handoff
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
# Checkpoint 序列化测试
# ============================================================


def test_checkpoint_to_dict_contains_all_fields() -> None:
    """to_dict 应包含所有字段。"""
    session = _make_session()
    progress = _make_progress_with_items()
    cp = Checkpoint(
        checkpoint_id="cp-001",
        session_id=session.session_id,
        timestamp="2026-01-01T00:00:00",
        session_state=session.to_dict(),
        progress_state=progress.to_dict(),
        label="step-1",
        metadata={"key": "value"},
    )

    data = cp.to_dict()
    assert data["checkpoint_id"] == "cp-001"
    assert data["session_id"] == "s-001"
    assert data["timestamp"] == "2026-01-01T00:00:00"
    assert data["label"] == "step-1"
    assert data["metadata"]["key"] == "value"
    assert "session_state" in data
    assert "progress_state" in data


def test_checkpoint_from_dict_roundtrip() -> None:
    """Checkpoint 应支持往返。"""
    session = _make_session()
    progress = _make_progress_with_items()
    original = Checkpoint(
        checkpoint_id="cp-001",
        session_id=session.session_id,
        timestamp="2026-01-01T00:00:00",
        session_state=session.to_dict(),
        progress_state=progress.to_dict(),
        label="step-1",
        metadata={"k": "v"},
    )

    restored = Checkpoint.from_dict(original.to_dict())
    assert restored.checkpoint_id == "cp-001"
    assert restored.session_id == "s-001"
    assert restored.label == "step-1"
    assert restored.metadata["k"] == "v"
    assert restored.session_state["meta"]["session_id"] == "s-001"
    assert len(restored.progress_state["items"]) == 2


def test_checkpoint_from_dict_missing_optional_fields() -> None:
    """from_dict 缺省 label 与 metadata 应使用默认值。"""
    data = {
        "checkpoint_id": "cp-001",
        "session_id": "s-001",
        "timestamp": "2026-01-01",
        "session_state": {"meta": {"session_id": "s-001"}, "status": "active",
                          "history": {"entries": []}, "task_intent": "",
                          "workspace_path": ""},
        "progress_state": {"session_id": "s-001", "items": []},
    }
    cp = Checkpoint.from_dict(data)
    assert cp.label == ""
    assert cp.metadata == {}


def test_checkpoint_restore_session() -> None:
    """restore_session 应恢复 Session 对象。"""
    session = _make_session(task_intent="测试任务")
    progress = _make_progress_with_items()
    cp = Checkpoint(
        checkpoint_id="cp-001",
        session_id=session.session_id,
        timestamp="2026-01-01",
        session_state=session.to_dict(),
        progress_state=progress.to_dict(),
    )

    restored = cp.restore_session()
    assert restored.session_id == "s-001"
    assert restored.task_intent == "测试任务"
    assert restored.is_active() is True


def test_checkpoint_restore_progress() -> None:
    """restore_progress 应恢复 Progress 对象。"""
    session = _make_session()
    progress = _make_progress_with_items()
    cp = Checkpoint(
        checkpoint_id="cp-001",
        session_id=session.session_id,
        timestamp="2026-01-01",
        session_state=session.to_dict(),
        progress_state=progress.to_dict(),
    )

    restored = cp.restore_progress()
    assert restored.session_id == "s-001"
    assert len(restored) == 2
    assert restored.get_item("i-001").status is ProgressStatus.COMPLETED


# ============================================================
# Handoff 序列化测试
# ============================================================


def test_handoff_to_dict_contains_all_fields() -> None:
    """to_dict 应包含所有字段。"""
    progress = _make_progress_with_items()
    ho = Handoff(
        handoff_id="ho-001",
        from_session_id="s-001",
        to_session_id="s-002",
        timestamp="2026-01-01",
        context={"task_intent": "实现 API", "completed_items": ["实现 API"]},
        progress_state=progress.to_dict(),
        instructions="继续完成测试",
        metadata={"k": "v"},
    )

    data = ho.to_dict()
    assert data["handoff_id"] == "ho-001"
    assert data["from_session_id"] == "s-001"
    assert data["to_session_id"] == "s-002"
    assert data["instructions"] == "继续完成测试"
    assert data["context"]["task_intent"] == "实现 API"
    assert data["metadata"]["k"] == "v"


def test_handoff_from_dict_roundtrip() -> None:
    """Handoff 应支持往返。"""
    progress = _make_progress_with_items()
    original = Handoff(
        handoff_id="ho-001",
        from_session_id="s-001",
        to_session_id="s-002",
        timestamp="2026-01-01",
        context={"task_intent": "实现 API"},
        progress_state=progress.to_dict(),
        instructions="继续测试",
        metadata={"k": "v"},
    )

    restored = Handoff.from_dict(original.to_dict())
    assert restored.handoff_id == "ho-001"
    assert restored.from_session_id == "s-001"
    assert restored.to_session_id == "s-002"
    assert restored.instructions == "继续测试"
    assert restored.context["task_intent"] == "实现 API"
    assert restored.metadata["k"] == "v"


def test_handoff_from_dict_defaults() -> None:
    """from_dict 缺省可选字段应使用默认值。"""
    data = {
        "handoff_id": "ho-001",
        "from_session_id": "s-001",
        "to_session_id": "s-002",
        "timestamp": "2026-01-01",
    }
    ho = Handoff.from_dict(data)
    assert ho.context == {}
    assert ho.progress_state == {}
    assert ho.instructions == ""
    assert ho.metadata == {}


def test_handoff_restore_progress_empty_returns_empty_progress() -> None:
    """progress_state 为空时 restore_progress 应返回空 Progress。"""
    ho = Handoff(
        handoff_id="ho-001",
        from_session_id="s-001",
        to_session_id="s-002",
        timestamp="2026-01-01",
    )
    progress = ho.restore_progress()
    assert progress.session_id == ""
    assert len(progress) == 0


def test_handoff_restore_progress_with_state() -> None:
    """带 progress_state 时 restore_progress 应恢复 Progress。"""
    progress = _make_progress_with_items()
    ho = Handoff(
        handoff_id="ho-001",
        from_session_id="s-001",
        to_session_id="s-002",
        timestamp="2026-01-01",
        progress_state=progress.to_dict(),
    )

    restored = ho.restore_progress()
    assert restored.session_id == "s-001"
    assert len(restored) == 2


# ============================================================
# CheckpointManager: save / load
# ============================================================


def test_save_checkpoint_creates_file(tmp_path: Path) -> None:
    """save_checkpoint 应在 checkpoints 目录下创建 JSON 文件。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()

    cp = manager.save_checkpoint(session, progress, label="step-1")

    assert cp.checkpoint_id.startswith("cp-")
    assert cp.session_id == "s-001"
    assert cp.label == "step-1"
    file_path = tmp_path / "checkpoints" / f"{cp.checkpoint_id}.json"
    assert file_path.is_file()


def test_save_checkpoint_with_metadata(tmp_path: Path) -> None:
    """save_checkpoint 应保存 metadata。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()

    cp = manager.save_checkpoint(
        session, progress, label="step-1", metadata={"author": "tester"}
    )
    assert cp.metadata["author"] == "tester"


def test_load_checkpoint_returns_none_when_not_exist(tmp_path: Path) -> None:
    """加载不存在的检查点应返回 None。"""
    manager = CheckpointManager(base_dir=tmp_path)
    assert manager.load_checkpoint("cp-not-exist") is None


def test_load_checkpoint_returns_object(tmp_path: Path) -> None:
    """load_checkpoint 应返回 Checkpoint 对象。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()
    cp = manager.save_checkpoint(session, progress, label="step-1")

    loaded = manager.load_checkpoint(cp.checkpoint_id)
    assert loaded is not None
    assert loaded.checkpoint_id == cp.checkpoint_id
    assert loaded.label == "step-1"


# ============================================================
# CheckpointManager: list / latest
# ============================================================


def test_list_checkpoints_empty(tmp_path: Path) -> None:
    """无检查点时 list_checkpoints 应返回空列表。"""
    manager = CheckpointManager(base_dir=tmp_path)
    assert manager.list_checkpoints() == []


def test_list_checkpoints_all(tmp_path: Path) -> None:
    """list_checkpoints 不传 session_id 应返回全部。"""
    manager = CheckpointManager(base_dir=tmp_path)
    s1 = _make_session("s-001")
    s2 = _make_session("s-002")
    progress = _make_progress_with_items()
    manager.save_checkpoint(s1, progress)
    manager.save_checkpoint(s2, progress)

    all_cps = manager.list_checkpoints()
    assert len(all_cps) == 2


def test_list_checkpoints_filter_by_session(tmp_path: Path) -> None:
    """list_checkpoints 按 session_id 过滤。"""
    manager = CheckpointManager(base_dir=tmp_path)
    s1 = _make_session("s-001")
    s2 = _make_session("s-002")
    progress = _make_progress_with_items()
    manager.save_checkpoint(s1, progress)
    manager.save_checkpoint(s2, progress)
    manager.save_checkpoint(s1, progress)

    s1_cps = manager.list_checkpoints(session_id="s-001")
    assert len(s1_cps) == 2
    for cp in s1_cps:
        assert cp.session_id == "s-001"


def test_list_checkpoints_sorted_desc_by_timestamp(tmp_path: Path) -> None:
    """list_checkpoints 应按时间戳降序排列。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()
    manager.save_checkpoint(session, progress)
    manager.save_checkpoint(session, progress)

    cps = manager.list_checkpoints()
    assert len(cps) == 2
    assert cps[0].timestamp >= cps[1].timestamp


def test_latest_checkpoint(tmp_path: Path) -> None:
    """latest_checkpoint 应返回会话最近检查点。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()
    manager.save_checkpoint(session, progress, label="first")
    manager.save_checkpoint(session, progress, label="second")

    latest = manager.latest_checkpoint("s-001")
    assert latest is not None
    assert latest.label == "second"


def test_latest_checkpoint_none(tmp_path: Path) -> None:
    """无检查点时 latest_checkpoint 应返回 None。"""
    manager = CheckpointManager(base_dir=tmp_path)
    assert manager.latest_checkpoint("s-001") is None


# ============================================================
# CheckpointManager: create_handoff / load_handoff
# ============================================================


def test_create_handoff_auto_fills_context(tmp_path: Path) -> None:
    """create_handoff 应自动填充 task_intent 与完成/剩余项。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session(task_intent="实现 API")
    progress = _make_progress_with_items()  # i-001 完成, i-002 待处理

    ho = manager.create_handoff(
        session, to_session_id="s-002", progress=progress,
        instructions="继续完成测试",
    )

    assert ho.handoff_id.startswith("ho-")
    assert ho.from_session_id == "s-001"
    assert ho.to_session_id == "s-002"
    assert ho.instructions == "继续完成测试"
    # 自动填充的上下文
    assert ho.context["task_intent"] == "实现 API"
    assert ho.context["workspace_path"] == "/workspace"
    assert ho.context["project_id"] == "p-001"
    assert "实现 API" in ho.context["completed_items"]
    assert "编写测试" in ho.context["remaining_items"]


def test_create_handoff_with_extra_context(tmp_path: Path) -> None:
    """传入的 context 应合并到自动填充的上下文。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()

    ho = manager.create_handoff(
        session, to_session_id="s-002", progress=progress,
        context={"custom_key": "custom_value"},
    )
    assert ho.context["custom_key"] == "custom_value"
    # 自动填充字段仍存在
    assert "task_intent" in ho.context


def test_create_handoff_writes_file(tmp_path: Path) -> None:
    """create_handoff 应在 handoffs 目录下创建文件。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()
    ho = manager.create_handoff(session, to_session_id="s-002", progress=progress)

    file_path = tmp_path / "handoffs" / f"{ho.handoff_id}.json"
    assert file_path.is_file()


def test_load_handoff_returns_none_when_not_exist(tmp_path: Path) -> None:
    """加载不存在的交接应返回 None。"""
    manager = CheckpointManager(base_dir=tmp_path)
    assert manager.load_handoff("ho-not-exist") is None


def test_load_handoff_returns_object(tmp_path: Path) -> None:
    """load_handoff 应返回 Handoff 对象。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()
    ho = manager.create_handoff(
        session, to_session_id="s-002", progress=progress,
        instructions="继续",
    )

    loaded = manager.load_handoff(ho.handoff_id)
    assert loaded is not None
    assert loaded.handoff_id == ho.handoff_id
    assert loaded.instructions == "继续"


# ============================================================
# CheckpointManager: list_handoffs
# ============================================================


def test_list_handoffs_empty(tmp_path: Path) -> None:
    """无交接时 list_handoffs 应返回空列表。"""
    manager = CheckpointManager(base_dir=tmp_path)
    assert manager.list_handoffs() == []


def test_list_handoffs_all(tmp_path: Path) -> None:
    """list_handoffs 不传 session_id 应返回全部。"""
    manager = CheckpointManager(base_dir=tmp_path)
    s1 = _make_session("s-001")
    s2 = _make_session("s-002")
    progress = _make_progress_with_items()
    manager.create_handoff(s1, to_session_id="s-002", progress=progress)
    manager.create_handoff(s2, to_session_id="s-003", progress=progress)

    all_hos = manager.list_handoffs()
    assert len(all_hos) == 2


def test_list_handoffs_filter_by_from_session(tmp_path: Path) -> None:
    """list_handoffs 应按 from_session_id 过滤。"""
    manager = CheckpointManager(base_dir=tmp_path)
    s1 = _make_session("s-001")
    s2 = _make_session("s-002")
    progress = _make_progress_with_items()
    manager.create_handoff(s1, to_session_id="s-002", progress=progress)
    manager.create_handoff(s2, to_session_id="s-003", progress=progress)

    s1_hos = manager.list_handoffs(session_id="s-001")
    assert len(s1_hos) == 1
    assert s1_hos[0].from_session_id == "s-001"


def test_list_handoffs_filter_by_to_session(tmp_path: Path) -> None:
    """list_handoffs 应按 to_session_id 过滤。"""
    manager = CheckpointManager(base_dir=tmp_path)
    s1 = _make_session("s-001")
    s2 = _make_session("s-002")
    progress = _make_progress_with_items()
    manager.create_handoff(s1, to_session_id="s-002", progress=progress)
    manager.create_handoff(s2, to_session_id="s-003", progress=progress)

    s002_hos = manager.list_handoffs(session_id="s-002")
    # s-002 既是第一个 ho 的 to_session，也是第二个 ho 的 from_session
    assert len(s002_hos) == 2


def test_list_handoffs_sorted_desc(tmp_path: Path) -> None:
    """list_handoffs 应按时间戳降序排列。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()
    manager.create_handoff(session, to_session_id="s-002", progress=progress)
    manager.create_handoff(session, to_session_id="s-003", progress=progress)

    hos = manager.list_handoffs()
    assert len(hos) == 2
    assert hos[0].timestamp >= hos[1].timestamp


# ============================================================
# CheckpointManager: apply_handoff
# ============================================================


def test_apply_handoff_restores_session_and_progress(tmp_path: Path) -> None:
    """apply_handoff 应恢复 Session 与 Progress。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session(task_intent="实现 API", workspace_path="/ws")
    progress = _make_progress_with_items()
    ho = manager.create_handoff(
        session, to_session_id="s-002", progress=progress,
        instructions="继续",
    )

    restored_session, restored_progress = manager.apply_handoff(ho)
    assert restored_session.session_id == "s-002"
    assert restored_session.task_intent == "实现 API"
    assert restored_session.workspace_path == "/ws"
    assert restored_session.project_id == "p-001"
    # 父会话标识应来自源会话
    assert restored_session.meta.parent_session_id == "s-001"
    # Progress 应被恢复
    assert restored_progress.session_id == "s-001"
    assert len(restored_progress) == 2


def test_apply_handoff_records_handoff_event(tmp_path: Path) -> None:
    """apply_handoff 应在恢复的 Session 中记录 handoff_received 事件。"""
    manager = CheckpointManager(base_dir=tmp_path)
    session = _make_session()
    progress = _make_progress_with_items()
    ho = manager.create_handoff(session, to_session_id="s-002", progress=progress)

    restored_session, _ = manager.apply_handoff(ho)
    # 历史中应含 handoff_received 事件
    events = [e for e in restored_session.history.entries
              if e.event_type == "handoff_received"]
    assert len(events) == 1
    assert ho.handoff_id in events[0].metadata["handoff_id"]
