"""四问法达标验收器测试用例。

对应 spec SubTask 19.1-19.4：验证 T1-T4 各自达标判定。

覆盖：
- QuestionResult 数据结构与序列化
- AcceptanceReport 聚合与统计
- AcceptanceEvidence 序列化
- T1 验收：闭环检测、观察改变行动、无进展检测、重新规划
- T2 验收：工具调用、成功调用、工具种类多样
- T3 验收：Session/Progress/Checkpoint/记忆简报
- T4 验收：CompletionGate/PolicyGate/VerifierResult
- 端到端：完整证据集合 → is_all_passed=True
"""

from __future__ import annotations

from typing import Any

import pytest

from src.acceptance.four_question import (
    AcceptanceEvidence,
    AcceptanceReport,
    FourQuestionAcceptor,
    QuestionResult,
    QuestionStatus,
    T1_EVIDENCE_KEYS,
    T2_EVIDENCE_KEYS,
    T3_EVIDENCE_KEYS,
    T4_EVIDENCE_KEYS,
)
from src.agent.state import AgentState
from src.agent.types import AgentResult
from src.observability.completion_gate import CompletionDecision
from src.observability.verifier import VerificationResult
from src.session.checkpoint import Checkpoint
from src.session.progress import Progress
from src.session.types import Session


# ============================================================
# 辅助工厂
# ============================================================


def _make_agent_result(
    *,
    trace: list[dict[str, Any]] | None = None,
    final_state: AgentState = AgentState.DONE,
    is_complete: bool = True,
) -> AgentResult:
    """构造 AgentResult 测试实例。"""
    return AgentResult(
        contract_id="contract-test",
        final_state=final_state,
        is_complete=is_complete,
        steps_taken=len(trace or []),
        time_used=0.5,
        tokens_used=100,
        trace=trace or [],
    )


def _make_session(session_id: str = "s-test") -> Session:
    """构造 Session 测试实例。"""
    return Session.create(
        session_id=session_id,
        project_id="loom",
        task_intent="测试任务",
    )


def _make_progress(session_id: str = "s-test") -> Progress:
    """构造 Progress 测试实例（含 2 个进度项）。"""
    progress = Progress(session_id=session_id)
    progress.add_item("item-1", "实现功能 A")
    progress.add_item("item-2", "编写测试")
    return progress


def _make_checkpoint(
    session: Session | None = None,
    progress: Progress | None = None,
) -> Checkpoint:
    """构造 Checkpoint 测试实例。"""
    session = session or _make_session()
    progress = progress or _make_progress(session.session_id)
    return Checkpoint(
        checkpoint_id="cp-test",
        session_id=session.session_id,
        timestamp="2026-07-04T00:00:00",
        session_state=session.to_dict(),
        progress_state=progress.to_dict(),
        label="test",
    )


def _make_decision(
    *,
    total: int = 3,
    passed: int = 3,
    approved: bool = True,
) -> CompletionDecision:
    """构造 CompletionDecision 测试实例。"""
    return CompletionDecision(
        approved=approved,
        reason="测试通过" if approved else "测试未通过",
        contract_id="contract-test",
        total_criteria=total,
        passed_count=passed,
        failed_criteria=[] if passed == total else ["未通过项"],
        results=[],
        checked_at="2026-07-04T00:00:00",
        duration_seconds=0.5,
    )


def _make_verification_result(
    *,
    passed: bool = True,
    description: str = "测试通过",
) -> VerificationResult:
    """构造 VerificationResult 测试实例。"""
    return VerificationResult(
        criteria_description=description,
        verifier="test",
        passed=passed,
        evidence="exit_code=0" if passed else "exit_code=1",
        failure_reason=None if passed else "测试失败",
        duration_seconds=0.3,
    )


# ============================================================
# 证据键名常量
# ============================================================


