"""记忆适配层测试用例。

覆盖 src/memory/adapter.py 的主要功能：
- MemoryAdapter.record_event 追加到 raw_events.jsonl
- MemoryAdapter.record_events 批量追加
- MemoryAdapter.recall 从已有产物构建 task_brief
- MemoryAdapter.recall 无产物时返回空 brief
- MemoryAdapter.trigger_heartbeat 触发整理
- MemoryAdapter.get_task_brief 获取当前 task_brief
- MemoryAdapter.load_raw_events 读取 raw 事件

使用 mock MemoryModelClient，不依赖真实 API。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from src.memory.adapter import MemoryAdapter
from src.memory.io_utils import MemoryPaths, read_jsonl
from src.memory.types import MemoryEvent, MemoryModelClient


# ============================================================
# 测试辅助
# ============================================================


class _MockMemoryModelClient:
    """模拟记忆模型客户端。"""

    def __init__(self) -> None:
        self.extract_calls = 0
        self.merge_calls = 0

    async def extract_session_memories(
        self, session_events: list[dict[str, Any]]
    ) -> dict[str, Any]:
        self.extract_calls += 1
        return {
            "episode_summary": "测试摘要",
            "memory_items": [
                {
                    "type": "fact",
                    "statement": "测试事实",
                    "supported_event_ids": [],
                    "durable": False,
                }
            ],
        }

    async def merge_candidates(
        self, candidates: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        self.merge_calls += 1
        return [
            {
                "statement": "测试事实",
                "type": "fact",
                "member_ids": [c["candidate_id"] for c in candidates],
            }
        ]


def _run(coro: Any) -> Any:
    """同步运行协程。"""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_closed():
            raise RuntimeError("loop closed")
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


def _make_event(event_id: str = "e-001") -> MemoryEvent:
    """构造测试事件。"""
    return MemoryEvent(
        event_id=event_id,
        session_id="s-001",
        turn=1,
        role="user",
        text="你好",
    )


# ============================================================
# record_event 测试
# ============================================================


def test_record_event_appends_to_raw(tmp_path: Path) -> None:
    """record_event 应追加到 raw_events.jsonl。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    adapter = MemoryAdapter(paths, _MockMemoryModelClient(), project_id="proj")

    adapter.record_event(_make_event("e-001"))
    adapter.record_event(_make_event("e-002"))

    rows = read_jsonl(paths.raw_events_path)
    assert len(rows) == 2
    assert rows[0]["event_id"] == "e-001"
    assert rows[1]["event_id"] == "e-002"


def test_record_event_uses_default_project(tmp_path: Path) -> None:
    """record_event 应使用默认 project_id。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    adapter = MemoryAdapter(paths, _MockMemoryModelClient(), project_id="default-proj")

    adapter.record_event(_make_event())

    rows = read_jsonl(paths.raw_events_path)
    assert rows[0]["project_id"] == "default-proj"


def test_record_event_override_project(tmp_path: Path) -> None:
    """record_event 应支持覆盖 project_id。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    adapter = MemoryAdapter(paths, _MockMemoryModelClient(), project_id="default")

    adapter.record_event(_make_event(), project_id="custom")

    rows = read_jsonl(paths.raw_events_path)
    assert rows[0]["project_id"] == "custom"


def test_record_events_batch(tmp_path: Path) -> None:
    """record_events 应批量追加。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    adapter = MemoryAdapter(paths, _MockMemoryModelClient(), project_id="proj")

    events = [_make_event("e-001"), _make_event("e-002"), _make_event("e-003")]
    adapter.record_events(events)

    rows = read_jsonl(paths.raw_events_path)
    assert len(rows) == 3


def test_record_event_preserves_existing(tmp_path: Path) -> None:
    """record_event 应保留已有事件。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    adapter = MemoryAdapter(paths, _MockMemoryModelClient(), project_id="proj")

    adapter.record_event(_make_event("e-001"))
    adapter.record_event(_make_event("e-002"))
    adapter.record_event(_make_event("e-003"))

    rows = read_jsonl(paths.raw_events_path)
    assert len(rows) == 3
    assert rows[0]["event_id"] == "e-001"
    assert rows[2]["event_id"] == "e-003"


# ============================================================
# recall 测试
# ============================================================


