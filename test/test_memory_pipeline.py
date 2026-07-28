"""四层整理管线测试用例。

覆盖 src/memory/pipeline.py 的主要功能：
- MemoryPipeline 四阶段（collect_raw / consolidate / promote_semantic / build_working_memory）
- promotion_reason 晋升判定（代码层）
- score_by_keywords / score_by_overlap 打分
- run_full_pipeline 一键跑通
- 产物字段格式与 scripts/ 一致
- 加载方法（load_task_brief / load_semantic_rules / load_consolidated_sessions）

使用 mock MemoryModelClient，不依赖真实 API。
使用 asyncio.run() 避免引入 pytest-asyncio 依赖。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from src.memory.io_utils import MemoryPaths, read_json, read_jsonl
from src.memory.pipeline import (
    MemoryPipeline,
    PipelineResult,
    promotion_reason,
    score_by_keywords,
    score_by_overlap,
)
from src.memory.types import (
    CandidateMemory,
    ConsolidatedSession,
    KeptCandidate,
    MemoryModelClient,
    RawEvent,
    SemanticRule,
    TaskBrief,
)


# ============================================================
# 测试辅助：mock 模型客户端
# ============================================================


class _MockMemoryModelClient:
    """模拟记忆模型客户端（用于测试）。

    不依赖真实 API，返回预设的抽取与合并结果。
    """

    def __init__(
        self,
        extraction_result: dict[str, Any] | None = None,
        merge_result: list[dict[str, Any]] | None = None,
    ) -> None:
        self._extraction_result = extraction_result or {
            "episode_summary": "测试会话摘要",
            "memory_items": [
                {
                    "type": "fact",
                    "statement": "测试事实",
                    "supported_event_ids": [],
                    "durable": False,
                }
            ],
        }
        self._merge_result = merge_result or []
        self.extract_calls: list[list[dict[str, Any]]] = []
        self.merge_calls: list[list[dict[str, Any]]] = []

    async def extract_session_memories(
        self, session_events: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """模拟抽取。"""
        self.extract_calls.append(session_events)
        return self._extraction_result

    async def merge_candidates(
        self, candidates: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """模拟合并。"""
        self.merge_calls.append(candidates)
        return self._merge_result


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


def _make_test_events() -> list[dict[str, Any]]:
    """构造测试用 raw 事件（2 个会话，每会话 2 个事件）。"""
    return [
        {
            "event_id": "e-001",
            "project_id": "proj",
            "session_id": "s-001",
            "turn": 1,
            "role": "user",
            "text": "我要去上海",
            "tool": None,
            "status": None,
        },
        {
            "event_id": "e-002",
            "project_id": "proj",
            "session_id": "s-001",
            "turn": 2,
            "role": "assistant",
            "text": "好的，帮你规划",
            "tool": "search",
            "status": "success",
        },
        {
            "event_id": "e-003",
            "project_id": "proj",
            "session_id": "s-002",
            "turn": 1,
            "role": "user",
            "text": "再去一次上海",
            "tool": None,
            "status": None,
        },
        {
            "event_id": "e-004",
            "project_id": "proj",
            "session_id": "s-002",
            "turn": 2,
            "role": "assistant",
            "text": "好的",
            "tool": "search",
            "status": "failed",
        },
    ]


# ============================================================
# promotion_reason 测试
# ============================================================


def test_promotion_reason_repeated_across_sessions() -> None:
    """跨 2 个会话应判定 repeated_across_sessions。"""
    members = [
        {"session_id": "s-001", "durable": False},
        {"session_id": "s-002", "durable": False},
    ]
    reason = promotion_reason("fact", members, [], {})
    assert reason == "repeated_across_sessions"


def test_promotion_reason_tool_failure_evidence() -> None:
    """有失败事件应判定 tool_failure_evidence。"""
    members = [{"session_id": "s-001", "durable": False}]
    event_by_id = {"e-001": {"status": "failed"}}
    reason = promotion_reason("fact", members, ["e-001"], event_by_id)
    assert reason == "tool_failure_evidence"


def test_promotion_reason_explicit_user_instruction() -> None:
    """user_preference + durable 应判定 explicit_user_instruction。"""
    members = [{"session_id": "s-001", "durable": True}]
    reason = promotion_reason("user_preference", members, [], {})
    assert reason == "explicit_user_instruction"


def test_promotion_reason_none() -> None:
    """证据不足应返回 None。"""
    members = [{"session_id": "s-001", "durable": False}]
    reason = promotion_reason("fact", members, [], {})
    assert reason is None


def test_promotion_reason_repeated_takes_priority() -> None:
    """repeated_across_sessions 优先于 tool_failure_evidence。"""
    members = [
        {"session_id": "s-001", "durable": False},
        {"session_id": "s-002", "durable": False},
    ]
    event_by_id = {"e-001": {"status": "failed"}}
    reason = promotion_reason("fact", members, ["e-001"], event_by_id)
    assert reason == "repeated_across_sessions"


# ============================================================
# 打分函数测试
# ============================================================


def test_score_by_keywords_both_match() -> None:
    """关键词在 text 和 query 都出现应 +2。"""
    score = score_by_keywords("上海迪士尼", "去迪士尼", ["迪士尼"])
    assert score == 2


def test_score_by_keywords_text_only() -> None:
    """关键词只在 text 出现应 +1。"""
    score = score_by_keywords("上海迪士尼", "去北京", ["迪士尼"])
    assert score == 1


def test_score_by_keywords_no_match() -> None:
    """无匹配应返回 0。"""
    score = score_by_keywords("上海", "北京", ["迪士尼"])
    assert score == 0


def test_score_by_overlap_english() -> None:
    """英文词重叠应计分。"""
    score = score_by_overlap("rest api design", "rest api implementation")
    assert score >= 2  # "rest" + "api"


def test_score_by_overlap_chinese() -> None:
    """中文 2-gram 重叠应计分。"""
    score = score_by_overlap("上海行程", "上海旅游")
    assert score >= 1  # "上海"


def test_score_by_overlap_no_match() -> None:
    """无重叠应返回 0。"""
    score = score_by_overlap("abc", "xyz")
    assert score == 0


# ============================================================
# MemoryPipeline.collect_raw 测试
# ============================================================


def test_collect_raw_writes_files(tmp_path: Path) -> None:
    """collect_raw 应写入 raw_events.jsonl 和 event_index.jsonl。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    pipeline = MemoryPipeline(paths, _MockMemoryModelClient())
    events = _make_test_events()

    raw_events = pipeline.collect_raw(events)

    assert len(raw_events) == 4
    assert paths.raw_events_path.is_file()
    assert paths.event_index_path.is_file()
    # 两个文件内容应一致
    raw_rows = read_jsonl(paths.raw_events_path)
    index_rows = read_jsonl(paths.event_index_path)
    assert raw_rows == index_rows
    assert len(raw_rows) == 4