class TestEvidenceKeys:
    """证据键名常量测试。"""

    def test_t1_keys_contains_closed_loop(self) -> None:
        """T1 证据键应包含闭环检测。"""
        assert "closed_loop_phases" in T1_EVIDENCE_KEYS
        assert "observation_changes_action" in T1_EVIDENCE_KEYS

    def test_t2_keys_contains_tool_call(self) -> None:
        """T2 证据键应包含工具调用。"""
        assert "tool_call_exists" in T2_EVIDENCE_KEYS
        assert "tool_success_exists" in T2_EVIDENCE_KEYS

    def test_t3_keys_contains_session(self) -> None:
        """T3 证据键应包含 Session。"""
        assert "session_exists" in T3_EVIDENCE_KEYS
        assert "progress_persisted" in T3_EVIDENCE_KEYS

    def test_t4_keys_contains_completion_gate(self) -> None:
        """T4 证据键应包含 CompletionGate。"""
        assert "completion_gate_invoked" in T4_EVIDENCE_KEYS
        assert "policy_gate_exists" in T4_EVIDENCE_KEYS


# ============================================================
# QuestionResult 测试
# ============================================================


class TestQuestionResult:
    """QuestionResult 数据结构测试。"""

    def test_default_values(self) -> None:
        """默认值测试。"""
        result = QuestionResult(
            question="T1",
            title="运行时闭环",
            status=QuestionStatus.PASSED,
        )
        assert result.question == "T1"
        assert result.title == "运行时闭环"
        assert result.status is QuestionStatus.PASSED
        assert result.evidence == []
        assert result.failures == []
        assert result.checks_total == 0
        assert result.checks_passed == 0

    def test_is_passed(self) -> None:
        """is_passed 属性。"""
        result = QuestionResult(
            question="T1",
            title="t",
            status=QuestionStatus.PASSED,
        )
        assert result.is_passed is True
        assert result.is_skipped is False

    def test_is_skipped(self) -> None:
        """is_skipped 属性。"""
        result = QuestionResult(
            question="T1",
            title="t",
            status=QuestionStatus.SKIPPED,
        )
        assert result.is_passed is False
        assert result.is_skipped is True

    def test_failed_status(self) -> None:
        """FAILED 状态。"""
        result = QuestionResult(
            question="T1",
            title="t",
            status=QuestionStatus.FAILED,
        )
        assert result.is_passed is False
        assert result.is_skipped is False

    def test_to_dict(self) -> None:
        """to_dict 序列化。"""
        result = QuestionResult(
            question="T1",
            title="运行时闭环",
            status=QuestionStatus.PASSED,
            evidence=["闭环存在"],
            failures=[],
            checks_total=4,
            checks_passed=3,
        )
        data = result.to_dict()
        assert data["question"] == "T1"
        assert data["title"] == "运行时闭环"
        assert data["status"] == "passed"
        assert data["evidence"] == ["闭环存在"]
        assert data["checks_total"] == 4
        assert data["checks_passed"] == 3


# ============================================================
# AcceptanceReport 测试
# ============================================================


class TestAcceptanceReport:
    """AcceptanceReport 聚合测试。"""

    def test_empty_report(self) -> None:
        """空报告。"""
        report = AcceptanceReport()
        assert report.results == []
        assert report.is_all_passed is False
        assert report.passed_count == 0
        assert report.failed_count == 0
        assert report.skipped_count == 0

    def test_all_passed(self) -> None:
        """全部达标。"""
        report = AcceptanceReport(
            results=[
                QuestionResult("T1", "t", QuestionStatus.PASSED),
                QuestionResult("T2", "t", QuestionStatus.PASSED),
                QuestionResult("T3", "t", QuestionStatus.PASSED),
                QuestionResult("T4", "t", QuestionStatus.PASSED),
            ]
        )
        assert report.is_all_passed is True
        assert report.passed_count == 4
        assert report.failed_count == 0
        assert report.skipped_count == 0

    def test_partial_passed(self) -> None:
        """部分达标。"""
        report = AcceptanceReport(
            results=[
                QuestionResult("T1", "t", QuestionStatus.PASSED),
                QuestionResult("T2", "t", QuestionStatus.FAILED),
                QuestionResult("T3", "t", QuestionStatus.SKIPPED),
                QuestionResult("T4", "t", QuestionStatus.PASSED),
            ]
        )
        assert report.is_all_passed is False
        assert report.passed_count == 2
        assert report.failed_count == 1
        assert report.skipped_count == 1

    def test_get_result(self) -> None:
        """get_result 按 question 查找。"""
        report = AcceptanceReport(
            results=[
                QuestionResult("T1", "t", QuestionStatus.PASSED),
                QuestionResult("T2", "t", QuestionStatus.FAILED),
            ]
        )
        assert report.get_result("T1") is not None
        assert report.get_result("T1").is_passed is True
        assert report.get_result("T2") is not None
        assert report.get_result("T2").status is QuestionStatus.FAILED
        assert report.get_result("T5") is None

    def test_summary(self) -> None:
        """summary 摘要。"""
        report = AcceptanceReport(
            results=[
                QuestionResult("T1", "t", QuestionStatus.PASSED),
                QuestionResult("T2", "t", QuestionStatus.FAILED),
            ]
        )
        s = report.summary()
        assert s["is_all_passed"] is False
        assert s["passed_count"] == 1
        assert s["failed_count"] == 1
        assert s["total"] == 2
        assert "T1" in s["questions"]

    def test_to_dict(self) -> None:
        """to_dict 序列化。"""
        report = AcceptanceReport(
            results=[QuestionResult("T1", "t", QuestionStatus.PASSED)]
        )
        data = report.to_dict()
        assert "results" in data
        assert len(data["results"]) == 1
        assert data["is_all_passed"] is True
        assert data["passed_count"] == 1


