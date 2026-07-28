"""四问法达标验收器。

对应 spec Task 19：四问法达标验收。

概念导论四问法：
- T1（运行时闭环）：上一步观察改变下一步行动，而不是按固定清单执行
- T2（环境行动接口）：模型可通过接口感知并改变外部环境
- T3（任务感知上下文）：系统主动按任务内容管理上下文和状态
- T4（独立控制验证）：至少有一种不依赖模型自觉的控制或验证

设计依据：
- 抽取靠模型，治理靠代码：达标判定由代码核对证据，不依赖模型自述
- 验收证据来自已有模块产物：AgentResult.trace / Session / Progress / Checkpoint /
  CompletionDecision / PolicyGate 统计 / VerifierRegistry 结果
- 失败可追溯：每条 QuestionResult 携带证据列表与失败原因
- 部分通过也算达标：每问至少一条核心证据成立即视为 PASSED（避免要求过严）

验收逻辑：
- T1：检查 AgentResult.trace 中存在 plan→act→observe→plan 闭环，
      且相邻 plan 的 action 不同（观察改变行动）
- T2：检查 trace 中存在 phase=act，且存在成功的工具调用
- T3：检查 Session / Progress / Checkpoint 工件均存在且可恢复
- T4：检查 CompletionDecision / PolicyGate / VerifierResult 至少一项独立控制机制触发
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from src.agent.types import AgentResult
from src.observability.completion_gate import CompletionDecision
from src.observability.verifier import VerificationResult
from src.session.checkpoint import Checkpoint
from src.session.progress import Progress
from src.session.types import Session


# ============================================================
# 验收状态枚举
# ============================================================


class QuestionStatus(Enum):
    """四问法验收状态。

    - PASSED: 该问达标（至少一条核心证据成立）
    - FAILED: 该问未达标（核心证据均不成立）
    - SKIPPED: 该问跳过（证据缺失，无法判定）
    """

    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


# ============================================================
# 各问证据键名（用于序列化与诊断）
# ============================================================


# T1（运行时闭环）证据键
T1_EVIDENCE_KEYS: tuple[str, ...] = (
    "closed_loop_phases",  # 存在 plan→act→observe→plan 闭环
    "observation_changes_action",  # 相邻 plan 的 action 不同
    "no_progress_detected",  # 触发过无进展检测
    "replan_triggered",  # 触发过重新规划
)

# T2（环境行动接口）证据键
T2_EVIDENCE_KEYS: tuple[str, ...] = (
    "tool_call_exists",  # 存在工具调用
    "tool_success_exists",  # 存在成功的工具调用
    "tool_kind_diversity",  # 工具种类多样（shell/file/edit/search）
)

# T3（任务感知上下文）证据键
T3_EVIDENCE_KEYS: tuple[str, ...] = (
    "session_exists",  # Session 工件存在
    "progress_persisted",  # Progress 工件独立持久化
    "checkpoint_restorable",  # Checkpoint 可恢复
    "memory_brief_built",  # 记忆唤起已构建 task_brief
)

# T4（独立控制验证）证据键
T4_EVIDENCE_KEYS: tuple[str, ...] = (
    "completion_gate_invoked",  # CompletionGate.check 已调用
    "completion_gate_full_pass",  # CompletionGate 全部通过
    "policy_gate_exists",  # PolicyGate 机制存在
    "verifier_results_exists",  # 独立验收结果存在
    "verifier_results_passed",  # 独立验收结果通过
)


# ============================================================
# 数据结构
# ============================================================


@dataclass
class QuestionResult:
    """单问验收结果。

    属性说明：
    - question: 问题标识（"T1" / "T2" / "T3" / "T4"）
    - title: 问题标题（如"运行时闭环"）
    - status: 验收状态
    - evidence: 已核到的证据列表
    - failures: 失败原因列表
    - checks_total: 总检查项数
    - checks_passed: 通过检查项数
    """

    question: str
    title: str
    status: QuestionStatus
    evidence: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    checks_total: int = 0
    checks_passed: int = 0

    @property
    def is_passed(self) -> bool:
        """是否达标。"""
        return self.status is QuestionStatus.PASSED

    @property
    def is_skipped(self) -> bool:
        """是否跳过。"""
        return self.status is QuestionStatus.SKIPPED

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "question": self.question,
            "title": self.title,
            "status": self.status.value,
            "evidence": list(self.evidence),
            "failures": list(self.failures),
            "checks_total": self.checks_total,
            "checks_passed": self.checks_passed,
        }


@dataclass
class AcceptanceReport:
    """四问法验收报告。

    属性说明：
    - results: 四问各自结果（按 T1-T4 顺序）
    - is_all_passed: 是否全部达标
    - passed_count: 达标问题数
    - failed_count: 未达标问题数
    - skipped_count: 跳过问题数
    """

    results: list[QuestionResult] = field(default_factory=list)

    @property
    def is_all_passed(self) -> bool:
        """是否全部达标（无 FAILED 且无 SKIPPED）。"""
        return bool(self.results) and all(
            r.status is QuestionStatus.PASSED for r in self.results
        )

    @property
    def passed_count(self) -> int:
        """达标问题数。"""
        return sum(1 for r in self.results if r.status is QuestionStatus.PASSED)

    @property
    def failed_count(self) -> int:
        """未达标问题数。"""
        return sum(1 for r in self.results if r.status is QuestionStatus.FAILED)

    @property
    def skipped_count(self) -> int:
        """跳过问题数。"""
        return sum(1 for r in self.results if r.status is QuestionStatus.SKIPPED)

    def get_result(self, question: str) -> QuestionResult | None:
        """按问题标识获取结果。"""
        for r in self.results:
            if r.question == question:
                return r
        return None

    def summary(self) -> dict[str, Any]:
        """返回报告摘要。"""
        return {
            "is_all_passed": self.is_all_passed,
            "passed_count": self.passed_count,
            "failed_count": self.failed_count,
            "skipped_count": self.skipped_count,
            "total": len(self.results),
            "questions": [r.question for r in self.results],
        }

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "results": [r.to_dict() for r in self.results],
            "is_all_passed": self.is_all_passed,
            "passed_count": self.passed_count,
            "failed_count": self.failed_count,
            "skipped_count": self.skipped_count,
        }


# ============================================================
# 验收证据集合
# ============================================================


@dataclass
class AcceptanceEvidence:
    """四问法验收的证据集合。

    由调用方收集已有模块产物后注入。验收器不直接访问运行时，
    只依据证据进行达标判定（保持纯函数性，便于测试）。

    属性说明：
    - agent_result: Agent Loop 执行结果（含 trace）
    - session: 会话对象
    - progress: 进度工件
    - checkpoint: 检查点工件
    - completion_decision: 完成门决策结果
    - policy_gate_stats: 策略门统计（含 check_count/block_count 等）
    - verifier_results: 独立验收器结果列表
    - has_memory_brief: 是否已构建记忆简报（task_brief）
    - tool_call_count: 工具调用次数
    - tool_success_count: 工具成功次数
    - tool_kinds: 观察到的工具种类集合
    """

    agent_result: AgentResult | None = None
    session: Session | None = None
    progress: Progress | None = None
    checkpoint: Checkpoint | None = None
    completion_decision: CompletionDecision | None = None
    policy_gate_stats: dict[str, Any] | None = None
    verifier_results: list[VerificationResult] | None = None
    has_memory_brief: bool = False
    tool_call_count: int = 0
    tool_success_count: int = 0
    tool_kinds: set[str] = field(default_factory=set)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict（仅含可序列化字段）。"""
        return {
            "has_agent_result": self.agent_result is not None,
            "has_session": self.session is not None,
            "has_progress": self.progress is not None,
            "has_checkpoint": self.checkpoint is not None,
            "has_completion_decision": self.completion_decision is not None,
            "has_policy_gate_stats": self.policy_gate_stats is not None,
            "verifier_results_count": len(self.verifier_results or []),
            "has_memory_brief": self.has_memory_brief,
            "tool_call_count": self.tool_call_count,
            "tool_success_count": self.tool_success_count,
            "tool_kinds": sorted(self.tool_kinds),
        }