def test_collect_raw_field_format(tmp_path: Path) -> None:
    """collect_raw 产物字段应与 scripts/ 一致。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    pipeline = MemoryPipeline(paths, _MockMemoryModelClient())
    events = _make_test_events()

    pipeline.collect_raw(events)
    rows = read_jsonl(paths.raw_events_path)
    row = rows[0]
    assert "event_id" in row
    assert "project_id" in row
    assert "session_id" in row
    assert "turn" in row
    assert "role" in row
    assert "tool" in row
    assert "status" in row
    assert "text" in row


# ============================================================
# MemoryPipeline.consolidate 测试
# ============================================================


def test_consolidate_writes_files(tmp_path: Path) -> None:
    """consolidate 应写入 consolidated_sessions.jsonl 和 candidate_memories.jsonl。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    extraction = {
        "episode_summary": "上海行程规划",
        "memory_items": [
            {
                "type": "user_preference",
                "statement": "用户偏好高铁",
                "supported_event_ids": ["e-001"],
                "durable": True,
            }
        ],
    }
    client = _MockMemoryModelClient(extraction_result=extraction)
    pipeline = MemoryPipeline(paths, client)
    pipeline.collect_raw(_make_test_events())

    consolidated, candidates = _run(pipeline.consolidate())

    assert len(consolidated) == 2  # 2 个会话
    assert len(candidates) == 2  # 每会话 1 个候选
    assert paths.consolidated_sessions_path.is_file()
    assert paths.candidate_memories_path.is_file()
    # 模型应被调用 2 次（每会话一次）
    assert len(client.extract_calls) == 2


def test_consolidate_candidate_id_format(tmp_path: Path) -> None:
    """candidate_id 格式应为 '<session_id>#<idx>'。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    extraction = {
        "episode_summary": "摘要",
        "memory_items": [
            {"type": "fact", "statement": "事实1", "supported_event_ids": [], "durable": False},
            {"type": "fact", "statement": "事实2", "supported_event_ids": [], "durable": False},
        ],
    }
    client = _MockMemoryModelClient(extraction_result=extraction)
    pipeline = MemoryPipeline(paths, client)
    pipeline.collect_raw(_make_test_events())

    _run(pipeline.consolidate())

    candidates = read_jsonl(paths.candidate_memories_path)
    # 第一个会话的第一个候选 id 应为 "s-001#0"
    assert any(c["candidate_id"] == "s-001#0" for c in candidates)
    assert any(c["candidate_id"] == "s-001#1" for c in candidates)


def test_consolidate_raises_without_raw(tmp_path: Path) -> None:
    """无 raw_events.jsonl 时 consolidate 应抛 FileNotFoundError。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    pipeline = MemoryPipeline(paths, _MockMemoryModelClient())

    with pytest.raises(FileNotFoundError, match="raw_events.jsonl"):
        _run(pipeline.consolidate())


