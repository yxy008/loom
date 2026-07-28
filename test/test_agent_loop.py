"""AgentLoop 测试用例。

覆盖 src/agent/loop.py：
- 基本闭环：PLAN-ACT-OBSERVE-REFLECT 循环
- 上一步观察改变下一步行动（Decider 接收 observations）
- 模型声明 stop 且验收通过 -> DONE
- 模型声明 stop 但验收未通过 -> FAILED（T4 独立控制）
- 模型声明 fail -> FAILED
- 工具失败 + retry 策略：重试后成功
- 工具失败 + retry 耗尽 -> FAILED
- 工具失败 + fail 策略：立即 FAILED
- 步数预算耗尽 -> FAILED
- 无进展超限 + replan 策略：重置后继续
- 无进展超限 + replan 耗尽 -> FAILED
- 无进展超限 + fail 策略 -> FAILED
- verifier 在模型声明 stop 时被调用
- trace 记录完整

设计原则：
- 使用 ScriptedDecider / ScriptedToolExecutor 完全 mock，不依赖真实模型
- 异步测试用 asyncio.run 包裹，避免引入 pytest-asyncio
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from src.agent.loop import AgentLoop, AcceptanceVerifier
from src.agent.state import AgentState
from src.agent.types import Action, AgentResult, Observation
from src.contract.types import (
    AcceptanceCriteria,
    Budget,
    EscalationPolicy,
    TaskContract,
)


# ============================================================
# Mock 工具：脚本化 Decider 与 ToolExecutor
# ============================================================


class ScriptedDecider:
    """按预设脚本返回 Action 的 Decider。

    记录每次 decide 收到的 observations，便于验证闭环。
    """

    def __init__(self, actions: list[Action]) -> None:
        self._actions = list(actions)
        self._index = 0
        self.observations_history: list[list[Observation]] = []

    async def decide(
        self,
        contract: TaskContract,
        observations: list[Observation],
    ) -> Action:
        # 记录收到的观察历史（用于验证上一步观察改变下一步行动）
        self.observations_history.append(list(observations))
        if self._index >= len(self._actions):
            # 脚本耗尽后默认停止，避免无限循环
            return Action(kind="stop", reason="脚本耗尽")
        action = self._actions[self._index]
        self._index += 1
        return action


class ScriptedToolExecutor:
    """按预设脚本返回 Observation 的 ToolExecutor。"""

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
    """测试用验收器：按预设结果标记验收标准。"""

    def __init__(self, all_pass: bool = True) -> None:
        self.all_pass = all_pass
        self.verify_count = 0

    def verify(self, contract: TaskContract) -> None:
        self.verify_count += 1
        for criteria in contract.acceptance_criteria:
            if self.all_pass:
                criteria.mark_passed(evidence="stub-verifier-passed")
            else:
                criteria.mark_failed(reason="stub-verifier-failed")


# ============================================================
# 辅助函数
# ============================================================


def _run(coro: Any) -> Any:
    """用 asyncio.run 执行协程。"""
    return asyncio.run(coro)


def _make_contract(
    *,
    max_steps: int = 20,
    max_no_progress: int = 3,
    on_tool_failure: str = "retry",
    max_tool_retries: int = 2,
    on_no_progress: str = "replan",
    on_budget_exhausted: str = "fail",
    criteria_count: int = 2,
) -> TaskContract:
    """构造测试用 TaskContract。"""
    return TaskContract(
        contract_id="test_contract",
        intent="测试任务",
        scope=["src/"],
        acceptance_criteria=[
            AcceptanceCriteria(description=f"验收条件{i+1}", verifier="test")
            for i in range(criteria_count)
        ],
        budget=Budget(
            max_steps=max_steps,
            max_time_seconds=600.0,
            max_cost_tokens=100_000,
            max_no_progress_steps=max_no_progress,
        ),
        escalation=EscalationPolicy(
            on_budget_exhausted=on_budget_exhausted,
            on_no_progress=on_no_progress,
            on_tool_failure=on_tool_failure,
            max_tool_retries=max_tool_retries,
        ),
    )


def _pass_all_criteria(contract: TaskContract) -> None:
    """标记契约所有验收标准通过。"""
    for criteria in contract.acceptance_criteria:
        criteria.mark_passed()


# ============================================================
# 基本闭环测试
# ============================================================


def test_loop_completes_when_model_stops_and_criteria_passed() -> None:
    """模型声明 stop 且验收通过时应进入 DONE。"""
    contract = _make_contract()
    _pass_all_criteria(contract)

    decider = ScriptedDecider([Action(kind="stop", reason="完成")])
    executor = ScriptedToolExecutor([])

    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    assert result.final_state == AgentState.DONE
    assert result.is_complete is True
    assert result.failure_reason is None


def test_loop_plan_act_observe_reflect_cycle() -> None:
    """应完整经历 PLAN-ACT-OBSERVE-REFLECT 循环。"""
    contract = _make_contract()

    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="shell", args={"cmd": "ls"}),
            Action(kind="stop", reason="完成"),
        ]
    )
    executor = ScriptedToolExecutor(
        [Observation(tool_name="shell", success=True, output="file1.py")]
    )

    loop = AgentLoop(contract, decider, executor)
    _pass_all_criteria(contract)
    result = _run(loop.run())

    assert result.final_state == AgentState.DONE
    # trace 应包含 plan -> act -> observe -> reflect -> plan
    phases = [entry["phase"] for entry in result.trace]
    assert "plan" in phases
    assert "act" in phases
    assert "observe" in phases


def test_loop_observations_passed_to_decider() -> None:
    """Decider 应收到上一步的观察，验证 T1 闭环。"""
    contract = _make_contract()

    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="stop", reason="完成"),
        ]
    )
    executor = ScriptedToolExecutor(
        [Observation(tool_name="shell", success=True, output="观察结果")]
    )

    loop = AgentLoop(contract, decider, executor)
    _pass_all_criteria(contract)
    _run(loop.run())

    # 第一次 decide 应收到空 observations
    assert len(decider.observations_history[0]) == 0
    # 第二次 decide 应收到 1 条 observation（上一步的工具结果）
    assert len(decider.observations_history[1]) == 1
    assert decider.observations_history[1][0].output == "观察结果"


# ============================================================
# 完成验收测试（T4 独立控制）
# ============================================================


def test_loop_fails_when_model_stops_but_criteria_not_passed() -> None:
    """模型声明 stop 但验收未通过时应进入 FAILED（T4）。"""
    contract = _make_contract()
    # 不标记验收通过

    decider = ScriptedDecider([Action(kind="stop", reason="完成")])
    executor = ScriptedToolExecutor([])

    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    assert result.final_state == AgentState.FAILED
    assert result.is_complete is False
    assert result.failure_reason is not None
    assert "验收标准未全部通过" in result.failure_reason


def test_loop_fails_when_model_declares_fail() -> None:
    """模型声明 fail 时应进入 FAILED（已执行过工具后）。"""
    contract = _make_contract()

    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="web_fetch", args={}),
            Action(kind="fail", reason="无法修复该问题"),
        ]
    )
    executor = ScriptedToolExecutor(
        [
            Observation(
                tool_name="web_fetch", success=False, output="", error="500",
                metadata={"retry_kind": "deterministic"},
            ),
        ]
    )

    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    assert result.final_state == AgentState.FAILED
    assert result.failure_reason == "无法修复该问题"


def test_loop_calls_verifier_on_stop() -> None:
    """模型声明 stop 时应调用 verifier 核对验收（T4）。"""
    contract = _make_contract()
    verifier = StubVerifier(all_pass=True)

    decider = ScriptedDecider([Action(kind="stop", reason="完成")])
    executor = ScriptedToolExecutor([])

    loop = AgentLoop(contract, decider, executor, verifier=verifier)
    result = _run(loop.run())

    assert verifier.verify_count == 1
    assert result.final_state == AgentState.DONE
    assert result.is_complete is True


def test_loop_verifier_can_fail_acceptance() -> None:
    """verifier 判定未通过时应进入 FAILED。"""
    contract = _make_contract()
    verifier = StubVerifier(all_pass=False)

    decider = ScriptedDecider([Action(kind="stop", reason="完成")])
    executor = ScriptedToolExecutor([])

    loop = AgentLoop(contract, decider, executor, verifier=verifier)
    result = _run(loop.run())

    assert result.final_state == AgentState.FAILED
    assert result.is_complete is False


# ============================================================
# 工具失败重试测试
# ============================================================


def test_loop_retries_on_tool_failure_then_succeeds() -> None:
    """retry 策略下瞬时性失败应重试，最终成功。"""
    contract = _make_contract(
        on_tool_failure="retry", max_tool_retries=2
    )

    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="stop", reason="完成"),
        ]
    )
    executor = ScriptedToolExecutor(
        [
            Observation(
                tool_name="shell", success=False, output="", error="503",
                metadata={"retry_kind": "transient"},
            ),
            Observation(tool_name="shell", success=True, output="ok"),
        ]
    )

    loop = AgentLoop(contract, decider, executor)
    _pass_all_criteria(contract)
    result = _run(loop.run())

    assert result.final_state == AgentState.DONE
    # 应调用 2 次工具（1 次失败 + 1 次重试成功）
    assert executor.call_count == 2


def test_loop_fails_when_retry_exhausted() -> None:
    """retry 策略下瞬时性失败重试耗尽后回规划，由 Decider 决定后续。"""
    contract = _make_contract(
        on_tool_failure="retry", max_tool_retries=2
    )

    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="web_fetch", args={}),
            Action(kind="fail", reason="网络不可用"),
        ]
    )
    # 所有执行都失败（瞬时性失败，重试耗尽）
    executor = ScriptedToolExecutor(
        [
            Observation(
                tool_name="web_fetch", success=False, output="", error="503",
                metadata={"retry_kind": "transient"},
            ),
            Observation(
                tool_name="web_fetch", success=False, output="", error="503",
                metadata={"retry_kind": "transient"},
            ),
            Observation(
                tool_name="web_fetch", success=False, output="", error="503",
                metadata={"retry_kind": "transient"},
            ),
        ]
    )

    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    # 重试 3 次（1 + 2），然后回规划
    assert executor.call_count == 3
    # Decider 声明 fail，进入 FAILED（而非工具层直接 FAILED）
    assert result.final_state == AgentState.FAILED
    assert "网络不可用" in (result.failure_reason or "")


def test_loop_deterministic_failure_no_retry_back_to_plan() -> None:
    """确定性失败不重试，立即回规划让 Decider 重新决策。"""
    contract = _make_contract(
        on_tool_failure="retry", max_tool_retries=2
    )

    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="file_edit", args={}),
            Action(kind="stop", reason="完成"),
        ]
    )
    # 确定性失败：old_string 不唯一，同 action 重跑必然失败
    executor = ScriptedToolExecutor(
        [
            Observation(
                tool_name="file_edit", success=False, output="",
                error="old_string 在文件中出现 4 次，必须唯一",
                metadata={"retry_kind": "deterministic"},
            ),
        ]
    )

    _pass_all_criteria(contract)
    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    # 确定性失败只调用 1 次（不重试）
    assert executor.call_count == 1
    # 回规划后 Decider 声明 stop，进入 DONE
    assert result.final_state == AgentState.DONE


def test_loop_no_retry_on_fail_policy() -> None:
    """fail 策略下工具失败应立即进入 FAILED，不重试。"""
    contract = _make_contract(
        on_tool_failure="fail", max_tool_retries=5  # max_tool_retries 不影响 fail 策略
    )

    decider = ScriptedDecider(
        [Action(kind="tool_call", tool_name="shell", args={})]
    )
    executor = ScriptedToolExecutor(
        [Observation(tool_name="shell", success=False, output="", error="失败")]
    )

    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    assert result.final_state == AgentState.FAILED
    # fail 策略不重试，只调用 1 次
    assert executor.call_count == 1


def test_loop_deterministic_failure_repeated_triggers_no_progress_escalation() -> None:
    """确定性失败反复触发时应与无进展检测协同，replan 耗尽后进入 FAILED。

    场景：Decider 反复调用同一工具，每次都返回确定性失败（不重试）。
    每次失败回 OBSERVE，_is_progress 判定为无进展，no_progress 累加。
    达到阈值触发 replan，重置后继续累加，replan 次数耗尽后进入 FAILED。

    契约：max_no_progress=2，on_no_progress="replan"。
    追踪（max_replans = max_no_progress_steps = 2）：
      s0: 失败→OBSERVE(np=1)
      s1: 失败→OBSERVE(np=2)→s2顶触发 replan(rc=1,np=0)
      s2: 失败→OBSERVE(np=1)
      s3: 失败→OBSERVE(np=2)→s4顶触发 replan(rc=2,np=0)
      s4: 失败→OBSERVE(np=1)
      s5: 失败→OBSERVE(np=2)→s6顶 replan_count=2 不再 < 2 → FAILED
    共调用工具 6 次，每次确定性失败只调用 1 次（不重试）。
    """
    contract = _make_contract(
        max_steps=20,
        max_no_progress=2,
        on_tool_failure="retry",
        max_tool_retries=3,
        on_no_progress="replan",
    )

    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="file_edit", args={})
            for _ in range(8)
        ]
    )
    # 每次执行都返回确定性失败（同 action 重跑必然失败）
    executor = ScriptedToolExecutor(
        [
            Observation(
                tool_name="file_edit",
                success=False,
                output="",
                error="old_string 在文件中出现 4 次，必须唯一",
                metadata={"retry_kind": "deterministic"},
            )
            for _ in range(8)
        ]
    )

    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    assert result.final_state == AgentState.FAILED
    assert result.failure_reason is not None
    assert "无进展" in result.failure_reason
    # 6 次调用（每次确定性失败只调用 1 次，不重试）
    assert executor.call_count == 6


# ============================================================
# 预算控制测试
# ============================================================


def test_loop_fails_on_step_budget_exhausted() -> None:
    """步数预算耗尽应进入 FAILED。"""
    contract = _make_contract(max_steps=2, max_no_progress=99)

    # 持续调用工具，不停步
    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="tool_call", tool_name="shell", args={}),
        ]
    )
    executor = ScriptedToolExecutor(
        [
            Observation(tool_name="shell", success=True, output=f"step_{i}")
            for i in range(10)
        ]
    )

    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    assert result.final_state == AgentState.FAILED
    assert result.failure_reason is not None
    assert "步数预算耗尽" in result.failure_reason


# ============================================================
# 无进展检测测试
# ============================================================


def test_loop_replan_on_no_progress() -> None:
    """replan 策略下无进展应重置计数器并继续。"""
    contract = _make_contract(
        max_no_progress=2,
        on_no_progress="replan",
        max_steps=20,
    )

    # 第 1 步：工具调用，输出 A
    # 第 2 步：工具调用，输出 A（重复，no_progress=1）
    # 第 3 步：工具调用，输出 A（重复，no_progress=2 -> 触发 replan）
    # replan 后重置 no_progress，继续
    # 第 4 步：stop
    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="stop", reason="完成"),
        ]
    )
    executor = ScriptedToolExecutor(
        [
            Observation(tool_name="shell", success=True, output="A"),
            Observation(tool_name="shell", success=True, output="A"),
            Observation(tool_name="shell", success=True, output="A"),
        ]
    )

    loop = AgentLoop(contract, decider, executor)
    _pass_all_criteria(contract)
    result = _run(loop.run())

    # 应有 replan 记录
    replan_entries = [e for e in result.trace if e.get("phase") == "replan"]
    assert len(replan_entries) >= 1
    # 最终应完成
    assert result.final_state == AgentState.DONE


def test_loop_fails_when_replan_exhausted() -> None:
    """replan 次数耗尽后仍无进展应进入 FAILED。"""
    contract = _make_contract(
        max_no_progress=2,
        on_no_progress="replan",
        max_steps=50,  # 足够大，不因步数先失败
    )

    # 持续重复输出，触发 replan 后仍重复
    decider = ScriptedDecider(
        [Action(kind="tool_call", tool_name="shell", args={}) for _ in range(20)]
    )
    executor = ScriptedToolExecutor(
        [
            Observation(tool_name="shell", success=True, output="A")
            for _ in range(20)
        ]
    )

    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    assert result.final_state == AgentState.FAILED
    assert result.failure_reason is not None
    assert "无进展" in result.failure_reason


def test_loop_fails_on_no_progress_with_fail_policy() -> None:
    """fail 策略下无进展超限应直接 FAILED，不 replan。"""
    contract = _make_contract(
        max_no_progress=2,
        on_no_progress="fail",
        max_steps=50,
    )

    decider = ScriptedDecider(
        [Action(kind="tool_call", tool_name="shell", args={}) for _ in range(10)]
    )
    executor = ScriptedToolExecutor(
        [
            Observation(tool_name="shell", success=True, output="A")
            for _ in range(10)
        ]
    )

    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    assert result.final_state == AgentState.FAILED
    # 不应有 replan 记录
    replan_entries = [e for e in result.trace if e.get("phase") == "replan"]
    assert len(replan_entries) == 0


def test_loop_progress_resets_on_new_output() -> None:
    """工具输出变化时应重置 no_progress 计数器。"""
    contract = _make_contract(
        max_no_progress=3,
        on_no_progress="fail",
        max_steps=50,
    )

    # 交替输出，避免触发无进展
    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="stop", reason="完成"),
        ]
    )
    executor = ScriptedToolExecutor(
        [
            Observation(tool_name="shell", success=True, output="A"),
            Observation(tool_name="shell", success=True, output="B"),
            Observation(tool_name="shell", success=True, output="C"),
        ]
    )

    loop = AgentLoop(contract, decider, executor)
    _pass_all_criteria(contract)
    result = _run(loop.run())

    # 输出每次都不同，不应触发无进展失败
    assert result.final_state == AgentState.DONE


# ============================================================
# trace 完整性测试
# ============================================================


def test_loop_trace_records_plan_and_act() -> None:
    """trace 应记录 plan 与 act 阶段。"""
    contract = _make_contract()

    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="shell", args={"cmd": "ls"}),
            Action(kind="stop", reason="完成"),
        ]
    )
    executor = ScriptedToolExecutor(
        [Observation(tool_name="shell", success=True, output="file.py")]
    )

    loop = AgentLoop(contract, decider, executor)
    _pass_all_criteria(contract)
    result = _run(loop.run())

    plan_entries = [e for e in result.trace if e["phase"] == "plan"]
    act_entries = [e for e in result.trace if e["phase"] == "act"]
    observe_entries = [e for e in result.trace if e["phase"] == "observe"]

    assert len(plan_entries) == 2  # 两次 decide
    assert len(act_entries) == 1  # 一次工具调用
    assert len(observe_entries) == 1  # 一次观察记录
    # plan 记录应含 action_kind
    assert plan_entries[0]["action_kind"] == "tool_call"
    assert plan_entries[0]["tool_name"] == "shell"


def test_loop_trace_records_retries() -> None:
    """trace 应记录工具重试次数。"""
    contract = _make_contract(
        on_tool_failure="retry", max_tool_retries=2
    )

    decider = ScriptedDecider(
        [
            Action(kind="tool_call", tool_name="shell", args={}),
            Action(kind="stop", reason="完成"),
        ]
    )
    executor = ScriptedToolExecutor(
        [
            Observation(tool_name="shell", success=False, output="", error="503"),
            Observation(tool_name="shell", success=True, output="ok"),
        ]
    )

    loop = AgentLoop(contract, decider, executor)
    _pass_all_criteria(contract)
    result = _run(loop.run())

    act_entry = next(e for e in result.trace if e["phase"] == "act")
    assert act_entry["retries"] == 1  # 1 次重试后成功


# ============================================================
# 边界场景测试
# ============================================================


def test_loop_empty_contract_completes_on_stop() -> None:
    """无验收标准的契约在模型声明 stop 时应判为 FAILED（避免空契约误判）。"""
    contract = TaskContract(contract_id="c1", intent="空任务")

    decider = ScriptedDecider([Action(kind="stop", reason="完成")])
    executor = ScriptedToolExecutor([])

    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    # 无验收标准 -> is_complete=False -> FAILED
    assert result.final_state == AgentState.FAILED
    assert result.is_complete is False


def test_loop_result_contains_contract_id() -> None:
    """AgentResult 应携带契约 ID。"""
    contract = _make_contract()
    contract.contract_id = "my_contract_001"
    _pass_all_criteria(contract)

    decider = ScriptedDecider([Action(kind="stop", reason="完成")])
    executor = ScriptedToolExecutor([])

    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    assert result.contract_id == "my_contract_001"