# ============================================================
# AcceptanceEvidence 测试
# ============================================================


class TestAcceptanceEvidence:
    """AcceptanceEvidence 测试。"""

    def test_default_values(self) -> None:
        """默认值。"""
        evidence = AcceptanceEvidence()
        assert evidence.agent_result is None
        assert evidence.session is None
        assert evidence.progress is None
        assert evidence.checkpoint is None
        assert evidence.completion_decision is None
        assert evidence.policy_gate_stats is None
        assert evidence.verifier_results is None
        assert evidence.has_memory_brief is False
        assert evidence.tool_call_count == 0
        assert evidence.tool_success_count == 0
        assert evidence.tool_kinds == set()

    def test_to_dict(self) -> None:
        """to_dict 序列化。"""
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(),
            session=_make_session(),
            progress=_make_progress(),
            has_memory_brief=True,
            tool_call_count=5,
            tool_success_count=4,
            tool_kinds={"shell", "file"},
        )
        data = evidence.to_dict()
        assert data["has_agent_result"] is True
        assert data["has_session"] is True
        assert data["has_progress"] is True
        assert data["has_checkpoint"] is False
        assert data["has_memory_brief"] is True
        assert data["tool_call_count"] == 5
        assert data["tool_success_count"] == 4
        assert "shell" in data["tool_kinds"]
        assert "file" in data["tool_kinds"]

    def test_to_dict_with_verifier_results(self) -> None:
        """to_dict 含验收器结果。"""
        evidence = AcceptanceEvidence(
            verifier_results=[
                _make_verification_result(passed=True),
                _make_verification_result(passed=False),
            ]
        )
        data = evidence.to_dict()
        assert data["verifier_results_count"] == 2


# ============================================================
# T1 验收测试
# ============================================================