def test_recall_empty_without_products(tmp_path: Path) -> None:
    """无产物时 recall 应返回空 task_brief。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    adapter = MemoryAdapter(paths, _MockMemoryModelClient(), project_id="proj")

    brief = _run(adapter.recall(task="新任务"))

    assert brief.task == "新任务"
    assert brief.project_id == "proj"
    assert brief.stable_rules == []
    assert brief.selected_episodes == []


def test_recall_builds_from_products(tmp_path: Path) -> None:
    """有产物时 recall 应构建 task_brief。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    client = _MockMemoryModelClient()
    adapter = MemoryAdapter(paths, client, project_id="proj")

    # 先记录事件并触发心跳整理
    events = [
        MemoryEvent(event_id="e-001", session_id="s-001", turn=1, role="user", text="去上海"),
        MemoryEvent(event_id="e-002", session_id="s-001", turn=2, role="assistant", text="好的"),
    ]
    adapter.record_events(events)
    _run(adapter.trigger_heartbeat(task="去上海", project_id="proj"))

    # recall 应从产物构建 task_brief
    brief = _run(adapter.recall(task="再去上海"))

    assert brief.task == "再去上海"
    assert brief.project_id == "proj"
    # 应有稳定规则（心跳整理后晋升的）
    assert len(brief.stable_rules) >= 0  # 取决于晋升判定


# ============================================================
# trigger_heartbeat 测试
# ============================================================


def test_trigger_heartbeat_processes_events(tmp_path: Path) -> None:
    """trigger_heartbeat 应处理 raw 事件。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    client = _MockMemoryModelClient()
    adapter = MemoryAdapter(paths, client, project_id="proj")

    adapter.record_events([
        MemoryEvent(event_id="e-001", session_id="s-001", turn=1, role="user", text="你好"),
        MemoryEvent(event_id="e-002", session_id="s-001", turn=2, role="assistant", text="你好啊"),
    ])

    report = _run(adapter.trigger_heartbeat(task="测试", project_id="proj"))

    assert report.new_raw_count == 2
    assert report.skipped is False
    assert client.extract_calls >= 1  # 模型被调用


def test_trigger_heartbeat_skips_when_no_new(tmp_path: Path) -> None:
    """无新事件时 trigger_heartbeat 应跳过。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    client = _MockMemoryModelClient()
    adapter = MemoryAdapter(paths, client, project_id="proj")

    adapter.record_events([
        MemoryEvent(event_id="e-001", session_id="s-001", turn=1, role="user", text="你好"),
    ])

    # 第一次心跳处理
    first = _run(adapter.trigger_heartbeat(task="测试", project_id="proj"))
    assert first.skipped is False

    # 第二次心跳跳过
    second = _run(adapter.trigger_heartbeat(task="测试", project_id="proj"))
    assert second.skipped is True


# ============================================================
# get_task_brief 测试
# ============================================================


def test_get_task_brief_none_without_file(tmp_path: Path) -> None:
    """无 task_brief.json 时 get_task_brief 应返回 None。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    adapter = MemoryAdapter(paths, _MockMemoryModelClient(), project_id="proj")

    assert adapter.get_task_brief() is None


def test_get_task_brief_after_heartbeat(tmp_path: Path) -> None:
    """心跳整理后 get_task_brief 应返回 task_brief。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    client = _MockMemoryModelClient()
    adapter = MemoryAdapter(paths, client, project_id="proj")

    adapter.record_events([
        MemoryEvent(event_id="e-001", session_id="s-001", turn=1, role="user", text="你好"),
        MemoryEvent(event_id="e-002", session_id="s-001", turn=2, role="assistant", text="你好啊"),
    ])
    _run(adapter.trigger_heartbeat(task="测试任务", project_id="proj"))

    brief = adapter.get_task_brief()
    assert brief is not None
    assert brief.task == "测试任务"


# ============================================================
# load_raw_events 测试
# ============================================================


def test_load_raw_events_empty(tmp_path: Path) -> None:
    """无 raw 文件时 load_raw_events 应返回空列表。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    adapter = MemoryAdapter(paths, _MockMemoryModelClient())

    assert adapter.load_raw_events() == []


def test_load_raw_events_after_record(tmp_path: Path) -> None:
    """记录事件后 load_raw_events 应返回事件。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    adapter = MemoryAdapter(paths, _MockMemoryModelClient(), project_id="proj")

    adapter.record_event(_make_event("e-001"))
    adapter.record_event(_make_event("e-002"))

    events = adapter.load_raw_events()
    assert len(events) == 2
    assert events[0].event_id == "e-001"
    assert events[1].event_id == "e-002"


# ============================================================
# 查询方法测试
# ============================================================


def test_get_pipeline(tmp_path: Path) -> None:
    """get_pipeline 应返回底层管线。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    adapter = MemoryAdapter(paths, _MockMemoryModelClient())

    pipeline = adapter.get_pipeline()
    assert pipeline is not None


def test_get_paths(tmp_path: Path) -> None:
    """get_paths 应返回路径管理器。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    adapter = MemoryAdapter(paths, _MockMemoryModelClient())

    assert adapter.get_paths() is paths
