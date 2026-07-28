"""跨会话恢复测试：中断后恢复。

对应 spec SubTask 20.2：跨会话恢复测试（中断后恢复）。

覆盖：
- 会话 1：执行部分任务 → 保存 Checkpoint → 中断
- 会话 2：从 Checkpoint 恢复 Session 与 Progress → 继续执行剩余任务
- Progress 跨会话连续性：已完成项保留、剩余项继续
- Handoff 工件：会话间显式交接
- 多 Checkpoint 恢复：按时间取最近
- 恢复后状态一致性：Session 元数据、Progress 进度项
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.session.checkpoint import Checkpoint, CheckpointManager, Handoff
from src.session.progress import Progress, ProgressStatus
from src.session.types import Session


# ============================================================
# 辅助工厂
# ============================================================


def _make_session(session_id: str = "s-001", task_intent: str = "跨会话任务") -> Session:
    """构造 Session。"""
    return Session.create(
        session_id=session_id,
        project_id="loom",
        task_intent=task_intent,
        workspace_path="/tmp/workspace",
    )


def _make_progress(
    session_id: str = "s-001",
    *,
    completed_items: int = 0,
    total_items: int = 3,
) -> Progress:
    """构造 Progress（含若干已完成项）。"""
    progress = Progress(session_id=session_id)
    for i in range(total_items):
        progress.add_item(f"item-{i+1}", f"功能点 {i+1}")
    for i in range(completed_items):
        progress.mark_completed(f"item-{i+1}", evidence=f"已完成 {i+1}")
    return progress


# ============================================================
# 单会话内 Checkpoint 测试
# ============================================================


class TestCheckpointBasic:
    """Checkpoint 基础测试。"""

    def test_save_and_load_checkpoint(self, tmp_path: Path) -> None:
        """保存并加载 Checkpoint。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session()
        progress = _make_progress(session.session_id, completed_items=1)

        cp = manager.save_checkpoint(session, progress, label="step-1")

        # 从磁盘加载
        loaded = manager.load_checkpoint(cp.checkpoint_id)
        assert loaded is not None
        assert loaded.session_id == session.session_id
        assert loaded.label == "step-1"

    def test_restore_session_and_progress(self, tmp_path: Path) -> None:
        """从 Checkpoint 恢复 Session 与 Progress。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session()
        progress = _make_progress(session.session_id, completed_items=2, total_items=3)

        cp = manager.save_checkpoint(session, progress, label="before-interrupt")

        restored_session = cp.restore_session()
        restored_progress = cp.restore_progress()

        # Session 恢复一致
        assert restored_session.session_id == session.session_id
        assert restored_session.task_intent == session.task_intent
        # Progress 恢复一致
        assert len(restored_progress) == 3
        assert len(restored_progress.get_done()) == 2
        assert len(restored_progress.get_remaining()) == 1

    def test_list_checkpoints(self, tmp_path: Path) -> None:
        """列出 Checkpoint。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session()

        # 保存 3 个 Checkpoint
        for i in range(3):
            progress = _make_progress(session.session_id, completed_items=i)
            manager.save_checkpoint(session, progress, label=f"step-{i}")

        checkpoints = manager.list_checkpoints()
        assert len(checkpoints) == 3

        # 按 session_id 过滤
        filtered = manager.list_checkpoints(session_id=session.session_id)
        assert len(filtered) == 3

    def test_latest_checkpoint(self, tmp_path: Path) -> None:
        """获取最近 Checkpoint。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session()

        progress1 = _make_progress(session.session_id, completed_items=0)
        cp1 = manager.save_checkpoint(session, progress1, label="first")

        progress2 = _make_progress(session.session_id, completed_items=1)
        cp2 = manager.save_checkpoint(session, progress2, label="second")

        latest = manager.latest_checkpoint(session.session_id)
        assert latest is not None
        assert latest.checkpoint_id == cp2.checkpoint_id

    def test_latest_checkpoint_none(self, tmp_path: Path) -> None:
        """无 Checkpoint 时返回 None。"""
        manager = CheckpointManager(base_dir=tmp_path)
        assert manager.latest_checkpoint("nonexistent") is None


# ============================================================
# 跨会话恢复场景
# ============================================================


class TestCrossSessionRecovery:
    """跨会话恢复测试。"""

    def test_session1_interrupt_session2_resume(self, tmp_path: Path) -> None:
        """会话 1 中断，会话 2 从 Checkpoint 恢复继续。"""
        manager = CheckpointManager(base_dir=tmp_path)

        # === 会话 1：执行 2/3 项后中断 ===
        session1 = _make_session("s-001", task_intent="跨会话编码任务")
        progress1 = _make_progress(session1.session_id, completed_items=2, total_items=3)
        # 标记第 3 项为进行中
        progress1.mark_in_progress("item-3")

        # 中断前保存 Checkpoint
        cp1 = manager.save_checkpoint(
            session1, progress1, label="before-interrupt",
            metadata={"interrupted_at": "step-5"},
        )

        # === 会话 2：从 Checkpoint 恢复 ===
        loaded_cp = manager.load_checkpoint(cp1.checkpoint_id)
        assert loaded_cp is not None

        session2 = loaded_cp.restore_session()
        progress2 = loaded_cp.restore_progress()

        # 验证恢复一致
        assert session2.session_id == session1.session_id
        assert session2.task_intent == "跨会话编码任务"
        assert len(progress2) == 3
        assert len(progress2.get_done()) == 2
        assert len(progress2.get_remaining()) == 1

        # 会话 2 继续完成剩余项
        remaining = progress2.get_remaining()
        assert len(remaining) == 1
        remaining_item = remaining[0]
        progress2.mark_completed(remaining_item.item_id, evidence="会话 2 完成")

        # 验证全部完成
        assert progress2.is_all_done() is True
        assert len(progress2.get_done()) == 3

    def test_progress_continuity_across_sessions(self, tmp_path: Path) -> None:
        """Progress 跨会话连续性：已完成项保留、剩余项继续。"""
        manager = CheckpointManager(base_dir=tmp_path)

        # 会话 1：完成 1/4 项
        session1 = _make_session("s-cont")
        progress1 = _make_progress(session1.session_id, completed_items=1, total_items=4)
        cp1 = manager.save_checkpoint(session1, progress1, label="after-1")

        # 会话 2：恢复并完成第 2 项
        loaded_cp = manager.load_checkpoint(cp1.checkpoint_id)
        assert loaded_cp is not None
        progress2 = loaded_cp.restore_progress()
        progress2.mark_completed("item-2", evidence="会话 2 完成")
        cp2 = manager.save_checkpoint(
            loaded_cp.restore_session(), progress2, label="after-2"
        )

        # 会话 3：恢复并完成第 3、4 项
        loaded_cp2 = manager.load_checkpoint(cp2.checkpoint_id)
        assert loaded_cp2 is not None
        progress3 = loaded_cp2.restore_progress()
        progress3.mark_completed("item-3", evidence="会话 3 完成")
        progress3.mark_completed("item-4", evidence="会话 3 完成")

        # 验证连续性
        assert progress3.is_all_done() is True
        assert len(progress3.get_done()) == 4
        # 已完成项的 evidence 保留
        done_items = {item.item_id: item for item in progress3.get_done()}
        assert "已完成 1" in done_items["item-1"].evidence
        assert "会话 2 完成" in done_items["item-2"].evidence
        assert "会话 3 完成" in done_items["item-3"].evidence

    def test_recovery_with_failed_items(self, tmp_path: Path) -> None:
        """恢复时含失败项：失败项可在新会话重试。"""
        manager = CheckpointManager(base_dir=tmp_path)

        # 会话 1：1 项完成，1 项失败
        session1 = _make_session("s-fail")
        progress1 = _make_progress(session1.session_id, completed_items=1, total_items=3)
        progress1.mark_failed("item-2", evidence="会话 1 失败")
        cp1 = manager.save_checkpoint(session1, progress1, label="with-failure")

        # 会话 2：恢复，重试失败项
        loaded_cp = manager.load_checkpoint(cp1.checkpoint_id)
        assert loaded_cp is not None
        progress2 = loaded_cp.restore_progress()

        # 失败项仍在剩余列表
        failed = progress2.get_failed()
        assert len(failed) == 1
        assert failed[0].item_id == "item-2"

        # 重试：标记为进行中再完成
        progress2.mark_in_progress("item-2")
        progress2.mark_completed("item-2", evidence="会话 2 重试成功")

        # 完成第 3 项
        progress2.mark_completed("item-3", evidence="会话 2 完成")

        assert progress2.is_all_done() is True
        assert len(progress2.get_failed()) == 0

    def test_multiple_checkpoints_pick_latest(self, tmp_path: Path) -> None:
        """多个 Checkpoint 时恢复最近的。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session("s-multi")

        # 保存 3 个 Checkpoint，进度递增
        for i in range(3):
            progress = _make_progress(session.session_id, completed_items=i, total_items=3)
            manager.save_checkpoint(session, progress, label=f"step-{i}")

        # 取最近的 Checkpoint
        latest = manager.latest_checkpoint(session.session_id)
        assert latest is not None
        restored_progress = latest.restore_progress()
        # 最近 Checkpoint 应有 2 项完成
        assert len(restored_progress.get_done()) == 2