# ============================================================
# MemoryPipeline.promote_semantic 测试
# ============================================================


def test_promote_semantic_repeated_across_sessions(tmp_path: Path) -> None:
    """跨会话候选应晋升为 semantic_rule。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    extraction = {
        "episode_summary": "摘要",
        "memory_items": [
            {"type": "fact", "statement": "用户偏好高铁", "supported_event_ids": [], "durable": False},
        ],
    }
    # 合并结果：两个候选取自不同会话，合并为一条
    merge_result = [
        {
            "statement": "用户偏好高铁出行",
            "type": "fact",
            "member_ids": ["s-001#0", "s-002#0"],
        }
    ]
    client = _MockMemoryModelClient(
        extraction_result=extraction, merge_result=merge_result
    )
    pipeline = MemoryPipeline(paths, client)
    pipeline.collect_raw(_make_test_events())
    _run(pipeline.consolidate())

    semantic, kept = _run(pipeline.promote_semantic())

    assert len(semantic) == 1
    assert len(kept) == 0
    assert semantic[0].promotion_reason == "repeated_across_sessions"
    assert semantic[0].rule_id == "rule_001"
    assert paths.semantic_rules_path.is_file()
    assert paths.kept_candidates_path.is_file()
    assert paths.promotion_report_path.is_file()


def test_promote_semantic_kept_when_no_evidence(tmp_path: Path) -> None:
    """证据不足的候选应进入 kept_candidates。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    extraction = {
        "episode_summary": "摘要",
        "memory_items": [
            {"type": "fact", "statement": "单次事实", "supported_event_ids": [], "durable": False},
        ],
    }
    # 只有一个会话的一个候选，无跨会话、无失败、无 durable
    merge_result = [
        {
            "statement": "单次事实",
            "type": "fact",
            "member_ids": ["s-001#0"],
        }
    ]
    client = _MockMemoryModelClient(
        extraction_result=extraction, merge_result=merge_result
    )
    pipeline = MemoryPipeline(paths, client)
    # 只用一个会话的事件
    events = [_make_test_events()[0], _make_test_events()[1]]
    pipeline.collect_raw(events)
    _run(pipeline.consolidate())

    semantic, kept = _run(pipeline.promote_semantic())

    assert len(semantic) == 0
    assert len(kept) == 1
    assert kept[0].reason == "not_enough_evidence"


def test_promote_semantic_promotion_report(tmp_path: Path) -> None:
    """晋升报告应含 semantic_count 与 kept_count。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    extraction = {
        "episode_summary": "摘要",
        "memory_items": [
            {"type": "user_preference", "statement": "偏好", "supported_event_ids": [], "durable": True},
        ],
    }
    merge_result = [
        {"statement": "偏好", "type": "user_preference", "member_ids": ["s-001#0"]},
    ]
    client = _MockMemoryModelClient(
        extraction_result=extraction, merge_result=merge_result
    )
    pipeline = MemoryPipeline(paths, client)
    events = [_make_test_events()[0], _make_test_events()[1]]
    pipeline.collect_raw(events)
    _run(pipeline.consolidate())
    _run(pipeline.promote_semantic())

    report = read_json(paths.promotion_report_path)
    assert report["semantic_count"] == 1
    assert report["kept_count"] == 0
    assert len(report["rules"]) == 1


def test_promote_semantic_rule_id_incremental(tmp_path: Path) -> None:
    """rule_id 应全局递增（rule_001, rule_002...）。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    extraction = {
        "episode_summary": "摘要",
        "memory_items": [
            {"type": "fact", "statement": "事实1", "supported_event_ids": [], "durable": False},
            {"type": "fact", "statement": "事实2", "supported_event_ids": [], "durable": False},
        ],
    }
    merge_result = [
        {"statement": "事实1", "type": "fact", "member_ids": ["s-001#0", "s-002#0"]},
        {"statement": "事实2", "type": "fact", "member_ids": ["s-001#1", "s-002#1"]},
    ]
    client = _MockMemoryModelClient(
        extraction_result=extraction, merge_result=merge_result
    )
    pipeline = MemoryPipeline(paths, client)
    pipeline.collect_raw(_make_test_events())
    _run(pipeline.consolidate())
    semantic, _ = _run(pipeline.promote_semantic())

    assert len(semantic) == 2
    assert semantic[0].rule_id == "rule_001"
    assert semantic[1].rule_id == "rule_002"


# ============================================================
# MemoryPipeline.build_working_memory 测试
# ============================================================


