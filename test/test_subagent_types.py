"""子 Agent 数据结构与状态定义测试用例。

覆盖 src/subagent/types.py 的主要功能：
- SubAgentStatus 枚举
- TERMINAL_SUBAGENT_STATES 终态集合
- SUBAGENT_TRANSITIONS 状态转移表
- can_subagent_transition 合法性检查
- MessageType 枚举
- Message 序列化与反序列化
- SubAgentResult 数据结构与属性
"""

from __future__ import annotations

from src.subagent.types import (
    SUBAGENT_TRANSITIONS,
    TERMINAL_SUBAGENT_STATES,
    Message,
    MessageType,
    SubAgentResult,
    SubAgentStatus,
    can_subagent_transition,
)


# ============================================================
# SubAgentStatus 枚举测试
# ============================================================


def test_subagent_status_values() -> None:
    """SubAgentStatus 应有五个状态值。"""
    assert SubAgentStatus.CREATED.value == "created"
    assert SubAgentStatus.RUNNING.value == "running"
    assert SubAgentStatus.COMPLETED.value == "completed"
    assert SubAgentStatus.FAILED.value == "failed"
    assert SubAgentStatus.TERMINATED.value == "terminated"


# ============================================================
# TERMINAL_SUBAGENT_STATES 测试
# ============================================================


def test_terminal_subagent_states_contains() -> None:
    """终态集合应包含 COMPLETED / FAILED / TERMINATED，不含 CREATED / RUNNING。"""
    assert SubAgentStatus.COMPLETED in TERMINAL_SUBAGENT_STATES
    assert SubAgentStatus.FAILED in TERMINAL_SUBAGENT_STATES
    assert SubAgentStatus.TERMINATED in TERMINAL_SUBAGENT_STATES
    assert SubAgentStatus.CREATED not in TERMINAL_SUBAGENT_STATES
    assert SubAgentStatus.RUNNING not in TERMINAL_SUBAGENT_STATES


# ============================================================
# SUBAGENT_TRANSITIONS 测试
# ============================================================


def test_subagent_transitions_created() -> None:
    """CREATED 状态可转移到 RUNNING 或 TERMINATED。"""
    targets = SUBAGENT_TRANSITIONS[SubAgentStatus.CREATED]
    assert SubAgentStatus.RUNNING in targets
    assert SubAgentStatus.TERMINATED in targets
    assert SubAgentStatus.COMPLETED not in targets
    assert SubAgentStatus.FAILED not in targets


def test_subagent_transitions_running() -> None:
    """RUNNING 状态可转移到 COMPLETED / FAILED / TERMINATED。"""
    targets = SUBAGENT_TRANSITIONS[SubAgentStatus.RUNNING]
    assert SubAgentStatus.COMPLETED in targets
    assert SubAgentStatus.FAILED in targets
    assert SubAgentStatus.TERMINATED in targets
    assert SubAgentStatus.CREATED not in targets


def test_subagent_transitions_terminal_empty() -> None:
    """终态的转移目标集合应为空。"""
    assert len(SUBAGENT_TRANSITIONS[SubAgentStatus.COMPLETED]) == 0
    assert len(SUBAGENT_TRANSITIONS[SubAgentStatus.FAILED]) == 0
    assert len(SUBAGENT_TRANSITIONS[SubAgentStatus.TERMINATED]) == 0


# ============================================================
# can_subagent_transition 测试
# ============================================================


def test_can_subagent_transition_legal() -> None:
    """合法转移返回 True。"""
    assert can_subagent_transition(
        SubAgentStatus.CREATED, SubAgentStatus.RUNNING
    ) is True
    assert can_subagent_transition(
        SubAgentStatus.RUNNING, SubAgentStatus.COMPLETED
    ) is True
    assert can_subagent_transition(
        SubAgentStatus.RUNNING, SubAgentStatus.FAILED
    ) is True
    assert can_subagent_transition(
        SubAgentStatus.CREATED, SubAgentStatus.TERMINATED
    ) is True