# ============================================================
# Handoff 工件测试
# ============================================================


class TestHandoffArtifact:
    """Handoff 交接工件测试。"""

    def test_create_and_apply_handoff(self, tmp_path: Path) -> None:
        """创建并应用 Handoff。"""
        manager = CheckpointManager(base_dir=tmp_path)

        # 会话 1：创建 Handoff 交接给会话 2
        session1 = _make_session("s-handoff-1", task_intent="交接任务")
        progress1 = _make_progress(session1.session_id, completed_items=1, total_items=3)
        handoff = manager.create_handoff(
            from_session=session1,
            to_session_id="s-handoff-2",
            progress=progress1,
            instructions="请继续完成剩余项",
        )

        # 应用 Handoff：恢复到会话 2
        session2, progress2 = manager.apply_handoff(handoff)

        # 验证 Session 恢复
        assert session2.session_id == "s-handoff-2"
        assert session2.task_intent == "交接任务"
        assert session2.meta.parent_session_id == "s-handoff-1"

        # 验证 Progress 恢复
        assert len(progress2) == 3
        assert len(progress2.get_done()) == 1
        assert len(progress2.get_remaining()) == 2

    def test_handoff_preserves_context(self, tmp_path: Path) -> None:
        """Handoff 保留上下文（任务意图、工作空间、已完成项）。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session1 = _make_session("s-ctx", task_intent="上下文测试")
        session1.workspace_path = "/custom/workspace"
        progress1 = _make_progress(session1.session_id, completed_items=2, total_items=3)

        handoff = manager.create_handoff(
            from_session=session1,
            to_session_id="s-ctx-2",
            progress=progress1,
            context={"custom_key": "custom_value"},
        )

        # 验证交接上下文
        assert handoff.context["task_intent"] == "上下文测试"
        assert handoff.context["workspace_path"] == "/custom/workspace"
        assert handoff.context["custom_key"] == "custom_value"
        # 已完成项摘要
        assert len(handoff.context["completed_items"]) == 2
        assert len(handoff.context["remaining_items"]) == 1

    def test_handoff_list_and_load(self, tmp_path: Path) -> None:
        """Handoff 列表与加载。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session1 = _make_session("s-list-1")
        progress1 = _make_progress(session1.session_id, completed_items=1)

        handoff = manager.create_handoff(
            from_session=session1,
            to_session_id="s-list-2",
            progress=progress1,
        )

        # 列表
        handoffs = manager.list_handoffs()
        assert len(handoffs) == 1

        # 按 from_session_id 过滤
        filtered = manager.list_handoffs(session_id="s-list-1")
        assert len(filtered) == 1

        # 加载
        loaded = manager.load_handoff(handoff.handoff_id)
        assert loaded is not None
        assert loaded.from_session_id == "s-list-1"


