"""记忆层数据结构测试用例。

覆盖 src/memory/types.py 的主要功能：
- MemoryLayer / PromotionReason / SemanticKind 枚举
- RawEvent 序列化与反序列化
- ConsolidatedSession / CandidateMemory 序列化
- SemanticRule / KeptCandidate 序列化
- TaskBrief 序列化与 to_prompt_section
- HeartbeatStateData 序列化
- MemoryEvent 转 RawEvent
- SEMANTIC_KIND_BY_TYPE 映射
"""

from __future__ import annotations

import pytest

from src.memory.types import (
    SEMANTIC_KIND_BY_TYPE,
    CandidateMemory,
    ConsolidatedSession,
    HeartbeatStateData,
    KeptCandidate,
    MemoryEvent,
    MemoryLayer,
    PromotionReason,
    RawEvent,
    SemanticKind,
    SemanticRule,
    TaskBrief,
)


# ============================================================
# 枚举测试
# ============================================================


def test_memory_layer_values() -> None:
    """MemoryLayer 应有四个层。"""
    assert MemoryLayer.RAW.value == "raw"
    assert MemoryLayer.CONSOLIDATED.value == "consolidated"
    assert MemoryLayer.SEMANTIC.value == "semantic"
    assert MemoryLayer.WORKING.value == "working"


def test_promotion_reason_values() -> None:
    """PromotionReason 应有三个原因。"""
    assert PromotionReason.REPEATED_ACROSS_SESSIONS.value == "repeated_across_sessions"
    assert PromotionReason.TOOL_FAILURE_EVIDENCE.value == "tool_failure_evidence"
    assert PromotionReason.EXPLICIT_USER_INSTRUCTION.value == "explicit_user_instruction"


def test_semantic_kind_values() -> None:
    """SemanticKind 应有三个类型。"""
    assert SemanticKind.USER_PREFERENCE_RULE.value == "user_preference_rule"
    assert SemanticKind.PROJECT_RULE.value == "project_rule"
    assert SemanticKind.STABLE_FACT.value == "stable_fact"


def test_semantic_kind_by_type_mapping() -> None:
    """SEMANTIC_KIND_BY_TYPE 映射应与 scripts/ 一致。"""
    assert SEMANTIC_KIND_BY_TYPE["user_preference"] == "user_preference_rule"
    assert SEMANTIC_KIND_BY_TYPE["lesson"] == "project_rule"
    assert SEMANTIC_KIND_BY_TYPE["fact"] == "stable_fact"


# ============================================================
# RawEvent 测试
# ============================================================


def test_raw_event_defaults() -> None:
    """RawEvent 默认 tool/status 应为 None。"""
    event = RawEvent(
        event_id="e-001",
        project_id="proj",
        session_id="s-001",
        turn=1,
        role="user",
        text="你好",
    )
    assert event.tool is None
    assert event.status is None


def test_raw_event_to_dict_field_order() -> None:
    """RawEvent.to_dict 字段应与 scripts/ 一致。"""
    event = RawEvent(
        event_id="e-001",
        project_id="proj",
        session_id="s-001",
        turn=1,
        role="user",
        text="你好",
        tool="search",
        status="success",
    )
    data = event.to_dict()
    # 字段应全部存在
    assert data["event_id"] == "e-001"
    assert data["project_id"] == "proj"
    assert data["session_id"] == "s-001"
    assert data["turn"] == 1
    assert data["role"] == "user"
    assert data["tool"] == "search"
    assert data["status"] == "success"
    assert data["text"] == "你好"


def test_raw_event_roundtrip() -> None:
    """RawEvent 应支持 to_dict / from_dict 往返。"""
    original = RawEvent(
        event_id="e-001",
        project_id="proj",
        session_id="s-001",
        turn=1,
        role="assistant",
        text="我来帮你",
        tool="file_read",
        status="failed",
    )
    data = original.to_dict()
    restored = RawEvent.from_dict(data)
    assert restored == original


# ============================================================
# ConsolidatedSession 测试
# ============================================================