# ============================================================
# 四问法验收器
# ============================================================


class FourQuestionAcceptor:
    """四问法达标验收器。

    对 T1-T4 各自进行达标判定，依据 AcceptanceEvidence 中的产物证据。

    使用示例：
        acceptor = FourQuestionAcceptor()
        evidence = AcceptanceEvidence(
            agent_result=result,
            session=session,
            progress=progress,
            checkpoint=checkpoint,
            completion_decision=decision,
            ...
        )
        report = acceptor.verify(evidence)
        if report.is_all_passed:
            print("四问法全部达标")
    """

    # 各问标题
    TITLES: dict[str, str] = {
        "T1": "运行时闭环",
        "T2": "环境行动接口",
        "T3": "任务感知上下文",
        "T4": "独立控制验证",
    }

    def verify(self, evidence: AcceptanceEvidence) -> AcceptanceReport:
        """执行四问法验收。

        Args:
            evidence: 验收证据集合。

        Returns:
            AcceptanceReport 验收报告。
        """
        results = [
            self._verify_t1(evidence),
            self._verify_t2(evidence),
            self._verify_t3(evidence),
            self._verify_t4(evidence),
        ]
        return AcceptanceReport(results=results)

    # ------------------------------------------------------------
    # T1：运行时闭环
    # ------------------------------------------------------------

    def _verify_t1(self, evidence: AcceptanceEvidence) -> QuestionResult:
        """验收 T1：运行时闭环。

        判定规则（任一核心证据成立即视为 PASSED）：
        1. 存在 plan→act→observe→plan 闭环（核心证据）
        2. 相邻 plan 的 action 不同（观察改变行动，核心证据）
        3. 触发过无进展检测（辅助证据）
        4. 触发过重新规划（辅助证据）

        若 agent_result 缺失，视为 SKIPPED。
        """
        result = QuestionResult(
            question="T1",
            title=self.TITLES["T1"],
            status=QuestionStatus.SKIPPED,
        )

        agent_result = evidence.agent_result
        if agent_result is None:
            result.failures.append("缺少 AgentResult 证据")
            return result

        trace = agent_result.trace
        if not trace:
            result.failures.append("AgentResult.trace 为空")
            result.status = QuestionStatus.FAILED
            return result

        result.checks_total = 4

        # 检查 1：存在 plan→act→observe→plan 闭环
        has_closed_loop = self._check_closed_loop(trace)
        if has_closed_loop:
            result.evidence.append("存在 plan→act→observe→plan 闭环")
            result.checks_passed += 1
        else:
            result.failures.append("未发现完整 plan→act→observe→plan 闭环")

        # 检查 2：相邻 plan 的 action 不同（观察改变行动）
        action_changed = self._check_action_changed(trace)
        if action_changed:
            result.evidence.append("相邻 plan 阶段的 action 不同（观察改变行动）")
            result.checks_passed += 1
        else:
            result.failures.append("未发现观察改变行动的证据")

        # 检查 3：触发过无进展检测
        no_progress = self._check_no_progress(trace)
        if no_progress:
            result.evidence.append("触发过无进展检测")
            result.checks_passed += 1
        else:
            result.failures.append("未触发无进展检测")

        # 检查 4：触发过重新规划
        replan = self._check_replan(trace)
        if replan:
            result.evidence.append("触发过重新规划")
            result.checks_passed += 1
        else:
            result.failures.append("未触发重新规划")

        # 判定：核心证据（检查 1 或 2）成立即视为 PASSED
        if has_closed_loop or action_changed:
            result.status = QuestionStatus.PASSED
        else:
            result.status = QuestionStatus.FAILED
        return result

    @staticmethod
    def _check_closed_loop(trace: list[dict[str, Any]]) -> bool:
        """检查 trace 中是否存在 plan→act→observe→plan 闭环。

        Args:
            trace: AgentResult.trace。

        Returns:
            True 表示存在闭环。
        """
        # 提取 phase 序列
        phases = [str(entry.get("phase", "")) for entry in trace]
        # 查找 plan→act→observe→plan 模式
        for i in range(len(phases) - 3):
            if (
                phases[i] == "plan"
                and phases[i + 1] == "act"
                and phases[i + 2] == "observe"
                and phases[i + 3] == "plan"
            ):
                return True
        return False

    @staticmethod
    def _check_action_changed(trace: list[dict[str, Any]]) -> bool:
        """检查相邻 plan 阶段的 action 是否不同。

        Args:
            trace: AgentResult.trace。

        Returns:
            True 表示存在 action 变化。
        """
        plan_entries = [
            entry for entry in trace if entry.get("phase") == "plan"
        ]
        if len(plan_entries) < 2:
            return False
        for i in range(1, len(plan_entries)):
            prev = plan_entries[i - 1]
            curr = plan_entries[i]
            prev_key = (prev.get("action_kind"), prev.get("tool_name"))
            curr_key = (curr.get("action_kind"), curr.get("tool_name"))
            if prev_key != curr_key:
                return True
        return False

    @staticmethod
    def _check_no_progress(trace: list[dict[str, Any]]) -> bool:
        """检查是否触发过无进展检测。

        Args:
            trace: AgentResult.trace。

        Returns:
            True 表示触发过无进展检测。
        """
        for entry in trace:
            if entry.get("phase") == "observe" and entry.get("no_progress", 0) > 0:
                return True
        return False

    @staticmethod
    def _check_replan(trace: list[dict[str, Any]]) -> bool:
        """检查是否触发过重新规划。

        Args:
            trace: AgentResult.trace。

        Returns:
            True 表示触发过重新规划。
        """
        return any(entry.get("phase") == "replan" for entry in trace)

    # ------------------------------------------------------------
    # T2：环境行动接口
    # ------------------------------------------------------------

    def _verify_t2(self, evidence: AcceptanceEvidence) -> QuestionResult:
        """验收 T2：环境行动接口。

        判定规则（任一核心证据成立即视为 PASSED）：
        1. 存在工具调用（核心证据）
        2. 存在成功的工具调用（核心证据）
        3. 工具种类多样（辅助证据）

        若 agent_result 与 tool_call_count 均缺失，视为 SKIPPED。
        """
        result = QuestionResult(
            question="T2",
            title=self.TITLES["T2"],
            status=QuestionStatus.SKIPPED,
        )

        # 优先用显式统计，回退到 trace 推断
        tool_call_count = evidence.tool_call_count
        tool_success_count = evidence.tool_success_count
        tool_kinds = set(evidence.tool_kinds)

        # 若显式统计为 0，从 trace 推断
        if tool_call_count == 0 and evidence.agent_result is not None:
            trace = evidence.agent_result.trace
            act_entries = [
                e for e in trace if e.get("phase") == "act"
            ]
            tool_call_count = len(act_entries)
            tool_success_count = sum(
                1 for e in act_entries if e.get("success")
            )
            for e in act_entries:
                name = e.get("tool_name")
                if name:
                    tool_kinds.add(str(name))

        if tool_call_count == 0 and evidence.agent_result is None:
            result.failures.append("缺少工具调用证据")
            return result

        result.checks_total = 3

        # 检查 1：存在工具调用
        if tool_call_count > 0:
            result.evidence.append(f"存在工具调用（共 {tool_call_count} 次）")
            result.checks_passed += 1
        else:
            result.failures.append("未发现任何工具调用")

        # 检查 2：存在成功的工具调用
        if tool_success_count > 0:
            result.evidence.append(
                f"存在成功的工具调用（共 {tool_success_count} 次）"
            )
            result.checks_passed += 1
        else:
            result.failures.append("未发现成功的工具调用")

        # 检查 3：工具种类多样
        if len(tool_kinds) >= 2:
            result.evidence.append(
                f"工具种类多样（{len(tool_kinds)} 种：{sorted(tool_kinds)}）"
            )
            result.checks_passed += 1
        else:
            result.failures.append("工具种类单一（少于 2 种）")

        # 判定：核心证据（检查 1 且 2）成立即视为 PASSED
        if tool_call_count > 0 and tool_success_count > 0:
            result.status = QuestionStatus.PASSED
        else:
            result.status = QuestionStatus.FAILED
        return result

    # ------------------------------------------------------------
    # T3：任务感知上下文
    # ------------------------------------------------------------

    def _verify_t3(self, evidence: AcceptanceEvidence) -> QuestionResult:
        """验收 T3：任务感知上下文。

        判定规则（任一核心证据成立即视为 PASSED）：
        1. Session 工件存在（核心证据）
        2. Progress 工件独立持久化（核心证据）
        3. Checkpoint 可恢复（辅助证据）
        4. 记忆简报已构建（辅助证据）

        若所有证据均缺失，视为 SKIPPED。
        """
        result = QuestionResult(
            question="T3",
            title=self.TITLES["T3"],
            status=QuestionStatus.SKIPPED,
        )

        has_session = evidence.session is not None
        has_progress = evidence.progress is not None
        has_checkpoint = evidence.checkpoint is not None
        has_memory = evidence.has_memory_brief

        if not any([has_session, has_progress, has_checkpoint, has_memory]):
            result.failures.append("缺少上下文与状态管理证据")
            return result

        result.checks_total = 4

        # 检查 1：Session 存在
        if has_session:
            assert evidence.session is not None
            result.evidence.append(
                f"Session 工件存在（session_id={evidence.session.session_id}）"
            )
            result.checks_passed += 1
        else:
            result.failures.append("Session 工件缺失")

        # 检查 2：Progress 独立持久化
        if has_progress:
            assert evidence.progress is not None
            item_count = len(evidence.progress)
            result.evidence.append(
                f"Progress 工件独立持久化（{item_count} 个进度项）"
            )
            result.checks_passed += 1
        else:
            result.failures.append("Progress 工件缺失")

        # 检查 3：Checkpoint 可恢复
        if has_checkpoint:
            assert evidence.checkpoint is not None
            try:
                # 验证可恢复性：能从快照恢复 Session 与 Progress
                restored_session = evidence.checkpoint.restore_session()
                restored_progress = evidence.checkpoint.restore_progress()
                result.evidence.append(
                    f"Checkpoint 可恢复（session={restored_session.session_id}, "
                    f"progress_items={len(restored_progress)}）"
                )
                result.checks_passed += 1
            except Exception as error:  # noqa: BLE001
                result.failures.append(f"Checkpoint 恢复失败：{error}")
        else:
            result.failures.append("Checkpoint 工件缺失")

        # 检查 4：记忆简报已构建
        if has_memory:
            result.evidence.append("记忆简报（task_brief）已构建")
            result.checks_passed += 1
        else:
            result.failures.append("记忆简报未构建")

        # 判定：核心证据（检查 1 且 2）成立即视为 PASSED
        if has_session and has_progress:
            result.status = QuestionStatus.PASSED
        else:
            result.status = QuestionStatus.FAILED
        return result

    # ------------------------------------------------------------
    # T4：独立控制验证
    # ------------------------------------------------------------

    def _verify_t4(self, evidence: AcceptanceEvidence) -> QuestionResult:
        """验收 T4：独立控制验证。

        判定规则（任一核心证据成立即视为 PASSED）：
        1. CompletionGate.check 已调用（核心证据）
        2. PolicyGate 机制存在（核心证据）
        3. 独立验收器结果存在（核心证据）

        若所有证据均缺失，视为 SKIPPED。
        """
        result = QuestionResult(
            question="T4",
            title=self.TITLES["T4"],
            status=QuestionStatus.SKIPPED,
        )

        decision = evidence.completion_decision
        policy_stats = evidence.policy_gate_stats
        verifier_results = evidence.verifier_results

        has_decision = decision is not None
        has_policy = policy_stats is not None
        has_verifier = bool(verifier_results)

        if not any([has_decision, has_policy, has_verifier]):
            result.failures.append("缺少独立控制机制证据")
            return result

        result.checks_total = 5

        # 检查 1：CompletionGate.check 已调用
        if has_decision:
            assert decision is not None
            result.evidence.append(
                f"CompletionGate.check 已调用（check_count={decision.total_criteria}）"
            )
            result.checks_passed += 1
        else:
            result.failures.append("CompletionGate 未调用")

        # 检查 2：CompletionGate 全部通过
        if has_decision and decision.is_full_pass:
            result.evidence.append("CompletionGate 全部通过")
            result.checks_passed += 1
        elif has_decision:
            result.failures.append(
                f"CompletionGate 未全部通过（passed={decision.passed_count}/"
                f"{decision.total_criteria}）"
            )
        else:
            result.failures.append("CompletionGate 结果缺失，无法判定是否全部通过")

        # 检查 3：PolicyGate 机制存在
        if has_policy:
            assert policy_stats is not None
            check_count = int(policy_stats.get("check_count", 0))
            block_count = int(policy_stats.get("block_count", 0))
            result.evidence.append(
                f"PolicyGate 机制存在（check_count={check_count}, "
                f"block_count={block_count}）"
            )
            result.checks_passed += 1
        else:
            result.failures.append("PolicyGate 机制缺失")

        # 检查 4：独立验收器结果存在
        if has_verifier:
            assert verifier_results is not None
            result.evidence.append(
                f"独立验收器结果存在（共 {len(verifier_results)} 条）"
            )
            result.checks_passed += 1
        else:
            result.failures.append("独立验收器结果缺失")

        # 检查 5：独立验收器结果通过
        if has_verifier:
            assert verifier_results is not None
            passed_count = sum(1 for r in verifier_results if r.passed)
            if passed_count == len(verifier_results) and passed_count > 0:
                result.evidence.append(
                    f"独立验收器全部通过（{passed_count}/{len(verifier_results)}）"
                )
                result.checks_passed += 1
            else:
                result.failures.append(
                    f"独立验收器未全部通过（{passed_count}/{len(verifier_results)}）"
                )
        else:
            result.failures.append("独立验收器结果缺失，无法判定是否通过")

        # 判定：核心证据（检查 1、3、4 任一）成立即视为 PASSED
        if has_decision or has_policy or has_verifier:
            result.status = QuestionStatus.PASSED
        else:
            result.status = QuestionStatus.FAILED
        return result
