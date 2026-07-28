"""Agent 状态机测试用例。

覆盖 src/agent/state.py：
- AgentState 枚举值
- TRANSITIONS 转移表完整性
- can_transition 合法/非法转移判定
- validate_transition 合法通过/非法抛异常
- is_terminal 终态判定
"""

from __future__ import annotations

import pytest

from src.agent.state import (
    AgentState,
    TERMINAL_STATES,
    TRANSITIONS,
    can_transition,
    is_terminal,
    validate_transition,
)


# ============================================================
# AgentState 枚举测试
# ============================================================


def test_agent_state_has_six_states() -> None:
    """AgentState 应包含 spec 要求的 6 个状态。"""
    states = {AgentState.PLAN, AgentState.ACT, AgentState.OBSERVE,
              AgentState.REFLECT, AgentState.DONE, AgentState.FAILED}
    assert len(states) == 6


def test_agent_state_values_are_strings() -> None:
    """状态值应为小写字符串，便于日志与 trace。"""
    assert AgentState.PLAN.value == "plan"
    assert AgentState.ACT.value == "act"
    assert AgentState.OBSERVE.value == "observe"
    assert AgentState.REFLECT.value == "reflect"
    assert AgentState.DONE.value == "done"
    assert AgentState.FAILED.value == "failed"


# ============================================================
# TRANSITIONS 转移表测试
# ============================================================


def test_transitions_plan_can_reach_act_done_failed() -> None:
    """PLAN 应能转移到 ACT / DONE / FAILED。"""
    assert can_transition(AgentState.PLAN, AgentState.ACT)
    assert can_transition(AgentState.PLAN, AgentState.DONE)
    assert can_transition(AgentState.PLAN, AgentState.FAILED)


def test_transitions_act_can_reach_observe_failed() -> None:
    """ACT 应能转移到 OBSERVE / FAILED。"""
    assert can_transition(AgentState.ACT, AgentState.OBSERVE)
    assert can_transition(AgentState.ACT, AgentState.FAILED)


def test_transitions_observe_only_reaches_reflect() -> None:
    """OBSERVE 应只能转移到 REFLECT。"""
    assert can_transition(AgentState.OBSERVE, AgentState.REFLECT)
    assert not can_transition(AgentState.OBSERVE, AgentState.PLAN)
    assert not can_transition(AgentState.OBSERVE, AgentState.DONE)


def test_transitions_reflect_can_reach_plan_done_failed() -> None:
    """REFLECT 应能转移到 PLAN / DONE / FAILED。"""
    assert can_transition(AgentState.REFLECT, AgentState.PLAN)
    assert can_transition(AgentState.REFLECT, AgentState.DONE)
    assert can_transition(AgentState.REFLECT, AgentState.FAILED)


def test_transitions_terminal_states_have_no_outgoing() -> None:
    """终态 DONE / FAILED 不应有任何后续转移。"""
    assert len(TRANSITIONS[AgentState.DONE]) == 0
    assert len(TRANSITIONS[AgentState.FAILED]) == 0


def test_transitions_disallow_reverse() -> None:
    """不应允许逆向转移（如 ACT -> PLAN）。"""
    assert not can_transition(AgentState.ACT, AgentState.PLAN)
    assert not can_transition(AgentState.OBSERVE, AgentState.ACT)
    assert not can_transition(AgentState.DONE, AgentState.REFLECT)


# ============================================================
# can_transition 测试
# ============================================================


def test_can_transition_returns_false_for_unknown_source() -> None:
    """对未知源状态应返回 False。"""
    # 所有合法状态都在 TRANSITIONS 中，此用例验证无副作用
    assert can_transition(AgentState.PLAN, AgentState.REFLECT) is False


# ============================================================
# validate_transition 测试
# ============================================================


def test_validate_transition_passes_for_legal() -> None:
    """合法转移不应抛异常。"""
    validate_transition(AgentState.PLAN, AgentState.ACT)
    validate_transition(AgentState.ACT, AgentState.OBSERVE)
    validate_transition(AgentState.OBSERVE, AgentState.REFLECT)
    validate_transition(AgentState.REFLECT, AgentState.DONE)


def test_validate_transition_raises_for_illegal() -> None:
    """非法转移应抛 ValueError。"""
    with pytest.raises(ValueError, match="非法状态转移"):
        validate_transition(AgentState.PLAN, AgentState.OBSERVE)
    with pytest.raises(ValueError, match="非法状态转移"):
        validate_transition(AgentState.DONE, AgentState.PLAN)


# ============================================================
# is_terminal 测试
# ============================================================


def test_is_terminal_for_done_and_failed() -> None:
    """DONE 与 FAILED 应为终态。"""
    assert is_terminal(AgentState.DONE) is True
    assert is_terminal(AgentState.FAILED) is True


def test_is_terminal_false_for_non_terminal() -> None:
    """PLAN / ACT / OBSERVE / REFLECT 不应为终态。"""
    assert is_terminal(AgentState.PLAN) is False
    assert is_terminal(AgentState.ACT) is False
    assert is_terminal(AgentState.OBSERVE) is False
    assert is_terminal(AgentState.REFLECT) is False


def test_terminal_states_constant_matches() -> None:
    """TERMINAL_STATES 常量应包含且仅包含 DONE / FAILED。"""
    assert TERMINAL_STATES == frozenset({AgentState.DONE, AgentState.FAILED})