def test_consolidated_session_to_dict() -> None:
    """ConsolidatedSession.to_dict 字段应与 scripts/ 一致。"""
    session = ConsolidatedSession(
        project_id="proj",
        session_id="s-001",
        summary="测试摘要",
        source_event_ids=["e-001", "e-002"],
        candidate_count=2,
    )
    data = session.to_dict()
    assert data["project_id"] == "proj"
    assert data["session_id"] == "s-001"
    assert data["summary"] == "测试摘要"
    assert data["source_event_ids"] == ["e-001", "e-002"]
    assert data["candidate_count"] == 2


def test_consolidated_session_roundtrip() -> None:
    """ConsolidatedSession 应支持往返。"""
    original = ConsolidatedSession(
        project_id="proj",
        session_id="s-001",
        summary="摘要",
        source_event_ids=["e-001"],
        candidate_count=1,
    )
    restored = ConsolidatedSession.from_dict(original.to_dict())
    assert restored == original


# ============================================================
# CandidateMemory 测试
# ============================================================


def test_candidate_memory_to_dict() -> None:
    """CandidateMemory.to_dict 字段应与 scripts/ 一致。"""
    candidate = CandidateMemory(
        candidate_id="s-001#0",
        project_id="proj",
        session_id="s-001",
        type="user_preference",
        statement="用户偏好高铁",
        durable=True,
        supported_event_ids=["e-001"],
    )
    data = candidate.to_dict()
    assert data["candidate_id"] == "s-001#0"
    assert data["type"] == "user_preference"
    assert data["statement"] == "用户偏好高铁"
    assert data["durable"] is True
    assert data["supported_event_ids"] == ["e-001"]


def test_candidate_memory_roundtrip() -> None:
    """CandidateMemory 应支持往返。"""
    original = CandidateMemory(
        candidate_id="s-001#0",
        project_id="proj",
        session_id="s-001",
        type="fact",
        statement="事实",
        durable=False,
        supported_event_ids=["e-001", "e-002"],
    )
    restored = CandidateMemory.from_dict(original.to_dict())
    assert restored == original


# ============================================================
# SemanticRule 测试
# ============================================================


def test_semantic_rule_to_dict() -> None:
    """SemanticRule.to_dict 字段应与 scripts/ 一致。"""
    rule = SemanticRule(
        rule_id="rule_001",
        project_id="proj",
        kind="user_preference_rule",
        rule="用户偏好高铁出行",
        promotion_reason="repeated_across_sessions",
        supporting_event_ids=["e-001", "e-003"],
        supporting_sessions=["s-001", "s-002"],
        derived_from=[
            {"session_id": "s-001", "summary": "会话1"},
            {"session_id": "s-002", "summary": "会话2"},
        ],
    )
    data = rule.to_dict()
    assert data["rule_id"] == "rule_001"
    assert data["kind"] == "user_preference_rule"
    assert data["promotion_reason"] == "repeated_across_sessions"
    assert data["supporting_sessions"] == ["s-001", "s-002"]
    assert len(data["derived_from"]) == 2


def test_semantic_rule_roundtrip() -> None:
    """SemanticRule 应支持往返。"""
    original = SemanticRule(
        rule_id="rule_001",
        project_id="proj",
        kind="project_rule",
        rule="规则",
        promotion_reason="tool_failure_evidence",
        supporting_event_ids=["e-001"],
        supporting_sessions=["s-001"],
        derived_from=[{"session_id": "s-001", "summary": "摘要"}],
    )
    restored = SemanticRule.from_dict(original.to_dict())
    assert restored == original


# ============================================================
# KeptCandidate 测试
# ============================================================


def test_kept_candidate_to_dict() -> None:
    """KeptCandidate.to_dict 字段应与 scripts/ 一致。"""
    kept = KeptCandidate(
        project_id="proj",
        statement="未确认的候选",
        member_ids=["s-001#0"],
        reason="not_enough_evidence",
    )
    data = kept.to_dict()
    assert data["project_id"] == "proj"
    assert data["statement"] == "未确认的候选"
    assert data["member_ids"] == ["s-001#0"]
    assert data["reason"] == "not_enough_evidence"