class TestT1Verification:
    """T1（运行时闭环）验收测试。"""

    def test_skipped_without_agent_result(self) -> None:
        """缺少 AgentResult → SKIPPED。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence()
        report = acceptor.verify(evidence)
        t1 = report.get_result("T1")
        assert t1 is not None
        assert t1.status is QuestionStatus.SKIPPED
        assert "缺少 AgentResult 证据" in t1.failures

    def test_failed_with_empty_trace(self) -> None:
        """空 trace → FAILED。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=[])
        )
        report = acceptor.verify(evidence)
        t1 = report.get_result("T1")
        assert t1 is not None
        assert t1.status is QuestionStatus.FAILED

    def test_passed_with_closed_loop(self) -> None:
        """存在 plan→act→observe→plan 闭环 → PASSED。"""
        acceptor = FourQuestionAcceptor()
        trace = [
            {"phase": "plan", "step": 0, "action_kind": "tool_call", "tool_name": "shell"},
            {"phase": "act", "step": 0, "tool_name": "shell", "success": True},
            {"phase": "observe", "step": 0, "no_progress": 0, "output_preview": "ok"},
            {"phase": "plan", "step": 1, "action_kind": "tool_call", "tool_name": "file"},
            {"phase": "act", "step": 1, "tool_name": "file", "success": True},
            {"phase": "observe", "step": 1, "no_progress": 0, "output_preview": "done"},
        ]
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=trace)
        )
        report = acceptor.verify(evidence)
        t1 = report.get_result("T1")
        assert t1 is not None
        assert t1.status is QuestionStatus.PASSED
        assert any("闭环" in e for e in t1.evidence)

    def test_passed_with_action_changed(self) -> None:
        """相邻 plan action 不同 → PASSED（即使无完整闭环）。"""
        acceptor = FourQuestionAcceptor()
        # 不构成 plan→act→observe→plan，但 plan 之间 action 不同
        trace = [
            {"phase": "plan", "step": 0, "action_kind": "tool_call", "tool_name": "shell"},
            {"phase": "plan", "step": 1, "action_kind": "tool_call", "tool_name": "file"},
        ]
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=trace)
        )
        report = acceptor.verify(evidence)
        t1 = report.get_result("T1")
        assert t1 is not None
        assert t1.status is QuestionStatus.PASSED

    def test_failed_with_repeated_action(self) -> None:
        """无闭环且 action 重复 → FAILED。"""
        acceptor = FourQuestionAcceptor()
        trace = [
            {"phase": "plan", "step": 0, "action_kind": "tool_call", "tool_name": "shell"},
            {"phase": "plan", "step": 1, "action_kind": "tool_call", "tool_name": "shell"},
        ]
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=trace)
        )
        report = acceptor.verify(evidence)
        t1 = report.get_result("T1")
        assert t1 is not None
        assert t1.status is QuestionStatus.FAILED

    def test_no_progress_detected(self) -> None:
        """无进展检测触发。"""
        acceptor = FourQuestionAcceptor()
        trace = [
            {"phase": "plan", "step": 0, "action_kind": "tool_call", "tool_name": "shell"},
            {"phase": "act", "step": 0, "tool_name": "shell", "success": True},
            {"phase": "observe", "step": 0, "no_progress": 2, "output_preview": "ok"},
            {"phase": "plan", "step": 1, "action_kind": "tool_call", "tool_name": "file"},
        ]
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=trace)
        )
        report = acceptor.verify(evidence)
        t1 = report.get_result("T1")
        assert t1 is not None
        assert any("无进展" in e for e in t1.evidence)

    def test_replan_triggered(self) -> None:
        """重新规划触发。"""
        acceptor = FourQuestionAcceptor()
        trace = [
            {"phase": "plan", "step": 0, "action_kind": "tool_call", "tool_name": "shell"},
            {"phase": "replan", "step": 0, "reason": "无进展", "replan_count": 1},
            {"phase": "plan", "step": 1, "action_kind": "tool_call", "tool_name": "file"},
        ]
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=trace)
        )
        report = acceptor.verify(evidence)
        t1 = report.get_result("T1")
        assert t1 is not None
        assert any("重新规划" in e for e in t1.evidence)

    def test_full_evidence_passed(self) -> None:
        """完整 T1 证据（闭环+action变化+无进展+replan）。"""
        acceptor = FourQuestionAcceptor()
        trace = [
            {"phase": "plan", "step": 0, "action_kind": "tool_call", "tool_name": "shell"},
            {"phase": "act", "step": 0, "tool_name": "shell", "success": True},
            {"phase": "observe", "step": 0, "no_progress": 1, "output_preview": "ok"},
            {"phase": "replan", "step": 0, "reason": "无进展", "replan_count": 1},
            {"phase": "plan", "step": 1, "action_kind": "tool_call", "tool_name": "file"},
            {"phase": "act", "step": 1, "tool_name": "file", "success": True},
            {"phase": "observe", "step": 1, "no_progress": 0, "output_preview": "done"},
            {"phase": "plan", "step": 2, "action_kind": "stop", "tool_name": None},
        ]
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=trace)
        )
        report = acceptor.verify(evidence)
        t1 = report.get_result("T1")
        assert t1 is not None
        assert t1.status is QuestionStatus.PASSED
        assert t1.checks_passed == 4
        assert t1.checks_total == 4


# ============================================================
# T2 验收测试
# ============================================================