def test_can_subagent_transition_illegal() -> None:
    """非法转移返回 False。"""
    # CREATED 不能直接到 COMPLETED 或 FAILED
    assert can_subagent_transition(
        SubAgentStatus.CREATED, SubAgentStatus.COMPLETED
    ) is False
    assert can_subagent_transition(
        SubAgentStatus.CREATED, SubAgentStatus.FAILED
    ) is False
    # 终态不能转移
    assert can_subagent_transition(
        SubAgentStatus.COMPLETED, SubAgentStatus.RUNNING
    ) is False
    assert can_subagent_transition(
        SubAgentStatus.FAILED, SubAgentStatus.COMPLETED
    ) is False
    # RUNNING 不能回退到 CREATED
    assert can_subagent_transition(
        SubAgentStatus.RUNNING, SubAgentStatus.CREATED
    ) is False


# ============================================================
# MessageType 枚举测试
# ============================================================


def test_message_type_values() -> None:
    """MessageType 应有四个值。"""
    assert MessageType.REQUEST.value == "request"
    assert MessageType.RESPONSE.value == "response"
    assert MessageType.EVENT.value == "event"
    assert MessageType.ERROR.value == "error"


# ============================================================
# Message 序列化测试
# ============================================================


def test_message_defaults() -> None:
    """Message 默认 payload 应为空 dict。"""
    msg = Message(
        message_id="m-001",
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        timestamp="2026-07-04T10:00:00",
        message_type=MessageType.REQUEST,
    )
    assert msg.payload == {}


def test_message_to_dict() -> None:
    """Message 序列化为 dict 应保留所有字段。"""
    msg = Message(
        message_id="m-001",
        from_id="orchestrator",
        to_id="sub-001",
        session_id="s-001",
        run_id="r-001",
        timestamp="2026-07-04T10:00:00",
        message_type=MessageType.REQUEST,
        payload={"task": "实现 API"},
    )
    data = msg.to_dict()
    assert data["message_id"] == "m-001"
    assert data["from_id"] == "orchestrator"
    assert data["to_id"] == "sub-001"
    assert data["session_id"] == "s-001"
    assert data["run_id"] == "r-001"
    assert data["timestamp"] == "2026-07-04T10:00:00"
    assert data["message_type"] == "request"
    assert data["payload"] == {"task": "实现 API"}


def test_message_from_dict() -> None:
    """从 dict 构造 Message 应还原所有字段。"""
    data = {
        "message_id": "m-002",
        "from_id": "sub-001",
        "to_id": "orchestrator",
        "session_id": "s-001",
        "run_id": "r-001",
        "timestamp": "2026-07-04T10:01:00",
        "message_type": "response",
        "payload": {"result": "ok"},
    }
    msg = Message.from_dict(data)
    assert msg.message_id == "m-002"
    assert msg.from_id == "sub-001"
    assert msg.to_id == "orchestrator"
    assert msg.session_id == "s-001"
    assert msg.run_id == "r-001"
    assert msg.timestamp == "2026-07-04T10:01:00"
    assert msg.message_type is MessageType.RESPONSE
    assert msg.payload == {"result": "ok"}


def test_message_roundtrip() -> None:
    """Message 序列化与反序列化应保持一致。"""
    original = Message(
        message_id="m-003",
        from_id="orchestrator",
        to_id="sub-002",
        session_id="s-002",
        run_id="r-002",
        timestamp="2026-07-04T11:00:00",
        message_type=MessageType.EVENT,
        payload={"event": "progress", "value": 50},
    )
    data = original.to_dict()
    restored = Message.from_dict(data)
    assert restored.message_id == original.message_id
    assert restored.from_id == original.from_id
    assert restored.to_id == original.to_id
    assert restored.session_id == original.session_id
    assert restored.run_id == original.run_id
    assert restored.timestamp == original.timestamp
    assert restored.message_type is original.message_type
    assert restored.payload == original.payload


# ============================================================
# SubAgentResult 测试
# ============================================================