def test_build_working_memory_writes_task_brief(tmp_path: Path) -> None:
    """build_working_memory 应写入 task_brief.json。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    extraction = {
        "episode_summary": "上海行程规划",
        "memory_items": [
            {"type": "user_preference", "statement": "偏好高铁", "supported_event_ids": [], "durable": True},
        ],
    }
    merge_result = [
        {"statement": "偏好高铁", "type": "user_preference", "member_ids": ["s-001#0"]},
    ]
    client = _MockMemoryModelClient(
        extraction_result=extraction, merge_result=merge_result
    )
    pipeline = MemoryPipeline(paths, client)
    pipeline.collect_raw(_make_test_events())
    _run(pipeline.consolidate())
    _run(pipeline.promote_semantic())

    brief = pipeline.build_working_memory("去上海", "proj")

    assert brief.task == "去上海"
    assert brief.project_id == "proj"
    assert len(brief.stable_rules) == 1
    assert paths.task_brief_path.is_file()
    # task_brief.json 应可被加载
    data = read_json(paths.task_brief_path)
    assert data["task"] == "去上海"


def test_build_working_memory_top_k(tmp_path: Path) -> None:
    """top_k 应限制 selected_episodes 数量。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    extraction = {
        "episode_summary": "上海行程",
        "memory_items": [],
    }
    client = _MockMemoryModelClient(extraction_result=extraction)
    pipeline = MemoryPipeline(paths, client)
    pipeline.collect_raw(_make_test_events())
    _run(pipeline.consolidate())
    _run(pipeline.promote_semantic())

    brief = pipeline.build_working_memory("上海", "proj", top_k=1)
    assert len(brief.selected_episodes) <= 1


def test_build_working_memory_raises_without_semantic(tmp_path: Path) -> None:
    """无 semantic_rules.jsonl 时应抛 FileNotFoundError。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    pipeline = MemoryPipeline(paths, _MockMemoryModelClient())

    with pytest.raises(FileNotFoundError, match="semantic_rules.jsonl"):
        pipeline.build_working_memory("任务", "proj")


# ============================================================
# MemoryPipeline.run_full_pipeline 测试
# ============================================================


def test_run_full_pipeline(tmp_path: Path) -> None:
    """run_full_pipeline 应一键跑通四层。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    extraction = {
        "episode_summary": "上海行程规划",
        "memory_items": [
            {"type": "user_preference", "statement": "偏好高铁", "supported_event_ids": [], "durable": True},
        ],
    }
    merge_result = [
        {"statement": "偏好高铁", "type": "user_preference", "member_ids": ["s-001#0"]},
    ]
    client = _MockMemoryModelClient(
        extraction_result=extraction, merge_result=merge_result
    )
    pipeline = MemoryPipeline(paths, client)

    result = _run(
        pipeline.run_full_pipeline(
            _make_test_events(),
            task="去上海",
            project_id="proj",
            clean_dir=True,
        )
    )

    assert result.raw_count == 4
    assert result.consolidated_count == 2
    assert result.candidate_count == 2
    assert result.semantic_count == 1
    assert result.task_brief is not None
    assert len(result.paths) == 8


def test_run_full_pipeline_clean_dir(tmp_path: Path) -> None:
    """clean_dir=True 应清空 memory_dir 后再运行。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    paths.ensure_dirs()
    # 预先写入一个文件
    (paths.memory_dir / "old.txt").write_text("旧文件", encoding="utf-8")

    extraction = {
        "episode_summary": "摘要",
        "memory_items": [],
    }
    client = _MockMemoryModelClient(extraction_result=extraction)
    pipeline = MemoryPipeline(paths, client)

    _run(
        pipeline.run_full_pipeline(
            _make_test_events(),
            task="任务",
            project_id="proj",
            clean_dir=True,
        )
    )

    # 旧文件应被清除
    assert not (paths.memory_dir / "old.txt").exists()


# ============================================================
# 加载方法测试
# ============================================================


def test_load_task_brief_none(tmp_path: Path) -> None:
    """无 task_brief 时 load_task_brief 应返回 None。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    pipeline = MemoryPipeline(paths, _MockMemoryModelClient())
    assert pipeline.load_task_brief() is None


def test_load_semantic_rules_empty(tmp_path: Path) -> None:
    """无 semantic_rules 时 load_semantic_rules 应返回空列表。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    pipeline = MemoryPipeline(paths, _MockMemoryModelClient())
    assert pipeline.load_semantic_rules() == []


def test_load_consolidated_sessions_empty(tmp_path: Path) -> None:
    """无 consolidated 时 load_consolidated_sessions 应返回空列表。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    pipeline = MemoryPipeline(paths, _MockMemoryModelClient())
    assert pipeline.load_consolidated_sessions() == []