class TestT2Verification:
    """T2（环境行动接口）验收测试。"""

    def test_skipped_without_evidence(self) -> None:
        """缺少工具调用证据 → SKIPPED。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence()
        report = acceptor.verify(evidence)
        t2 = report.get_result("T2")
        assert t2 is not None
        assert t2.status is QuestionStatus.SKIPPED

    def test_failed_with_zero_calls(self) -> None:
        """工具调用 0 次 → FAILED。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=[])
        )
        report = acceptor.verify(evidence)
        t2 = report.get_result("T2")
        assert t2 is not None
        assert t2.status is QuestionStatus.FAILED

    def test_passed_with_explicit_stats(self) -> None:
        """显式统计 → PASSED。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(
            tool_call_count=5,
            tool_success_count=4,
            tool_kinds={"shell", "file", "edit"},
        )
        report = acceptor.verify(evidence)
        t2 = report.get_result("T2")
        assert t2 is not None
        assert t2.status is QuestionStatus.PASSED
        assert t2.checks_passed == 3

    def test_passed_with_trace_inference(self) -> None:
        """从 trace 推断工具调用 → PASSED。"""
        acceptor = FourQuestionAcceptor()
        trace = [
            {"phase": "plan", "step": 0, "action_kind": "tool_call", "tool_name": "shell"},
            {"phase": "act", "step": 0, "tool_name": "shell", "success": True},
            {"phase": "plan", "step": 1, "action_kind": "tool_call", "tool_name": "file"},
            {"phase": "act", "step": 1, "tool_name": "file", "success": True},
        ]
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=trace)
        )
        report = acceptor.verify(evidence)
        t2 = report.get_result("T2")
        assert t2 is not None
        assert t2.status is QuestionStatus.PASSED
        assert any("trace" in str(e) or "推断" in str(e) or "工具调用" in e for e in t2.evidence)

    def test_failed_with_all_failed_calls(self) -> None:
        """所有工具调用失败 → FAILED。"""
        acceptor = FourQuestionAcceptor()
        trace = [
            {"phase": "act", "step": 0, "tool_name": "shell", "success": False},
            {"phase": "act", "step": 1, "tool_name": "file", "success": False},
        ]
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=trace)
        )
        report = acceptor.verify(evidence)
        t2 = report.get_result("T2")
        assert t2 is not None
        assert t2.status is QuestionStatus.FAILED

    def test_single_tool_kind_warning(self) -> None:
        """工具种类单一（不阻断 PASSED，但记录失败）。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(
            tool_call_count=3,
            tool_success_count=3,
            tool_kinds={"shell"},  # 仅一种
        )
        report = acceptor.verify(evidence)
        t2 = report.get_result("T2")
        assert t2 is not None
        assert t2.status is QuestionStatus.PASSED  # 核心证据成立
        assert any("种类单一" in f for f in t2.failures)


# ============================================================
# T3 验收测试
# ============================================================


class TestT3Verification:
    """T3（任务感知上下文）验收测试。"""

    def test_skipped_without_evidence(self) -> None:
        """缺少所有证据 → SKIPPED。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence()
        report = acceptor.verify(evidence)
        t3 = report.get_result("T3")
        assert t3 is not None
        assert t3.status is QuestionStatus.SKIPPED

    def test_failed_with_only_session(self) -> None:
        """仅有 Session → FAILED（缺 Progress）。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(session=_make_session())
        report = acceptor.verify(evidence)
        t3 = report.get_result("T3")
        assert t3 is not None
        assert t3.status is QuestionStatus.FAILED
        assert any("Progress" in f for f in t3.failures)

    def test_passed_with_session_and_progress(self) -> None:
        """Session + Progress → PASSED。"""
        acceptor = FourQuestionAcceptor()
        session = _make_session()
        evidence = AcceptanceEvidence(
            session=session,
            progress=_make_progress(session.session_id),
        )
        report = acceptor.verify(evidence)
        t3 = report.get_result("T3")
        assert t3 is not None
        assert t3.status is QuestionStatus.PASSED
        assert any("Session" in e for e in t3.evidence)
        assert any("Progress" in e for e in t3.evidence)

    def test_checkpoint_restorable(self) -> None:
        """Checkpoint 可恢复。"""
        acceptor = FourQuestionAcceptor()
        session = _make_session()
        progress = _make_progress(session.session_id)
        evidence = AcceptanceEvidence(
            session=session,
            progress=progress,
            checkpoint=_make_checkpoint(session, progress),
        )
        report = acceptor.verify(evidence)
        t3 = report.get_result("T3")
        assert t3 is not None
        assert t3.status is QuestionStatus.PASSED
        assert any("Checkpoint" in e for e in t3.evidence)

    def test_memory_brief_built(self) -> None:
        """记忆简报已构建。"""
        acceptor = FourQuestionAcceptor()
        session = _make_session()
        evidence = AcceptanceEvidence(
            session=session,
            progress=_make_progress(session.session_id),
            has_memory_brief=True,
        )
        report = acceptor.verify(evidence)
        t3 = report.get_result("T3")
        assert t3 is not None
        assert t3.status is QuestionStatus.PASSED
        assert any("记忆简报" in e for e in t3.evidence)

    def test_full_evidence_passed(self) -> None:
        """完整 T3 证据。"""
        acceptor = FourQuestionAcceptor()
        session = _make_session()
        progress = _make_progress(session.session_id)
        evidence = AcceptanceEvidence(
            session=session,
            progress=progress,
            checkpoint=_make_checkpoint(session, progress),
            has_memory_brief=True,
        )
        report = acceptor.verify(evidence)
        t3 = report.get_result("T3")
        assert t3 is not None
        assert t3.status is QuestionStatus.PASSED
        assert t3.checks_passed == 4