def test_subagent_result_defaults() -> None:
    """SubAgentResult 默认值应正确。"""
    result = SubAgentResult(
        subagent_id="sub-001",
        session_id="s-001",
        contract_id="c-001",
        feature_id="feat-001",
        status=SubAgentStatus.COMPLETED,
    )
    assert result.is_complete is False
    assert result.evidence == ""
    assert result.failure_reason is None
    assert result.steps_taken == 0
    assert result.time_used == 0.0
    assert result.trace == []


def test_subagent_result_is_terminal() -> None:
    """终态状态应返回 is_terminal=True。"""
    for status in (
        SubAgentStatus.COMPLETED,
        SubAgentStatus.FAILED,
        SubAgentStatus.TERMINATED,
    ):
        result = SubAgentResult(
            subagent_id="sub-001",
            session_id="s-001",
            contract_id="c-001",
            feature_id="feat-001",
            status=status,
        )
        assert result.is_terminal is True


def test_subagent_result_not_terminal() -> None:
    """非终态状态应返回 is_terminal=False。"""
    for status in (SubAgentStatus.CREATED, SubAgentStatus.RUNNING):
        result = SubAgentResult(
            subagent_id="sub-001",
            session_id="s-001",
            contract_id="c-001",
            feature_id="feat-001",
            status=status,
        )
        assert result.is_terminal is False


def test_subagent_result_succeeded() -> None:
    """COMPLETED 且 is_complete=True 时 succeeded 应为 True。"""
    result = SubAgentResult(
        subagent_id="sub-001",
        session_id="s-001",
        contract_id="c-001",
        feature_id="feat-001",
        status=SubAgentStatus.COMPLETED,
        is_complete=True,
        evidence="测试通过",
    )
    assert result.succeeded is True


def test_subagent_result_not_succeeded_when_incomplete() -> None:
    """COMPLETED 但 is_complete=False 时 succeeded 应为 False。"""
    result = SubAgentResult(
        subagent_id="sub-001",
        session_id="s-001",
        contract_id="c-001",
        feature_id="feat-001",
        status=SubAgentStatus.COMPLETED,
        is_complete=False,
    )
    assert result.succeeded is False


def test_subagent_result_not_succeeded_when_failed() -> None:
    """FAILED 状态时 succeeded 应为 False。"""
    result = SubAgentResult(
        subagent_id="sub-001",
        session_id="s-001",
        contract_id="c-001",
        feature_id="feat-001",
        status=SubAgentStatus.FAILED,
        is_complete=False,
        failure_reason="执行失败",
    )
    assert result.succeeded is False


def test_subagent_result_to_dict() -> None:
    """SubAgentResult 序列化为 dict 应保留所有字段。"""
    result = SubAgentResult(
        subagent_id="sub-001",
        session_id="s-001",
        contract_id="c-001",
        feature_id="feat-001",
        status=SubAgentStatus.COMPLETED,
        is_complete=True,
        evidence="测试通过",
        steps_taken=5,
        time_used=10.5,
        trace=[{"phase": "plan"}],
    )
    data = result.to_dict()
    assert data["subagent_id"] == "sub-001"
    assert data["session_id"] == "s-001"
    assert data["contract_id"] == "c-001"
    assert data["feature_id"] == "feat-001"
    assert data["status"] == "completed"
    assert data["is_complete"] is True
    assert data["evidence"] == "测试通过"
    assert data["failure_reason"] is None
    assert data["steps_taken"] == 5
    assert data["time_used"] == 10.5
    assert data["trace"] == [{"phase": "plan"}]


def test_subagent_result_to_dict_with_failure() -> None:
    """FAILED 状态的 SubAgentResult 序列化应包含 failure_reason。"""
    result = SubAgentResult(
        subagent_id="sub-002",
        session_id="s-001",
        contract_id="c-001",
        feature_id="feat-001",
        status=SubAgentStatus.FAILED,
        is_complete=False,
        failure_reason="预算耗尽",
    )
    data = result.to_dict()
    assert data["status"] == "failed"
    assert data["is_complete"] is False
    assert data["failure_reason"] == "预算耗尽"
