"""心跳整理器测试用例。

覆盖 src/memory/heartbeat.py 的主要功能：
- HeartbeatReport 序列化
- HeartbeatState 读写
- HeartbeatRunner 增量整理
- 无新事件时跳过（短路优化）
- 自适应间隔
- 首次心跳全量处理、第二次跳过

使用 mock MemoryModelClient，不依赖真实 API。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from src.memory.heartbeat import HeartbeatReport, HeartbeatRunner, HeartbeatState
from src.memory.io_utils import MemoryPaths, read_json, read_jsonl
from src.memory.pipeline import MemoryPipeline
from src.memory.types import HeartbeatStateData


# ============================================================
# 测试辅助
# ============================================================


class _MockMemoryModelClient:
    """模拟记忆模型客户端。"""

    def __init__(self) -> None:
        self.extract_calls: list[list[dict[str, Any]]] = []
        self.merge_calls: list[list[dict[str, Any]]] = []

    async def extract_session_memories(
        self, session_events: list[dict[str, Any]]
    ) -> dict[str, Any]:
        self.extract_calls.append(session_events)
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
        self.merge_calls.append(candidates)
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


def _make_events() -> list[dict[str, Any]]:
    """构造测试事件。"""
    return [
        {
            "event_id": "e-001",
            "project_id": "proj",
            "session_id": "s-001",
            "turn": 1,
            "role": "user",
            "text": "你好",
            "tool": None,
            "status": None,
        },
        {
            "event_id": "e-002",
            "project_id": "proj",
            "session_id": "s-001",
            "turn": 2,
            "role": "assistant",
            "text": "你好啊",
            "tool": None,
            "status": None,
        },
    ]


# ============================================================
# HeartbeatReport 测试
# ============================================================


def test_heartbeat_report_defaults() -> None:
    """HeartbeatReport 默认值应为 0 与 900 秒。"""
    report = HeartbeatReport()
    assert report.new_raw_count == 0
    assert report.processed_event_count == 0
    assert report.steps_ran == []
    assert report.next_interval_seconds == 900
    assert report.skipped is False


def test_heartbeat_report_to_dict() -> None:
    """to_dict 应与 scripts/06 的 last_report 格式兼容。"""
    report = HeartbeatReport(
        new_raw_count=5,
        processed_event_count=10,
        steps_ran=["consolidate", "promote_semantic"],
        next_interval_seconds=300,
    )
    data = report.to_dict()
    assert data["new_raw_count"] == 5
    assert data["processed_event_count"] == 10
    assert data["next_interval_seconds"] == 300
    # to_dict 不应包含 skipped 与 reason（兼容 scripts/06）
    assert "skipped" not in data
    assert "reason" not in data


# ============================================================
# HeartbeatState 测试
# ============================================================


def test_heartbeat_state_load_empty(tmp_path: Path) -> None:
    """无状态文件时 load 应返回初始状态。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    state = HeartbeatState(paths)
    data = state.load()
    assert data.processed_event_ids == []
    assert data.last_report == {}


def test_heartbeat_state_save_and_load(tmp_path: Path) -> None:
    """save 后 load 应一致。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    state = HeartbeatState(paths)
    original = HeartbeatStateData(
        processed_event_ids=["e-001", "e-002"],
        last_report={"new_raw_count": 2, "next_interval_seconds": 300},
    )
    state.save(original)

    loaded = state.load()
    assert loaded.processed_event_ids == ["e-001", "e-002"]
    assert loaded.last_report["new_raw_count"] == 2


# ============================================================
# HeartbeatRunner 测试
# ============================================================


def test_heartbeat_first_run_processes_all(tmp_path: Path) -> None:
    """首次心跳应处理所有 raw 事件。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    client = _MockMemoryModelClient()
    pipeline = MemoryPipeline(paths, client)
    pipeline.collect_raw(_make_events())
    runner = HeartbeatRunner(
        paths, pipeline, task="测试任务", project_id="proj"
    )

    report = _run(runner.run_once())

    assert report.new_raw_count == 2
    assert report.processed_event_count == 2
    assert report.skipped is False
    assert "consolidate" in report.steps_ran
    assert "promote_semantic" in report.steps_ran
    assert "build_working_memory" in report.steps_ran


