"""Progress 工件测试用例。

覆盖 src/session/progress.py 的主要功能：
- ProgressStatus 枚举
- ProgressItem 默认值与状态标记
- Progress.add_item / get_item / update_item
- Progress.mark_in_progress / mark_completed / mark_failed
- Progress.get_done / get_remaining / get_pending / get_failed
- Progress.completion_ratio / is_all_done
- Progress.save / load
- Progress 序列化往返
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.session.progress import Progress, ProgressItem, ProgressStatus


# ============================================================
# ProgressStatus 测试
# ============================================================


def test_progress_status_values() -> None:
    """ProgressStatus 应有四个状态。"""
    assert ProgressStatus.PENDING.value == "pending"
    assert ProgressStatus.IN_PROGRESS.value == "in_progress"
    assert ProgressStatus.COMPLETED.value == "completed"
    assert ProgressStatus.FAILED.value == "failed"


# ============================================================
# ProgressItem 测试
# ============================================================


def test_progress_item_defaults() -> None:
    """ProgressItem 默认状态应为 PENDING。"""
    item = ProgressItem(item_id="i-001", description="测试项")
    assert item.status is ProgressStatus.PENDING
    assert item.evidence == ""
    assert item.started_at == ""
    assert item.completed_at == ""


def test_progress_item_is_done() -> None:
    """COMPLETED 状态时 is_done 应为 True。"""
    item = ProgressItem(item_id="i-001", description="测试", status=ProgressStatus.COMPLETED)
    assert item.is_done() is True
    assert item.is_pending() is False
    assert item.is_failed() is False


def test_progress_item_is_pending() -> None:
    """PENDING 状态时 is_pending 应为 True。"""
    item = ProgressItem(item_id="i-001", description="测试", status=ProgressStatus.PENDING)
    assert item.is_pending() is True
    assert item.is_done() is False


def test_progress_item_is_failed() -> None:
    """FAILED 状态时 is_failed 应为 True。"""
    item = ProgressItem(item_id="i-001", description="测试", status=ProgressStatus.FAILED)
    assert item.is_failed() is True
    assert item.is_done() is False


def test_progress_item_mark_in_progress() -> None:
    """mark_in_progress 应设置状态与 started_at。"""
    item = ProgressItem(item_id="i-001", description="测试")
    item.mark_in_progress()

    assert item.status is ProgressStatus.IN_PROGRESS
    assert item.started_at != ""


def test_progress_item_mark_completed() -> None:
    """mark_completed 应设置状态、evidence、completed_at。"""
    item = ProgressItem(item_id="i-001", description="测试")
    item.mark_completed(evidence="测试通过")

    assert item.status is ProgressStatus.COMPLETED
    assert item.evidence == "测试通过"
    assert item.completed_at != ""


def test_progress_item_mark_failed() -> None:
    """mark_failed 应设置状态、evidence、completed_at。"""
    item = ProgressItem(item_id="i-001", description="测试")
    item.mark_failed(evidence="超时")

    assert item.status is ProgressStatus.FAILED
    assert item.evidence == "超时"
    assert item.completed_at != ""


def test_progress_item_roundtrip() -> None:
    """ProgressItem 应支持往返。"""
    original = ProgressItem(
        item_id="i-001",
        description="测试",
        status=ProgressStatus.COMPLETED,
        evidence="通过",
        started_at="2026-01-01",
        completed_at="2026-01-02",
        metadata={"key": "value"},
    )
    restored = ProgressItem.from_dict(original.to_dict())
    assert restored.item_id == "i-001"
    assert restored.status is ProgressStatus.COMPLETED
    assert restored.evidence == "通过"
    assert restored.metadata["key"] == "value"


# ============================================================
# Progress 管理测试
# ============================================================


def test_progress_add_item() -> None:
    """add_item 应添加进度项。"""
    progress = Progress(session_id="s-001")
    item = progress.add_item("i-001", "实现 API")

    assert item.item_id == "i-001"
    assert len(progress) == 1
    assert "i-001" in progress


def test_progress_add_item_duplicate_raises() -> None:
    """重复添加同 item_id 应抛 ValueError。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "实现 API")

    with pytest.raises(ValueError, match="已存在"):
        progress.add_item("i-001", "重复项")


def test_progress_get_item() -> None:
    """get_item 应返回进度项。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "实现 API")

    item = progress.get_item("i-001")
    assert item is not None
    assert item.description == "实现 API"
    assert progress.get_item("not-exist") is None


def test_progress_mark_in_progress() -> None:
    """mark_in_progress 应更新状态。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "实现 API")
    progress.mark_in_progress("i-001")

    assert progress.get_item("i-001").status is ProgressStatus.IN_PROGRESS


def test_progress_mark_completed() -> None:
    """mark_completed 应更新状态与证据。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "实现 API")
    progress.mark_completed("i-001", evidence="API 已实现")

    item = progress.get_item("i-001")
    assert item.status is ProgressStatus.COMPLETED
    assert item.evidence == "API 已实现"


def test_progress_mark_failed() -> None:
    """mark_failed 应更新状态与证据。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "实现 API")
    progress.mark_failed("i-001", evidence="超时")

    item = progress.get_item("i-001")
    assert item.status is ProgressStatus.FAILED
    assert item.evidence == "超时"


