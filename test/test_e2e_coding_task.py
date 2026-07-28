"""端到端编码任务测试：从 CLI 输入到任务完成。

对应 spec SubTask 20.1：端到端编码任务测试（从 CLI 输入到任务完成）。

覆盖：
- 完整成功流程：CLI 输入 → TaskRunner 执行 → 事件流发布 → COMPLETED
- 任务失败流程：工具失败 → FAILED
- 任务取消流程：取消信号 → CANCELLED
- 集成四问法验收：任务完成后用 FourQuestionAcceptor 验收证据
- 事件流完整性：RUN_STARTED → TOOL_CALLED → TOOL_RESULT → RUN_COMPLETED
"""

from __future__ import annotations

from typing import Any

import pytest

from src.acceptance.four_question import (
    AcceptanceEvidence,
    FourQuestionAcceptor,
    QuestionStatus,
)
from src.cli.app import CLIApp, RunResult, start_run, finish_run
from src.cli.cancel import CancelController, CancelRequested
from src.contract.types import AcceptanceCriteria, TaskContract
from src.events.bus import EventBus
from src.events.types import EventType, RunContext
from src.observability.completion_gate import CompletionGate
from src.observability.verifier import (
    AcceptanceVerifierImpl,
    ManualVerifier,
    VerifierRegistry,
)
from src.session.progress import Progress
from src.session.types import Session


# ============================================================
# Mock TaskRunner：模拟编码任务执行
# ============================================================


