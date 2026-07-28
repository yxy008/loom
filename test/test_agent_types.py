"""Agent 数据结构测试用例。

覆盖 src/agent/types.py：
- Action 默认值与 kind 校验
- Action tool_call 必填 tool_name
- Observation 默认值
- AgentResult 默认值与字段
"""

from __future__ import annotations

import pytest

from src.agent.state import AgentState
from src.agent.types import Action, AgentResult, Observation


# ============================================================
# Action 测试
# ============================================================


def test_action_tool_call_defaults() -> None:
    """kind='tool_call' 时应有默认空 args 与 reason。"""
    action = Action(kind="tool_call", tool_name="shell")
    assert action.kind == "tool_call"
    assert action.tool_name == "shell"
    assert action.args == {}
    assert action.reason == ""


def test_action_tool_call_with_args() -> None:
    """tool_call 应支持自定义 args 与 reason。"""
    action = Action(
        kind="tool_call",
        tool_name="read_file",
        args={"path": "src/main.py", "encoding": "utf-8"},
        reason="读取主文件",
    )
    assert action.tool_name == "read_file"
    assert action.args["path"] == "src/main.py"
    assert action.reason == "读取主文件"


def test_action_stop_kind() -> None:
    """kind='stop' 时 tool_name 可为 None。"""
    action = Action(kind="stop", reason="任务完成")
    assert action.kind == "stop"
    assert action.tool_name is None


def test_action_fail_kind() -> None:
    """kind='fail' 时 tool_name 可为 None。"""
    action = Action(kind="fail", reason="无法修复")
    assert action.kind == "fail"
    assert action.tool_name is None


def test_action_rejects_invalid_kind() -> None:
    """非法 kind 应抛 ValueError。"""
    with pytest.raises(ValueError, match="Action.kind"):
        Action(kind="invalid_kind", tool_name="x")


def test_action_tool_call_requires_tool_name() -> None:
    """kind='tool_call' 但缺 tool_name 应抛 ValueError。"""
    with pytest.raises(ValueError, match="tool_name"):
        Action(kind="tool_call", tool_name=None)
    with pytest.raises(ValueError, match="tool_name"):
        Action(kind="tool_call", tool_name="")


def test_action_args_are_independent() -> None:
    """两个 Action 的默认 args 不应共享底层 dict。"""
    a = Action(kind="tool_call", tool_name="a")
    b = Action(kind="tool_call", tool_name="b")
    a.args["k"] = "v"
    assert b.args == {}


# ============================================================
# Observation 测试
# ============================================================


def test_observation_defaults() -> None:
    """Observation 应有默认空 metadata。"""
    obs = Observation(tool_name="shell", success=True, output="done")
    assert obs.tool_name == "shell"
    assert obs.success is True
    assert obs.output == "done"
    assert obs.error is None
    assert obs.metadata == {}


def test_observation_with_error() -> None:
    """失败的 Observation 应携带 error 字段。"""
    obs = Observation(
        tool_name="shell",
        success=False,
        output="",
        error="Command not found",
        metadata={"exit_code": 127},
    )
    assert obs.success is False
    assert obs.error == "Command not found"
    assert obs.metadata["exit_code"] == 127


def test_observation_metadata_are_independent() -> None:
    """两个 Observation 的默认 metadata 不应共享。"""
    a = Observation(tool_name="a", success=True, output="x")
    b = Observation(tool_name="b", success=True, output="y")
    a.metadata["k"] = "v"
    assert b.metadata == {}


# ============================================================
# AgentResult 测试
# ============================================================


def test_agent_result_defaults() -> None:
    """AgentResult 应有合理的默认值。"""
    result = AgentResult(
        contract_id="c1",
        final_state=AgentState.DONE,
        is_complete=True,
        steps_taken=5,
        time_used=10.0,
        tokens_used=1000,
    )
    assert result.contract_id == "c1"
    assert result.final_state == AgentState.DONE
    assert result.is_complete is True
    assert result.steps_taken == 5
    assert result.time_used == 10.0
    assert result.tokens_used == 1000
    assert result.failure_reason is None
    assert result.trace == []


def test_agent_result_with_failure() -> None:
    """失败的 AgentResult 应携带 failure_reason。"""
    result = AgentResult(
        contract_id="c1",
        final_state=AgentState.FAILED,
        is_complete=False,
        steps_taken=3,
        time_used=5.0,
        tokens_used=500,
        failure_reason="预算耗尽",
        trace=[{"phase": "plan"}],
    )
    assert result.final_state == AgentState.FAILED
    assert result.failure_reason == "预算耗尽"
    assert len(result.trace) == 1


def test_agent_result_trace_are_independent() -> None:
    """两个 AgentResult 的默认 trace 不应共享。"""
    a = AgentResult(
        contract_id="a", final_state=AgentState.DONE,
        is_complete=True, steps_taken=0, time_used=0, tokens_used=0,
    )
    b = AgentResult(
        contract_id="b", final_state=AgentState.DONE,
        is_complete=True, steps_taken=0, time_used=0, tokens_used=0,
    )
    a.trace.append({"phase": "plan"})
    assert b.trace == []