# ============================================================
# 状态独立性测试（T3 核心）
# ============================================================


class TestStateIndependence:
    """状态独立性测试：上下文窗口不等于任务状态。"""

    def test_progress_independent_of_chat_history(self, tmp_path: Path) -> None:
        """Progress 独立于聊天历史持久化。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session("s-indep")
        progress = _make_progress(session.session_id, completed_items=2, total_items=4)

        # 保存 Checkpoint
        cp = manager.save_checkpoint(session, progress, label="independence-test")

        # 模拟"聊天历史丢失"：直接从 Checkpoint 恢复，不依赖任何会话内存
        loaded_cp = manager.load_checkpoint(cp.checkpoint_id)
        assert loaded_cp is not None
        restored_progress = loaded_cp.restore_progress()

        # 即使没有聊天历史，Progress 仍完整恢复
        assert len(restored_progress) == 4
        assert len(restored_progress.get_done()) == 2
        # 每个进度项的证据保留
        for done_item in restored_progress.get_done():
            assert done_item.evidence != ""

    def test_session_metadata_restored(self, tmp_path: Path) -> None:
        """Session 元数据跨会话恢复。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session("s-meta", task_intent="元数据测试")
        session.workspace_path = "/project/workspace"
        progress = _make_progress(session.session_id)

        cp = manager.save_checkpoint(session, progress, label="meta-test")

        loaded_cp = manager.load_checkpoint(cp.checkpoint_id)
        assert loaded_cp is not None
        restored = loaded_cp.restore_session()

        # 元数据完整恢复
        assert restored.session_id == "s-meta"
        assert restored.task_intent == "元数据测试"
        assert restored.workspace_path == "/project/workspace"
        assert restored.project_id == "loom"

    def test_checkpoint_serialization_roundtrip(self, tmp_path: Path) -> None:
        """Checkpoint 序列化往返：保存 → 加载 → 验证。"""
        manager = CheckpointManager(base_dir=tmp_path)
        session = _make_session("s-serial")
        progress = _make_progress(session.session_id, completed_items=1, total_items=2)
        progress.mark_in_progress("item-2")

        cp = manager.save_checkpoint(
            session, progress, label="serialization",
            metadata={"step": 3, "phase": "act"},
        )

        # 加载并验证所有字段
        loaded = manager.load_checkpoint(cp.checkpoint_id)
        assert loaded is not None
        assert loaded.checkpoint_id == cp.checkpoint_id
        assert loaded.session_id == "s-serial"
        assert loaded.label == "serialization"
        assert loaded.metadata["step"] == 3
        assert loaded.metadata["phase"] == "act"

        # Progress 状态完整恢复
        restored_progress = loaded.restore_progress()
        assert len(restored_progress) == 2
        done = restored_progress.get_done()
        in_progress = restored_progress.get_in_progress()
        assert len(done) == 1
        assert len(in_progress) == 1
        assert in_progress[0].item_id == "item-2"