class _MockCodingTaskRunner:
    """模拟编码任务运行器。

    实现 TaskRunner Protocol，模拟完整流程：
    1. 创建 Session 与 Contract
    2. 发布 RUN_STARTED 事件
    3. 模拟 PLAN-ACT-OBSERVE 步骤（发布 TOOL_CALLED / TOOL_RESULT）
    4. 模型声明 stop → 调用 CompletionGate 验收
    5. 发布 RUN_COMPLETED / RUN_FAILED 事件
    6. 返回 RunResult

    属性说明：
    - simulate_failure: 是否模拟工具失败
    - publish_progress: 是否发布 PROGRESS_UPDATED 事件
    - verify_completion: 是否调用 CompletionGate 验收
    - last_session: 最近一次执行的 Session（供测试断言）
    - last_contract: 最近一次执行的 Contract
    - last_completion_gate: 最近一次使用的 CompletionGate
    - last_progress: 最近一次更新的 Progress
    """

    def __init__(
        self,
        *,
        simulate_failure: bool = False,
        publish_progress: bool = True,
        verify_completion: bool = True,
    ) -> None:
        """初始化 Mock 任务运行器。

        Args:
            simulate_failure: 是否模拟工具失败（导致 FAILED）。
            publish_progress: 是否发布 PROGRESS_UPDATED 事件。
            verify_completion: 是否调用 CompletionGate 验收。
        """
        self._simulate_failure = simulate_failure
        self._publish_progress = publish_progress
        self._verify_completion = verify_completion
        self.last_session: Session | None = None
        self.last_contract: TaskContract | None = None
        self.last_completion_gate: CompletionGate | None = None
        self.last_progress: Progress | None = None
        self._session_seq = 0

    async def run(
        self,
        user_input: str,
        bus: EventBus,
        cancel: CancelController,
    ) -> RunResult:
        """执行任务。"""
        self._session_seq += 1
        session = Session.create(
            session_id=f"e2e-session-{self._session_seq:04d}",
            project_id="loom",
            task_intent=user_input,
            workspace_path="/tmp/workspace",
        )
        self.last_session = session

        # 构造任务契约
        criteria = [
            AcceptanceCriteria(description="目标功能已实现", verifier="manual"),
            AcceptanceCriteria(description="测试通过", verifier="manual"),
        ]
        contract = TaskContract(
            contract_id=f"contract-e2e-{self._session_seq}",
            intent=user_input,
            scope=["src/"],
            acceptance_criteria=criteria,
        )
        self.last_contract = contract

        # 启动运行
        ctx = start_run(session, contract, bus)

        # 初始化 Progress
        progress = Progress(session_id=session.session_id)
        progress.add_item("item-1", "实现功能")
        progress.add_item("item-2", "编写测试")
        self.last_progress = progress

        try:
            # 检查取消
            cancel.check_cancelled()

            # 模拟步骤 1：调用 shell 工具
            bus.publish(
                ctx.make_event(
                    EventType.TOOL_CALLED,
                    payload={
                        "tool_name": "shell",
                        "args": {"command": "echo hello"},
                        "step": 1,
                    },
                )
            )
            cancel.check_cancelled()

            # 模拟工具结果
            tool_success = not self._simulate_failure
            bus.publish(
                ctx.make_event(
                    EventType.TOOL_RESULT,
                    payload={
                        "tool_name": "shell",
                        "success": tool_success,
                        "output": "hello" if tool_success else "",
                        "error": None if tool_success else "命令失败",
                    },
                )
            )

            if not tool_success:
                # 工具失败 → 任务失败
                progress.mark_failed("item-1", evidence="shell 工具失败")
                result = RunResult(
                    run_id=ctx.run_id,
                    session_id=session.session_id,
                    is_complete=False,
                    failure_reason="shell 工具失败",
                    summary={"steps": 1, "failure": "tool_failure"},
                )
                finish_run(
                    ctx,
                    bus,
                    is_complete=False,
                    failure_reason="shell 工具失败",
                )
                return result

            # 步骤 1 成功
            progress.mark_completed("item-1", evidence="shell 输出 hello")

            if self._publish_progress:
                bus.publish(
                    ctx.make_event(
                        EventType.PROGRESS_UPDATED,
                        payload={
                            "completed": 1,
                            "total": 2,
                            "ratio": 0.5,
                        },
                    )
                )

            # 模拟步骤 2：调用 file 工具
            cancel.check_cancelled()
            bus.publish(
                ctx.make_event(
                    EventType.TOOL_CALLED,
                    payload={
                        "tool_name": "file",
                        "args": {"path": "src/app.py"},
                        "step": 2,
                    },
                )
            )
            bus.publish(
                ctx.make_event(
                    EventType.TOOL_RESULT,
                    payload={
                        "tool_name": "file",
                        "success": True,
                        "output": "文件内容",
                    },
                )
            )
            progress.mark_completed("item-2", evidence="文件读取成功")

            # 模型声明 stop → 调用 CompletionGate 验收
            if self._verify_completion:
                # 准备验收器：手动标记通过
                registry = VerifierRegistry()
                manual = ManualVerifier()
                # 手动标记通过
                for c in contract.acceptance_criteria:
                    c.mark_passed(evidence="手动验收通过")
                registry.register("manual", manual)
                verifier = AcceptanceVerifierImpl(registry=registry)
                gate = CompletionGate(verifier=verifier)
                decision = gate.check(contract)
                self.last_completion_gate = gate

                if not decision.is_full_pass:
                    result = RunResult(
                        run_id=ctx.run_id,
                        session_id=session.session_id,
                        is_complete=False,
                        failure_reason="验收未通过",
                        summary={"steps": 2},
                    )
                    finish_run(
                        ctx,
                        bus,
                        is_complete=False,
                        failure_reason="验收未通过",
                    )
                    return result

            # 任务完成
            finish_run(
                ctx,
                bus,
                is_complete=True,
                extra_payload={"steps": 2},
            )
            return RunResult(
                run_id=ctx.run_id,
                session_id=session.session_id,
                is_complete=True,
                summary={"steps": 2, "tools_used": ["shell", "file"]},
            )
        except CancelRequested as exc:
            # 任务被取消
            finish_run(
                ctx,
                bus,
                is_complete=False,
                failure_reason=f"取消：{exc}",
                extra_payload={"cancelled": True},
            )
            return RunResult(
                run_id=ctx.run_id,
                session_id=session.session_id,
                is_cancelled=True,
                failure_reason=str(exc),
            )


# ============================================================
# 辅助：收集事件流
# ============================================================


def _collect_events(bus: EventBus) -> list:
    """收集事件总线上的所有事件。"""
    return list(bus.history)


def _event_types(bus: EventBus) -> list[str]:
    """收集事件类型序列。"""
    return [e.event_type.value for e in bus.history]


# ============================================================
# 端到端测试
# ============================================================