# ============================================================
# TaskBrief 测试
# ============================================================


def test_task_brief_to_dict() -> None:
    """TaskBrief.to_dict 字段应与 scripts/ 一致。"""
    brief = TaskBrief(
        task="带5岁女儿去上海",
        project_id="travel-agent",
        stable_rules=[
            {
                "rule_id": "rule_001",
                "kind": "user_preference_rule",
                "rule": "用户偏好高铁",
                "promotion_reason": "repeated_across_sessions",
            }
        ],
        selected_episodes=[
            {"session_id": "s-001", "summary": "上海行程"}
        ],
        source_files=["memory/semantic_rules.jsonl", "memory/consolidated_sessions.jsonl"],
    )
    data = brief.to_dict()
    assert data["task"] == "带5岁女儿去上海"
    assert data["project_id"] == "travel-agent"
    assert len(data["stable_rules"]) == 1
    assert len(data["selected_episodes"]) == 1
    assert len(data["source_files"]) == 2


def test_task_brief_roundtrip() -> None:
    """TaskBrief 应支持往返。"""
    original = TaskBrief(
        task="任务",
        project_id="proj",
        stable_rules=[{"rule_id": "r1", "kind": "k", "rule": "规则", "promotion_reason": "p"}],
        selected_episodes=[{"session_id": "s1", "summary": "摘要"}],
        source_files=["a.jsonl"],
    )
    restored = TaskBrief.from_dict(original.to_dict())
    assert restored.task == original.task
    assert restored.project_id == original.project_id
    assert len(restored.stable_rules) == 1


def test_task_brief_to_prompt_section() -> None:
    """to_prompt_section 应包含任务、规则与片段。"""
    brief = TaskBrief(
        task="实现 API",
        project_id="proj",
        stable_rules=[{"rule_id": "r1", "kind": "project_rule", "rule": "用 REST", "promotion_reason": "p"}],
        selected_episodes=[{"session_id": "s1", "summary": "上次实现过"}],
    )
    section = brief.to_prompt_section()
    assert "实现 API" in section
    assert "用 REST" in section
    assert "上次实现过" in section


def test_task_brief_empty_prompt_section() -> None:
    """空 TaskBrief 的 to_prompt_section 应只含标题。"""
    brief = TaskBrief(task="空任务", project_id="proj")
    section = brief.to_prompt_section()
    assert "空任务" in section


# ============================================================
# HeartbeatStateData 测试
# ============================================================


def test_heartbeat_state_data_defaults() -> None:
    """HeartbeatStateData 默认应为空列表与空 dict。"""
    state = HeartbeatStateData()
    assert state.processed_event_ids == []
    assert state.last_report == {}


def test_heartbeat_state_data_roundtrip() -> None:
    """HeartbeatStateData 应支持往返。"""
    original = HeartbeatStateData(
        processed_event_ids=["e-001", "e-002"],
        last_report={"new_raw_count": 2, "next_interval_seconds": 300},
    )
    restored = HeartbeatStateData.from_dict(original.to_dict())
    assert restored.processed_event_ids == ["e-001", "e-002"]
    assert restored.last_report["new_raw_count"] == 2


# ============================================================
# MemoryEvent 测试
# ============================================================


def test_memory_event_to_raw_event() -> None:
    """MemoryEvent.to_raw_event 应正确转换。"""
    event = MemoryEvent(
        event_id="e-001",
        session_id="s-001",
        turn=1,
        role="user",
        text="你好",
        tool="search",
        status="success",
    )
    raw = event.to_raw_event(project_id="proj")
    assert raw.event_id == "e-001"
    assert raw.project_id == "proj"
    assert raw.session_id == "s-001"
    assert raw.tool == "search"
    assert raw.status == "success"


def test_memory_event_to_raw_event_no_tool() -> None:
    """无 tool 的 MemoryEvent 转换后 tool/status 应为 None。"""
    event = MemoryEvent(
        event_id="e-001",
        session_id="s-001",
        turn=1,
        role="user",
        text="你好",
    )
    raw = event.to_raw_event(project_id="proj")
    assert raw.tool is None
    assert raw.status is None