def test_progress_update_item() -> None:
    """update_item 应支持通过状态枚举更新。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "实现 API")
    progress.update_item("i-001", ProgressStatus.COMPLETED, "完成")

    assert progress.get_item("i-001").status is ProgressStatus.COMPLETED


def test_progress_mark_nonexistent_raises() -> None:
    """标记不存在的项应抛 KeyError。"""
    progress = Progress(session_id="s-001")
    with pytest.raises(KeyError):
        progress.mark_completed("not-exist")


# ============================================================
# Progress 查询测试
# ============================================================


def test_progress_get_done() -> None:
    """get_done 应返回已完成项。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "项1")
    progress.add_item("i-002", "项2")
    progress.add_item("i-003", "项3")
    progress.mark_completed("i-001")
    progress.mark_completed("i-002")

    done = progress.get_done()
    assert len(done) == 2
    assert {item.item_id for item in done} == {"i-001", "i-002"}


def test_progress_get_remaining() -> None:
    """get_remaining 应返回未完成项。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "项1")
    progress.add_item("i-002", "项2")
    progress.mark_completed("i-001")

    remaining = progress.get_remaining()
    assert len(remaining) == 1
    assert remaining[0].item_id == "i-002"


def test_progress_get_pending() -> None:
    """get_pending 应返回待处理项。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "项1")
    progress.add_item("i-002", "项2")
    progress.mark_in_progress("i-001")

    pending = progress.get_pending()
    assert len(pending) == 1
    assert pending[0].item_id == "i-002"


def test_progress_get_failed() -> None:
    """get_failed 应返回失败项。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "项1")
    progress.add_item("i-002", "项2")
    progress.mark_failed("i-001")

    failed = progress.get_failed()
    assert len(failed) == 1
    assert failed[0].item_id == "i-001"


def test_progress_get_in_progress() -> None:
    """get_in_progress 应返回进行中项。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "项1")
    progress.add_item("i-002", "项2")
    progress.mark_in_progress("i-001")

    in_progress = progress.get_in_progress()
    assert len(in_progress) == 1
    assert in_progress[0].item_id == "i-001"


def test_progress_completion_ratio() -> None:
    """completion_ratio 应返回完成比例。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "项1")
    progress.add_item("i-002", "项2")
    progress.add_item("i-003", "项3")
    progress.mark_completed("i-001")

    assert progress.completion_ratio() == 1 / 3


def test_progress_completion_ratio_empty() -> None:
    """空进度 completion_ratio 应为 0。"""
    progress = Progress(session_id="s-001")
    assert progress.completion_ratio() == 0.0


def test_progress_is_all_done() -> None:
    """全部完成时 is_all_done 应为 True。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "项1")
    progress.add_item("i-002", "项2")
    progress.mark_completed("i-001")
    progress.mark_completed("i-002")

    assert progress.is_all_done() is True


def test_progress_is_all_done_false() -> None:
    """未全部完成时 is_all_done 应为 False。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "项1")
    progress.mark_completed("i-001")
    # 空时为 False
    assert progress.is_all_done() is True

    progress.add_item("i-002", "项2")
    assert progress.is_all_done() is False


def test_progress_all_items() -> None:
    """all_items 应返回所有项。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "项1")
    progress.add_item("i-002", "项2")

    all_items = progress.all_items()
    assert len(all_items) == 2


# ============================================================
# Progress 序列化与持久化测试
# ============================================================


def test_progress_to_dict() -> None:
    """to_dict 应包含 session_id 与 items。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "项1")
    progress.mark_completed("i-001", "证据")

    data = progress.to_dict()
    assert data["session_id"] == "s-001"
    assert len(data["items"]) == 1
    assert data["items"][0]["item_id"] == "i-001"


def test_progress_roundtrip() -> None:
    """Progress 应支持往返。"""
    original = Progress(session_id="s-001")
    original.add_item("i-001", "项1")
    original.add_item("i-002", "项2")
    original.mark_completed("i-001", "完成")

    restored = Progress.from_dict(original.to_dict())
    assert restored.session_id == "s-001"
    assert len(restored) == 2
    assert restored.get_item("i-001").status is ProgressStatus.COMPLETED
    assert restored.get_item("i-002").status is ProgressStatus.PENDING


def test_progress_save_and_load(tmp_path: Path) -> None:
    """save 后 load 应一致。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "实现 API")
    progress.add_item("i-002", "编写测试")
    progress.mark_completed("i-001", "API 已实现")

    file_path = tmp_path / "progress.json"
    progress.save(file_path)

    loaded = Progress.load(file_path)
    assert loaded.session_id == "s-001"
    assert len(loaded) == 2
    assert loaded.get_item("i-001").status is ProgressStatus.COMPLETED
    assert loaded.get_item("i-002").status is ProgressStatus.PENDING


def test_progress_save_creates_parent_dir(tmp_path: Path) -> None:
    """save 应自动创建父目录。"""
    progress = Progress(session_id="s-001")
    progress.add_item("i-001", "项1")

    file_path = tmp_path / "sub" / "progress.json"
    progress.save(file_path)
    assert file_path.is_file()