class TestEndToEndCodingTask:
    """端到端编码任务测试。"""

    @pytest.mark.asyncio
    async def test_successful_completion(self) -> None:
        """完整成功流程：CLI 输入 → 任务执行 → COMPLETED。"""
        runner = _MockCodingTaskRunner()
        app = CLIApp(runner=runner, project_id="e2e-test")

        result = await app.run_once("实现一个 hello world 函数")

        assert result.is_complete is True
        assert result.is_cancelled is False
        assert result.is_success is True
        assert result.status_label() == "COMPLETED"
        assert result.run_id != ""
        assert result.session_id != ""
        assert "steps" in result.summary

        # 验证 Session 与 Contract 已创建
        assert runner.last_session is not None
        assert runner.last_contract is not None
        assert runner.last_contract.intent == "实现一个 hello world 函数"

        # 验证事件流完整
        events = _event_types(app.bus)
        assert "run_started" in events
        assert "tool_called" in events
        assert "tool_result" in events
        assert "run_completed" in events

    @pytest.mark.asyncio
    async def test_event_flow_order(self) -> None:
        """事件流顺序：RUN_STARTED → TOOL_CALLED → TOOL_RESULT → ... → RUN_COMPLETED。"""
        runner = _MockCodingTaskRunner(publish_progress=False)
        app = CLIApp(runner=runner)

        await app.run_once("测试任务")

        events = _event_types(app.bus)
        # 首事件必须是 RUN_STARTED
        assert events[0] == "run_started"
        # 末事件必须是 RUN_COMPLETED
        assert events[-1] == "run_completed"
        # RUN_STARTED 之后应有 TOOL_CALLED
        assert "tool_called" in events
        tool_called_idx = events.index("tool_called")
        assert tool_called_idx > 0
        # TOOL_CALLED 之后应有 TOOL_RESULT
        assert "tool_result" in events
        tool_result_idx = events.index("tool_result")
        assert tool_result_idx > tool_called_idx

    @pytest.mark.asyncio
    async def test_task_failure(self) -> None:
        """任务失败流程：工具失败 → FAILED。"""
        runner = _MockCodingTaskRunner(simulate_failure=True)
        app = CLIApp(runner=runner)

        result = await app.run_once("会失败的任务")

        assert result.is_complete is False
        assert result.is_cancelled is False
        assert result.status_label() == "FAILED"
        assert result.failure_reason is not None
        assert "shell" in result.failure_reason or "工具" in result.failure_reason

        # 验证事件流以 RUN_FAILED 结尾
        events = _event_types(app.bus)
        assert events[0] == "run_started"
        assert events[-1] == "run_failed"

    @pytest.mark.asyncio
    async def test_task_cancellation(self) -> None:
        """任务取消流程：取消信号 → CANCELLED。"""
        # 创建一个在执行过程中取消的 runner
        class _CancelRunner:
            async def run(
                self, user_input: str, bus: EventBus, cancel: CancelController
            ) -> RunResult:
                session = Session.create(session_id="s-cancel", task_intent=user_input)
                contract = TaskContract(
                    contract_id="c-cancel",
                    intent=user_input,
                )
                ctx = start_run(session, contract, bus)
                # 在第一步前请求取消
                cancel.request_cancel(reason="用户取消")
                cancel.check_cancelled()  # 抛出 CancelRequested
                return RunResult(run_id=ctx.run_id, session_id=session.session_id)

        app = CLIApp(runner=_CancelRunner())
        result = await app.run_once("会被取消的任务")

        assert result.is_cancelled is True
        assert result.is_complete is False
        assert result.status_label() == "CANCELLED"

    @pytest.mark.asyncio
    async def test_progress_published(self) -> None:
        """PROGRESS_UPDATED 事件已发布。"""
        runner = _MockCodingTaskRunner(publish_progress=True)
        app = CLIApp(runner=runner)

        await app.run_once("有进度更新的任务")

        events = _event_types(app.bus)
        assert "progress_updated" in events

    @pytest.mark.asyncio
    async def test_completion_gate_invoked(self) -> None:
        """CompletionGate 已调用。"""
        runner = _MockCodingTaskRunner(verify_completion=True)
        app = CLIApp(runner=runner)

        await app.run_once("需要验收的任务")

        assert runner.last_completion_gate is not None
        # 验收门统计：至少 1 次 check，1 次 pass
        assert runner.last_completion_gate.check_count >= 1
        assert runner.last_completion_gate.pass_count >= 1

    @pytest.mark.asyncio
    async def test_progress_artifact_independent(self) -> None:
        """Progress 工件独立于聊天历史维护。"""
        runner = _MockCodingTaskRunner()
        app = CLIApp(runner=runner)

        await app.run_once("测试 Progress 独立性")

        # Progress 工件存在且独立
        assert runner.last_progress is not None
        assert len(runner.last_progress) == 2  # 两个进度项
        # 所有项已完成
        assert runner.last_progress.is_all_done() is True

    @pytest.mark.asyncio
    async def test_session_artifact_created(self) -> None:
        """Session 工件已创建。"""
        runner = _MockCodingTaskRunner()
        app = CLIApp(runner=runner)

        await app.run_once("测试 Session 创建")

        assert runner.last_session is not None
        assert runner.last_session.task_intent == "测试 Session 创建"
        assert runner.last_session.is_active() is True

    @pytest.mark.asyncio
    async def test_contract_with_acceptance_criteria(self) -> None:
        """任务契约包含验收标准。"""
        runner = _MockCodingTaskRunner()
        app = CLIApp(runner=runner)

        await app.run_once("测试契约")

        assert runner.last_contract is not None
        assert len(runner.last_contract.acceptance_criteria) >= 2
        # 所有验收标准已通过
        assert runner.last_contract.is_complete is True