# ============================================================
# T4 验收测试
# ============================================================


class TestT4Verification:
    """T4（独立控制验证）验收测试。"""

    def test_skipped_without_evidence(self) -> None:
        """缺少所有证据 → SKIPPED。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence()
        report = acceptor.verify(evidence)
        t4 = report.get_result("T4")
        assert t4 is not None
        assert t4.status is QuestionStatus.SKIPPED

    def test_passed_with_completion_decision_full(self) -> None:
        """CompletionDecision 全通过 → PASSED。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(
            completion_decision=_make_decision(total=3, passed=3, approved=True),
        )
        report = acceptor.verify(evidence)
        t4 = report.get_result("T4")
        assert t4 is not None
        assert t4.status is QuestionStatus.PASSED
        assert any("CompletionGate" in e for e in t4.evidence)
        assert any("全部通过" in e for e in t4.evidence)

    def test_passed_with_completion_decision_partial(self) -> None:
        """CompletionDecision 部分通过 → PASSED（核心证据成立）。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(
            completion_decision=_make_decision(total=3, passed=2, approved=False),
        )
        report = acceptor.verify(evidence)
        t4 = report.get_result("T4")
        assert t4 is not None
        assert t4.status is QuestionStatus.PASSED  # 核心证据成立
        assert any("未全部通过" in f for f in t4.failures)

    def test_passed_with_policy_gate_stats(self) -> None:
        """PolicyGate 统计 → PASSED。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(
            policy_gate_stats={"check_count": 5, "block_count": 1},
        )
        report = acceptor.verify(evidence)
        t4 = report.get_result("T4")
        assert t4 is not None
        assert t4.status is QuestionStatus.PASSED
        assert any("PolicyGate" in e for e in t4.evidence)

    def test_passed_with_verifier_results_all_passed(self) -> None:
        """Verifier 结果全部通过 → PASSED。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(
            verifier_results=[
                _make_verification_result(passed=True),
                _make_verification_result(passed=True),
            ]
        )
        report = acceptor.verify(evidence)
        t4 = report.get_result("T4")
        assert t4 is not None
        assert t4.status is QuestionStatus.PASSED
        assert any("全部通过" in e for e in t4.evidence)

    def test_passed_with_verifier_results_partial(self) -> None:
        """Verifier 结果部分通过 → PASSED（核心证据成立）。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(
            verifier_results=[
                _make_verification_result(passed=True),
                _make_verification_result(passed=False),
            ]
        )
        report = acceptor.verify(evidence)
        t4 = report.get_result("T4")
        assert t4 is not None
        assert t4.status is QuestionStatus.PASSED
        assert any("未全部通过" in f for f in t4.failures)

    def test_full_evidence_passed(self) -> None:
        """完整 T4 证据。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(
            completion_decision=_make_decision(total=3, passed=3, approved=True),
            policy_gate_stats={"check_count": 5, "block_count": 1},
            verifier_results=[
                _make_verification_result(passed=True),
                _make_verification_result(passed=True),
            ],
        )
        report = acceptor.verify(evidence)
        t4 = report.get_result("T4")
        assert t4 is not None
        assert t4.status is QuestionStatus.PASSED
        assert t4.checks_passed == 5


# ============================================================
# 端到端验收测试
# ============================================================


class TestEndToEndAcceptance:
    """端到端四问法验收测试。"""

    def test_all_passed_with_full_evidence(self) -> None:
        """完整证据集合 → 全部达标。"""
        acceptor = FourQuestionAcceptor()
        session = _make_session()
        progress = _make_progress(session.session_id)
        trace = [
            {"phase": "plan", "step": 0, "action_kind": "tool_call", "tool_name": "shell"},
            {"phase": "act", "step": 0, "tool_name": "shell", "success": True},
            {"phase": "observe", "step": 0, "no_progress": 0, "output_preview": "ok"},
            {"phase": "plan", "step": 1, "action_kind": "tool_call", "tool_name": "file"},
            {"phase": "act", "step": 1, "tool_name": "file", "success": True},
            {"phase": "observe", "step": 1, "no_progress": 0, "output_preview": "done"},
            {"phase": "plan", "step": 2, "action_kind": "stop", "tool_name": None},
        ]
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=trace),
            session=session,
            progress=progress,
            checkpoint=_make_checkpoint(session, progress),
            completion_decision=_make_decision(total=3, passed=3, approved=True),
            policy_gate_stats={"check_count": 5, "block_count": 1},
            verifier_results=[
                _make_verification_result(passed=True),
                _make_verification_result(passed=True),
            ],
            has_memory_brief=True,
            tool_call_count=2,
            tool_success_count=2,
            tool_kinds={"shell", "file"},
        )
        report = acceptor.verify(evidence)
        assert report.is_all_passed is True
        assert report.passed_count == 4
        assert report.failed_count == 0
        assert report.skipped_count == 0

    def test_partial_passed(self) -> None:
        """部分达标（T2 失败）。"""
        acceptor = FourQuestionAcceptor()
        session = _make_session()
        # T1 有闭环，T2 无工具调用，T3 有 Session+Progress，T4 有 decision
        trace = [
            {"phase": "plan", "step": 0, "action_kind": "tool_call", "tool_name": "shell"},
            {"phase": "act", "step": 0, "tool_name": "shell", "success": False},  # 失败
            {"phase": "observe", "step": 0, "no_progress": 1, "output_preview": "fail"},
            {"phase": "plan", "step": 1, "action_kind": "stop", "tool_name": None},
        ]
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(trace=trace, is_complete=False, final_state=AgentState.FAILED),
            session=session,
            progress=_make_progress(session.session_id),
            completion_decision=_make_decision(total=3, passed=2, approved=False),
        )
        report = acceptor.verify(evidence)
        # T1 PASSED（有闭环），T2 FAILED（无成功调用），T3 PASSED，T4 PASSED
        assert report.get_result("T1").is_passed is True
        assert report.get_result("T2").status is QuestionStatus.FAILED
        assert report.get_result("T3").is_passed is True
        assert report.get_result("T4").is_passed is True
        assert report.is_all_passed is False
        assert report.failed_count == 1

    def test_all_skipped_with_empty_evidence(self) -> None:
        """空证据 → 全部 SKIPPED。"""
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence()
        report = acceptor.verify(evidence)
        assert report.skipped_count == 4
        assert report.is_all_passed is False

    def test_report_serialization(self) -> None:
        """报告序列化。"""
        acceptor = FourQuestionAcceptor()
        session = _make_session()
        evidence = AcceptanceEvidence(
            agent_result=_make_agent_result(
                trace=[
                    {"phase": "plan", "step": 0, "action_kind": "tool_call", "tool_name": "shell"},
                    {"phase": "act", "step": 0, "tool_name": "shell", "success": True},
                    {"phase": "observe", "step": 0, "no_progress": 0, "output_preview": "ok"},
                    {"phase": "plan", "step": 1, "action_kind": "stop", "tool_name": None},
                ]
            ),
            session=session,
            progress=_make_progress(session.session_id),
            completion_decision=_make_decision(total=2, passed=2, approved=True),
        )
        report = acceptor.verify(evidence)
        data = report.to_dict()
        assert "results" in data
        assert len(data["results"]) == 4
        questions = [r["question"] for r in data["results"]]
        assert questions == ["T1", "T2", "T3", "T4"]
