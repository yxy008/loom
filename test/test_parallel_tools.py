"""并行工具调用测试用例。

覆盖 1.4 优化项：
- Action.tool_calls 字段：支持一轮决策返回多个工具调用
- tool_call_adapter.tool_calls_to_action_dict：多调用适配
- ModelDecider._parse_action：解析 tool_calls 列表
- OpenAI provider：多个 native tool_calls 适配
- AgentLoop ACT 阶段：asyncio.gather 并行执行多个工具调用

设计依据：
- 使用 ScriptedDecider / ScriptedToolExecutor 完全 mock
- 并行执行时，每个工具调用独立发出 tool_call / tool_result 事件
- 所有 Observation 按顺序追加到观察历史
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from src.agent.loop import AgentLoop, AcceptanceVerifier
from src.agent.state import AgentState
from src.agent.types import Action, Observation
from src.contract.types import (
    AcceptanceCriteria,
    Budget,
    EscalationPolicy,
    TaskContract,
)
from src.model.tool_call_adapter import tool_calls_to_action_dict


# ============================================================
# Mock 工具
# ============================================================


class ScriptedDecider:
    """按预设脚本返回 Action 的 Decider。"""

    def __init__(self, actions: list[Action]) -> None:
        self._actions = list(actions)
        self._index = 0
        self.observations_history: list[list[Observation]] = []

    async def decide(
        self,
        contract: TaskContract,
        observations: list[Observation],
    ) -> Action:
        self.observations_history.append(list(observations))
        if self._index >= len(self._actions):
            return Action(kind="stop", reason="脚本耗尽")
        action = self._actions[self._index]
        self._index += 1
        return action


class ScriptedToolExecutor:
    """按预设脚本返回 Observation 的 ToolExecutor。

    记录每次调用的 Action，按顺序返回预设结果。
    支持并行调用：AgentLoop 会多次调用 execute()。
    """

    def __init__(self, results: list[Observation]) -> None:
        self._results = list(results)
        self._index = 0
        self.call_count = 0
        self.calls: list[Action] = []

    async def execute(self, action: Action) -> Observation:
        self.call_count += 1
        self.calls.append(action)
        if self._index >= len(self._results):
            return Observation(
                tool_name=action.tool_name or "unknown",
                success=True,
                output="default-ok",
            )
        result = self._results[self._index]
        self._index += 1
        return result


class StubVerifier(AcceptanceVerifier):
    """测试用验收器。"""

    def __init__(self, all_pass: bool = True) -> None:
        self.all_pass = all_pass

    def verify(self, contract: TaskContract) -> None:
        for criteria in contract.acceptance_criteria:
            if self.all_pass:
                criteria.mark_passed(evidence="stub")
            else:
                criteria.mark_failed(reason="stub")


# ============================================================
# 辅助函数
# ============================================================


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _make_contract(
    *,
    max_steps: int = 20,
    on_tool_failure: str = "retry",
) -> TaskContract:
    return TaskContract(
        contract_id="test_parallel",
        intent="并行工具测试",
        scope=["src/"],
        acceptance_criteria=[
            AcceptanceCriteria(description="验收1", verifier="test"),
        ],
        budget=Budget(
            max_steps=max_steps,
            max_time_seconds=600.0,
            max_cost_tokens=100_000,
            max_no_progress_steps=3,
        ),
        escalation=EscalationPolicy(
            on_budget_exhausted="fail",
            on_no_progress="replan",
            on_tool_failure=on_tool_failure,
            max_tool_retries=2,
        ),
    )


def _pass_all(contract: TaskContract) -> None:
    for c in contract.acceptance_criteria:
        c.mark_passed()


# ============================================================
# Action.tool_calls 字段测试
# ============================================================


class TestActionToolCalls:
    """Action 的 tool_calls 字段行为。"""

    def test_action_with_tool_calls(self) -> None:
        """Action 应支持 tool_calls 字段表示并行调用。"""
        action = Action(
            kind="tool_call",
            tool_calls=[("file_read", {"path": "a"}), ("file_read", {"path": "b"})],
        )
        assert action.tool_calls is not None
        assert len(action.tool_calls) == 2
        assert action.tool_calls[0][0] == "file_read"

    def test_action_tool_calls_sets_tool_name_from_first(self) -> None:
        """有 tool_calls 时 tool_name 自动取第一个调用的工具名。"""
        action = Action(
            kind="tool_call",
            tool_calls=[("file_read", {"path": "a"}), ("file_write", {"path": "b"})],
        )
        assert action.tool_name == "file_read"

    def test_action_single_tool_call_still_works(self) -> None:
        """无 tool_calls 时仍使用 tool_name/args（向后兼容）。"""
        action = Action(kind="tool_call", tool_name="file_read", args={"path": "x"})
        assert action.tool_calls is None
        assert action.tool_name == "file_read"


# ============================================================
# 适配器测试
# ============================================================


class TestToolCallsAdapter:
    """tool_calls_to_action_dict 适配器。"""

    def test_creates_dict_with_tool_calls(self) -> None:
        """应生成含 tool_calls 列表的 dict。"""
        calls = [
            ("file_read", {"path": "a"}),
            ("file_read", {"path": "b"}),
        ]
        result = tool_calls_to_action_dict(calls)
        assert result["kind"] == "tool_call"
        assert "tool_calls" in result
        assert len(result["tool_calls"]) == 2
        assert result["tool_calls"][0] == {"tool_name": "file_read", "args": {"path": "a"}}

    def test_dict_has_reason_field(self) -> None:
        """生成的 dict 应含 reason 字段（通过 _validate_result 校验）。"""
        result = tool_calls_to_action_dict([("x", {})])
        assert "reason" in result


# ============================================================
# _parse_action 解析 tool_calls 测试
# ============================================================


class TestParseActionParallel:
    """ModelDecider._parse_action 解析并行 tool_calls。"""

    def _make_decider(self) -> Any:
        """构造最小 ModelDecider（仅用于 _parse_action）。"""
        from src.agent.decider import ModelDecider

        # ModelDecider 构造需要 model_client / tool_schemas 等
        # 用最小 mock 注入
        class _NullClient:
            async def request(self, req: Any) -> Any:
                raise RuntimeError("不应调用")

        return ModelDecider(
            model_client=_NullClient(),  # type: ignore[arg-type]
            tool_schemas=[{"name": "file_read"}, {"name": "file_write"}],
        )

    def test_parse_multiple_tool_calls(self) -> None:
        """content 含 tool_calls 列表时应生成带 tool_calls 的 Action。"""
        decider = self._make_decider()
        content = {
            "kind": "tool_call",
            "tool_calls": [
                {"tool_name": "file_read", "args": {"path": "a"}},
                {"tool_name": "file_read", "args": {"path": "b"}},
            ],
            "reason": "并行读取两个文件",
        }
        action = decider._parse_action(content)
        assert action.kind == "tool_call"
        assert action.tool_calls is not None
        assert len(action.tool_calls) == 2
        assert action.tool_calls[0] == ("file_read", {"path": "a"})
        assert action.tool_calls[1] == ("file_read", {"path": "b"})

    def test_parse_single_tool_call_unchanged(self) -> None:
        """无 tool_calls 时仍走单调用路径（向后兼容）。"""
        decider = self._make_decider()
        content = {
            "kind": "tool_call",
            "tool_name": "file_read",
            "args": {"path": "x"},
            "reason": "读取文件",
        }
        action = decider._parse_action(content)
        assert action.tool_calls is None
        assert action.tool_name == "file_read"


# ============================================================
# AgentLoop 并行执行测试
# ============================================================


class TestAgentLoopParallel:
    """AgentLoop ACT 阶段并行执行多个工具调用。"""

    def test_loop_executes_parallel_tools(self) -> None:
        """Action 含 tool_calls 时应并行执行所有工具调用。"""
        contract = _make_contract()
        _pass_all(contract)

        # 第一步：并行调用两个 file_read；第二步：stop
        action1 = Action(
            kind="tool_call",
            tool_calls=[
                ("file_read", {"path": "a"}),
                ("file_read", {"path": "b"}),
            ],
            reason="并行读取",
        )
        action2 = Action(kind="stop", reason="完成")
        decider = ScriptedDecider([action1, action2])

        # 两个成功的 Observation
        obs1 = Observation(tool_name="file_read", success=True, output="content-a")
        obs2 = Observation(tool_name="file_read", success=True, output="content-b")
        executor = ScriptedToolExecutor([obs1, obs2])

        loop = AgentLoop(contract, decider, executor)
        result = _run(loop.run())

        # 两个工具都被执行
        assert executor.call_count == 2
        # 两个 Observation 都出现在观察历史中
        assert len(decider.observations_history[1]) == 2
        # 任务完成
        assert result.final_state == AgentState.DONE

    def test_loop_parallel_appends_all_observations(self) -> None:
        """并行调用的所有 Observation 应按顺序追加到观察历史。"""
        contract = _make_contract()
        _pass_all(contract)

        action1 = Action(
            kind="tool_call",
            tool_calls=[
                ("file_read", {"path": "a"}),
                ("file_write", {"path": "b"}),
            ],
        )
        action2 = Action(kind="stop", reason="完成")
        decider = ScriptedDecider([action1, action2])

        obs1 = Observation(tool_name="file_read", success=True, output="aaa")
        obs2 = Observation(tool_name="file_write", success=True, output="written")
        executor = ScriptedToolExecutor([obs1, obs2])

        loop = AgentLoop(contract, decider, executor)
        _run(loop.run())

        # 第二次 decide 收到的 observations 应含 2 条
        second_observations = decider.observations_history[1]
        assert len(second_observations) == 2
        assert second_observations[0].tool_name == "file_read"
        assert second_observations[1].tool_name == "file_write"

    def test_loop_parallel_partial_failure(self) -> None:
        """并行调用中部分失败时，所有 Observation 都应追加（含失败）。"""
        contract = _make_contract(on_tool_failure="retry")
        _pass_all(contract)

        action1 = Action(
            kind="tool_call",
            tool_calls=[
                ("file_read", {"path": "a"}),
                ("file_read", {"path": "b"}),
            ],
        )
        action2 = Action(kind="stop", reason="完成")
        decider = ScriptedDecider([action1, action2])

        obs1 = Observation(tool_name="file_read", success=True, output="ok")
        obs2 = Observation(
            tool_name="file_read",
            success=False,
            output="",
            error="文件不存在",
        )
        executor = ScriptedToolExecutor([obs1, obs2])

        loop = AgentLoop(contract, decider, executor)
        _run(loop.run())

        # 两个 Observation 都在历史中
        second_observations = decider.observations_history[1]
        assert len(second_observations) == 2
        assert second_observations[0].success is True
        assert second_observations[1].success is False

    def test_loop_parallel_emits_events_for_each(self) -> None:
        """并行调用应为每个工具独立发出 tool_call / tool_result 事件。"""
        contract = _make_contract()
        _pass_all(contract)

        action1 = Action(
            kind="tool_call",
            tool_calls=[
                ("file_read", {"path": "a"}),
                ("file_read", {"path": "b"}),
            ],
        )
        action2 = Action(kind="stop", reason="完成")
        decider = ScriptedDecider([action1, action2])

        obs1 = Observation(tool_name="file_read", success=True, output="a")
        obs2 = Observation(tool_name="file_read", success=True, output="b")
        executor = ScriptedToolExecutor([obs1, obs2])

        events: list[tuple[str, dict[str, Any]]] = []

        def callback(event_type: str, payload: dict[str, Any]) -> None:
            events.append((event_type, payload))

        loop = AgentLoop(contract, decider, executor, event_callback=callback)
        _run(loop.run())

        # 应有 2 个 tool_call 事件
        tool_call_events = [e for e in events if e[0] == "tool_call"]
        assert len(tool_call_events) == 2
        # 应有 2 个 tool_result 事件
        tool_result_events = [e for e in events if e[0] == "tool_result"]
        assert len(tool_result_events) == 2

    def test_loop_parallel_with_fail_policy(self) -> None:
        """并行调用中任一失败且策略为 fail 时应进入 FAILED。"""
        contract = _make_contract(on_tool_failure="fail")
        _pass_all(contract)

        action1 = Action(
            kind="tool_call",
            tool_calls=[
                ("file_read", {"path": "a"}),
                ("file_read", {"path": "b"}),
            ],
        )
        decider = ScriptedDecider([action1])

        obs1 = Observation(tool_name="file_read", success=True, output="ok")
        obs2 = Observation(
            tool_name="file_read",
            success=False,
            output="",
            error="失败",
        )
        executor = ScriptedToolExecutor([obs1, obs2])

        loop = AgentLoop(contract, decider, executor)
        result = _run(loop.run())

        assert result.final_state == AgentState.FAILED