# ============================================================
# 端到端 + 四问法验收集成测试
# ============================================================


class TestEndToEndWithFourQuestion:
    """端到端任务 + 四问法验收集成测试。"""

    @pytest.mark.asyncio
    async def test_full_pipeline_with_acceptance(self) -> None:
        """完整流水线：CLI 输入 → 任务执行 → 四问法验收全部达标。"""
        runner = _MockCodingTaskRunner(verify_completion=True)
        app = CLIApp(runner=runner)

        result = await app.run_once("实现并验收功能")

        # 任务成功完成
        assert result.is_complete is True

        # 收集四问法验收证据
        assert runner.last_session is not None
        assert runner.last_contract is not None
        assert runner.last_progress is not None
        assert runner.last_completion_gate is not None

        # 获取验收门最后一次决策
        decision = runner.last_completion_gate.last_decision
        assert decision is not None

        # 构造 AgentResult（基于事件流重建 trace）
        # 这里用事件流构造简化 trace
        trace: list[dict[str, Any]] = []
        events = _collect_events(app.bus)
        for event in events:
            if event.event_type.value == "tool_called":
                trace.append({
                    "phase": "plan",
                    "step": len(trace),
                    "action_kind": "tool_call",
                    "tool_name": event.payload.get("tool_name"),
                })
            elif event.event_type.value == "tool_result":
                trace.append({
                    "phase": "act",
                    "step": len(trace),
                    "tool_name": event.payload.get("tool_name"),
                    "success": event.payload.get("success", False),
                })

        from src.agent.state import AgentState
        from src.agent.types import AgentResult
        agent_result = AgentResult(
            contract_id=runner.last_contract.contract_id,
            final_state=AgentState.DONE,
            is_complete=True,
            steps_taken=2,
            time_used=0.5,
            tokens_used=200,
            trace=trace,
        )

        evidence = AcceptanceEvidence(
            agent_result=agent_result,
            session=runner.last_session,
            progress=runner.last_progress,
            completion_decision=decision,
            policy_gate_stats={"check_count": 0, "block_count": 0},
            verifier_results=None,
            has_memory_brief=False,
            tool_call_count=2,
            tool_success_count=2,
            tool_kinds={"shell", "file"},
        )

        acceptor = FourQuestionAcceptor()
        report = acceptor.verify(evidence)

        # T1 应达标（有 plan→act 序列，action 不同）
        assert report.get_result("T1").is_passed is True
        # T2 应达标（工具调用成功）
        assert report.get_result("T2").is_passed is True
        # T3 应达标（Session + Progress 存在）
        assert report.get_result("T3").is_passed is True
        # T4 应达标（CompletionGate 已调用）
        assert report.get_result("T4").is_passed is True

    @pytest.mark.asyncio
    async def test_failed_task_acceptance(self) -> None:
        """失败任务的四问法验收：T2 应 FAILED（无成功工具调用）。"""
        runner = _MockCodingTaskRunner(simulate_failure=True, verify_completion=False)
        app = CLIApp(runner=runner)

        result = await app.run_once("会失败的任务")
        assert result.is_complete is False

        # 构造证据（不包含成功工具调用）
        from src.agent.state import AgentState
        from src.agent.types import AgentResult
        agent_result = AgentResult(
            contract_id="c-fail",
            final_state=AgentState.FAILED,
            is_complete=False,
            steps_taken=1,
            time_used=0.1,
            tokens_used=50,
            trace=[
                {"phase": "plan", "step": 0, "action_kind": "tool_call", "tool_name": "shell"},
                {"phase": "act", "step": 0, "tool_name": "shell", "success": False},
            ],
        )

        evidence = AcceptanceEvidence(
            agent_result=agent_result,
            tool_call_count=1,
            tool_success_count=0,  # 无成功调用
            tool_kinds={"shell"},
        )

        acceptor = FourQuestionAcceptor()
        report = acceptor.verify(evidence)

        # T1 仍可能 PASSED（有 plan→act，但无 observe→plan 闭环）
        # T2 应 FAILED（无成功工具调用）
        assert report.get_result("T2").status is QuestionStatus.FAILED
        assert report.is_all_passed is False