def test_heartbeat_second_run_skips(tmp_path: Path) -> None:
    """第二次心跳无新事件应跳过整理。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    client = _MockMemoryModelClient()
    pipeline = MemoryPipeline(paths, client)
    pipeline.collect_raw(_make_events())
    runner = HeartbeatRunner(
        paths, pipeline, task="测试任务", project_id="proj"
    )

    first = _run(runner.run_once())
    second = _run(runner.run_once())

    assert first.skipped is False
    assert second.skipped is True
    assert second.reason == "no_new_raw_events"
    assert second.new_raw_count == 0
    assert second.steps_ran == []


def test_heartbeat_adaptive_interval(tmp_path: Path) -> None:
    """自适应间隔应根据新事件数量调整。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    client = _MockMemoryModelClient()
    pipeline = MemoryPipeline(paths, client)
    pipeline.collect_raw(_make_events())
    runner = HeartbeatRunner(
        paths, pipeline, task="测试任务", project_id="proj"
    )

    report = _run(runner.run_once())
    # 2 个新事件 → 300 秒
    assert report.next_interval_seconds == 300


def test_heartbeat_adaptive_interval_high_frequency() -> None:
    """>= 10 个新事件应 60 秒。"""
    assert HeartbeatRunner._adaptive_interval(10) == 60
    assert HeartbeatRunner._adaptive_interval(20) == 60


def test_heartbeat_adaptive_interval_medium_frequency() -> None:
    """1-9 个新事件应 300 秒。"""
    assert HeartbeatRunner._adaptive_interval(1) == 300
    assert HeartbeatRunner._adaptive_interval(9) == 300


def test_heartbeat_adaptive_interval_low_frequency() -> None:
    """0 个新事件应 900 秒。"""
    assert HeartbeatRunner._adaptive_interval(0) == 900


def test_heartbeat_writes_state_file(tmp_path: Path) -> None:
    """心跳应写入 heartbeat_state.json。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    client = _MockMemoryModelClient()
    pipeline = MemoryPipeline(paths, client)
    pipeline.collect_raw(_make_events())
    runner = HeartbeatRunner(
        paths, pipeline, task="测试", project_id="proj"
    )

    _run(runner.run_once())

    assert paths.heartbeat_state_path.is_file()
    state_data = read_json(paths.heartbeat_state_path)
    assert "processed_event_ids" in state_data
    assert "last_report" in state_data
    assert len(state_data["processed_event_ids"]) == 2


def test_heartbeat_no_raw_events(tmp_path: Path) -> None:
    """无 raw 事件时心跳应返回空报告。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    client = _MockMemoryModelClient()
    pipeline = MemoryPipeline(paths, client)
    runner = HeartbeatRunner(paths, pipeline)

    report = _run(runner.run_once())

    assert report.new_raw_count == 0
    assert report.skipped is True


def test_heartbeat_incremental_processing(tmp_path: Path) -> None:
    """增量处理：新增事件后心跳应只处理新事件。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    client = _MockMemoryModelClient()
    pipeline = MemoryPipeline(paths, client)
    # 初始 2 个事件
    pipeline.collect_raw(_make_events())
    runner = HeartbeatRunner(
        paths, pipeline, task="测试", project_id="proj"
    )

    first = _run(runner.run_once())
    assert first.new_raw_count == 2

    # 追加 1 个新事件
    existing = read_jsonl(paths.raw_events_path)
    existing.append({
        "event_id": "e-003",
        "project_id": "proj",
        "session_id": "s-002",
        "turn": 1,
        "role": "user",
        "text": "新事件",
        "tool": None,
        "status": None,
    })
    from src.memory.io_utils import write_jsonl
    write_jsonl(paths.raw_events_path, existing)

    second = _run(runner.run_once())
    assert second.new_raw_count == 1
    assert second.processed_event_count == 3
    assert second.skipped is False
