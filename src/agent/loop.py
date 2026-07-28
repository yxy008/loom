"""主 Agent Loop：状态机驱动的"推理-决策-行动-观察"闭环。

对应 spec 的"主 Agent Loop 闭环" Requirement 与概念导论 T1（运行时闭环）：
- 实现 PLAN-ACT-OBSERVE-REFLECT 闭环
- 上一步观察通过 observations 列表传给下一步 PLAN，改变下一步行动
- 预算控制与无进展检测由代码强制执行（T4 独立控制）
- 完成由契约验收决定，不由模型自述

设计依据：
- 抽取靠模型，治理靠代码：行动决策由 Decider 产出，
  预算检查、无进展检测、完成判定、重试上限由代码执行
- 能用确定性机制表达的约束不写成自然语言：状态转移、
  重试次数、升级策略均为代码约束
- 上下文窗口不等于任务状态：观察历史独立于模型窗口维护，
  trace 记录完整执行过程
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

from src.agent.plan_mode import PlanManager, PlanStatus
from src.agent.state import (
    AgentState,
    TERMINAL_STATES,
)
from src.agent.types import (
    Action,
    AgentResult,
    Decider,
    Observation,
    ToolExecutor,
)
from src.context.compactor import ContextCompactor
from src.contract.types import TaskContract
from src.hooks.manager import HookManager
from src.hooks.types import HookEvent

# 模型过早声明完成（stop）但验收未通过时，允许反馈并回到 PLAN 继续执行的最大次数。
# 超过此值才真正 FAILED，避免模型偶发过早 stop 直接导致任务失败。
# 默认值从 contract.budget.max_premature_stops 读取，此处仅作为向后兼容的兜底默认。
_MAX_PREMATURE_STOPS = 10


class AgentLoop:
    """主 Agent Loop。

    通过状态机驱动 PLAN-ACT-OBSERVE-REFLECT 闭环，
    在每步开始与 REFLECT 阶段检查预算，工具失败按升级策略重试，
    完成判定由契约验收结果决定（不由模型自述）。

    依赖注入：
    - decider: 决策器，产出 Action（PLAN 阶段调用）
    - tool_executor: 工具执行器，产出 Observation（ACT 阶段调用）
    - contract: 任务契约，提供预算、升级策略、验收标准
    - verifier: 可选的独立验收器，用于在模型声明完成时核对契约

    设计原则：
    - 不直接耦合 ModelClient 与具体 Tool，便于测试 mock
    - 状态转移严格遵守 TRANSITIONS 表，非法转移抛 ValueError（T4）
    - trace 记录每步状态、行动、观察，便于回放与归因
    """

    def __init__(
        self,
        contract: TaskContract,
        decider: Decider,
        tool_executor: ToolExecutor,
        *,
        verifier: "AcceptanceVerifier | None" = None,
        event_callback: Callable[[str, dict[str, Any]], None] | None = None,
        compactor: ContextCompactor | None = None,
        hook_manager: HookManager | None = None,
        plan_manager: PlanManager | None = None,
    ) -> None:
        """初始化 Agent Loop。

        Args:
            contract: 任务契约。
            decider: 决策器。
            tool_executor: 工具执行器。
            verifier: 可选的独立验收器。提供时，模型声明 stop 后由验收器
                核对契约验收标准；未提供时，依赖外部已更新的验收状态。
            event_callback: 可选的事件回调。每步 PLAN/ACT/OBSERVE 阶段
                会调用此回调，传入事件类型与 payload，用于流式输出。
            compactor: 可选的上下文压缩器。提供时，每步开始前自动调用
                微压缩清除旧工具结果；观察数量超过阈值时触发全压缩。
                未提供时不进行压缩。
            hook_manager: 可选的 Hook 管理器。提供时，在工具执行前后触发
                匹配的 hooks；pre_tool_use hook 可拦截工具调用。
                未提供时不触发任何 hook。
            plan_manager: 可选的 Plan 模式管理器。提供时，在 PLAN 阶段
                检查是否需要先制定计划；计划 PROPOSED 时暂停等待用户确认；
                计划 APPROVED 后正常执行。未提供时不启用 Plan 模式。
        """
        self.contract = contract
        self.decider = decider
        self.tool_executor = tool_executor
        self.verifier = verifier
        self._event_callback = event_callback
        self._compactor = compactor
        self._hook_manager = hook_manager
        self._plan_manager = plan_manager

        # 若 decider 支持 set_token_callback 且有 event_callback，注入 token 回调：
        # 把模型 reasoning/explanation 文本 chunk 通过 "token" 事件发给上层
        # （TaskRunner 的 _make_event_callback 把 "token" 映射到 TOKEN_STREAMED）
        if self._event_callback is not None and hasattr(
            self.decider, "set_token_callback"
        ):
            def _token_cb(chunk: str) -> None:
                self._emit("token", {"text": chunk})
            self.decider.set_token_callback(_token_cb)  # type: ignore[attr-defined]

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        """发布事件到回调（如果已注入）。

        Args:
            event_type: 事件类型（如 plan/act/observe）。
            payload: 事件负载。
        """
        if self._event_callback is not None:
            try:
                self._event_callback(event_type, payload)
            except Exception:  # noqa: BLE001
                # 事件回调失败不影响主流程
                pass

    async def run(self) -> AgentResult:
        """运行 Agent Loop 直到进入终态。

        Returns:
            AgentResult，含终态、完成标志、步数、时间、trace。
        """
        state = AgentState.PLAN
        observations: list[Observation] = []
        trace: list[dict[str, Any]] = []
        steps = 0
        no_progress = 0
        premature_stop_count = 0  # 过早 stop（验收未通过）计数，超限才 FAILED
        replan_count = 0
        tokens_used = 0
        failure_reason: str | None = None
        # 当前步的 Action 与 Observation（在状态间传递）
        current_action: Action | None = None
        current_observation: Observation | None = None

        start_time = time.monotonic()
        max_replans = self.contract.budget.max_no_progress_steps
        # 从预算读取过早stop上限，未配置时回退到模块默认常量
        max_premature_stops = getattr(
            self.contract.budget, "max_premature_stops", _MAX_PREMATURE_STOPS
        )

        while state not in TERMINAL_STATES:
            # 上下文压缩（在 PLAN 阶段之前）：每步开始前清除旧工具结果
            if self._compactor is not None:
                before_count = len(observations)
                self._compactor.micro_compact(observations)
                compacted_full = False
                if self._compactor.should_full_compact(observations):
                    await self._compactor.full_compact(
                        observations, self.contract.intent
                    )
                    compacted_full = True
                after_count = len(observations)
                # 观察数量变化或发生全压缩时发布 compact 事件
                if before_count != after_count or compacted_full:
                    self._emit(
                        "compact",
                        {
                            "before": before_count,
                            "after": after_count,
                            "full": compacted_full,
                        },
                    )

            # 每步开始检查预算（步数/时间/token/no-progress）
            time_used = time.monotonic() - start_time
            exhausted, reason = self.contract.budget.check_exhausted(
                steps_used=steps,
                time_used=time_used,
                tokens_used=tokens_used,
                no_progress_steps=no_progress,
            )
            if exhausted:
                # 区分 no-progress 超限与其他预算耗尽
                if (
                    "无进展" in reason
                    and self.contract.escalation.on_no_progress == "replan"
                    and replan_count < max_replans
                ):
                    # replan：重置 no_progress，增加 replan_count，继续 PLAN
                    replan_count += 1
                    no_progress = 0
                    trace.append(
                        {
                            "phase": "replan",
                            "step": steps,
                            "reason": reason,
                            "replan_count": replan_count,
                        }
                    )
                    # state 保持为 PLAN，继续循环
                    continue
                # 非 replan 或 replan 次数耗尽，进入 FAILED
                state = AgentState.FAILED
                failure_reason = reason
                break

            # 状态机分发
            if state == AgentState.PLAN:
                # Plan 模式处理：在调用 decider 前检查计划状态
                if self._plan_manager is not None:
                    plan = self._plan_manager.get_plan()
                    # 计划被拒绝：清除并重新制定
                    if plan is not None and plan.status is PlanStatus.REJECTED:
                        self._emit(
                            "plan_rejected",
                            {"reason": plan.rejection_reason or ""},
                        )
                        trace.append(
                            {
                                "phase": "plan_rejected",
                                "step": steps,
                                "reason": plan.rejection_reason or "",
                            }
                        )
                        self._plan_manager.clear()
                        plan = None

                    # 需要制定计划：暂停执行，等待外部设置计划
                    if self._plan_manager.needs_plan():
                        self._emit(
                            "plan_required",
                            {"task": self.contract.intent},
                        )
                        trace.append(
                            {
                                "phase": "plan_required",
                                "step": steps,
                                "task": self.contract.intent,
                            }
                        )
                        failure_reason = "Plan 模式：需要先制定计划并等待用户确认"
                        break

                    # 计划已提出：暂停等待用户确认
                    if plan is not None and plan.status is PlanStatus.PROPOSED:
                        self._emit(
                            "plan_pending_approval",
                            {"plan": plan.to_prompt()},
                        )
                        trace.append(
                            {
                                "phase": "plan_pending_approval",
                                "step": steps,
                            }
                        )
                        failure_reason = "Plan 模式：计划等待用户确认"
                        break

                    # 计划已批准：标记执行中，继续正常流程
                    if plan is not None and plan.status is PlanStatus.APPROVED:
                        self._plan_manager.mark_executing()
                        self._emit(
                            "plan_executing",
                            {"plan": plan.to_prompt()},
                        )
                        trace.append(
                            {
                                "phase": "plan_executing",
                                "step": steps,
                            }
                        )

                action = await self.decider.decide(self.contract, observations)
                # 累加本次模型调用消耗的 token（若有），使 Budget.max_cost_tokens 检查生效
                # 用 getattr 兜底：未实现 last_usage 的自定义 Decider 视为 0
                tokens_used += getattr(self.decider, "last_usage", 0)
                trace.append(
                    {
                        "phase": "plan",
                        "step": steps,
                        "action_kind": action.kind,
                        "tool_name": action.tool_name,
                        "reason": action.reason,
                    }
                )
                # 流式输出：决策事件
                self._emit(
                    "decision",
                    {
                        "step": steps,
                        "action_kind": action.kind,
                        "tool_name": action.tool_name or "",
                        "reason": action.reason or "",
                    },
                )
                current_action = action
                if action.kind == "tool_call":
                    state = AgentState.ACT
                elif action.kind == "stop":
                    # 模型声明完成，由代码核对契约验收（T4）
                    state, reason_or_none = self._verify_completion()
                    if state == AgentState.FAILED:
                        # 验收未通过：不直接 FAILED，
                        # 把未通过标准反馈给 decider，回到 PLAN 继续执行。
                        # 避免模型偶发过早 stop 直接导致任务失败；
                        # 超过 _MAX_PREMATURE_STOPS 次才真正 FAILED。
                        premature_stop_count += 1
                        if premature_stop_count > max_premature_stops:
                            failure_reason = reason_or_none
                        else:
                            # 构造反馈 observation，让 decider 知道哪些验收标准未通过
                            total_count = len(self.contract.acceptance_criteria)
                            passed_count = sum(
                                1 for c in self.contract.acceptance_criteria if c.passed
                            )
                            unpassed_descs = [
                                c.description
                                for c in self.contract.acceptance_criteria
                                if not c.passed
                            ]
                            # 具体化反馈：列出已通过/未通过的数量和具体未通过项，
                            # 让模型清楚当前进度和需要补齐的内容，
                            # 并给出具体的修复策略引导
                            error = (
                                f"声明完成被驳回。当前验收状态：已通过 "
                                f"{passed_count}/{total_count}。\n"
                                f"未通过的标准：\n"
                                + "\n".join(f"  - {desc}" for desc in unpassed_descs)
                                + "\n请针对以上未通过的标准继续执行："
                                "\n1. 用 file_read 读取已生成的文件，检查内容是否完整；"
                                "\n2. 如发现桩代码或空函数，用 file_edit 补充完整实现；"
                                "\n3. 如发现文件缺失，用 file_write 创建；"
                                "\n4. 如发现 HTML 未引用 JS，在 HTML 中添加 <script src=> 标签；"
                                "\n5. 完善后再次调用 finish_task 声明完成。"
                            )
                            feedback = Observation(
                                tool_name="__verification__",
                                success=False,
                                output="",
                                error=error,
                                metadata={"retry_kind": "deterministic"},
                            )
                            observations.append(feedback)
                            # 发送反馈事件，便于 UI 渲染
                            self._emit(
                                "observation",
                                {
                                    "step": steps,
                                    "tool_name": "__verification__",
                                    "success": False,
                                    "error": feedback.error,
                                },
                            )
                            state = AgentState.PLAN
                elif action.kind == "fail":
                    # 模型声明失败。如果模型在示警后仍输出 fail，检查是否过早放弃：
                    # 若模型尚未尝试执行任何工具就 fail，说明是过早放弃，回 PLAN 重试
                    # 已尝试执行过工具（无论成功失败）后的 fail 才视为真正失败
                    # 但如果是在 premature_stop 反馈之后才 fail 的，仍视为过早放弃
                    if premature_stop_count > 0:
                        # 在 stop 被驳回后 fail → 仍是过早放弃，给 retry 机会
                        premature_stop_count += 1
                        if premature_stop_count > max_premature_stops:
                            state = AgentState.FAILED
                            failure_reason = action.reason or "模型声明无法完成"
                        else:
                            feedback = Observation(
                                tool_name="__verification__",
                                success=False,
                                output="",
                                error=(
                                    "检测到过早放弃。请继续推进任务，"
                                    "使用可用的工具完成验收标准。"
                                ),
                                metadata={"retry_kind": "deterministic"},
                            )
                            observations.append(feedback)
                            self._emit(
                                "observation",
                                {
                                    "step": steps,
                                    "tool_name": "__verification__",
                                    "success": False,
                                    "error": feedback.error,
                                },
                            )
                            state = AgentState.PLAN
                    else:
                        has_tried_tool = any(
                            o.tool_name not in ("__verification__", "")
                            for o in observations
                        )
                        if has_tried_tool:
                            state = AgentState.FAILED
                            failure_reason = action.reason or "模型声明无法完成"
                        else:
                            premature_stop_count += 1
                            if premature_stop_count > max_premature_stops:
                                state = AgentState.FAILED
                                failure_reason = action.reason or "模型声明无法完成"
                            else:
                                feedback = Observation(
                                    tool_name="__verification__",
                                    success=False,
                                    output="",
                                    error=(
                                        "检测到过早放弃。请继续推进任务，"
                                        "使用可用的工具完成验收标准。"
                                    ),
                                    metadata={"retry_kind": "deterministic"},
                                )
                                observations.append(feedback)
                                self._emit(
                                    "observation",
                                    {
                                        "step": steps,
                                        "tool_name": "__verification__",
                                        "success": False,
                                        "error": feedback.error,
                                    },
                                )
                                state = AgentState.PLAN

            elif state == AgentState.ACT:
                # current_action 在 PLAN 阶段已设置
                if current_action is None:
                    # 不应发生：状态机保证 ACT 前必有 PLAN
                    state = AgentState.FAILED
                    failure_reason = "内部错误：ACT 阶段缺少 current_action"
                    break

                # 并行工具调用路径：action.tool_calls 存在时并行执行多个工具
                if current_action.tool_calls:
                    sub_actions = [
                        Action(kind="tool_call", tool_name=name, args=args)
                        for name, args in current_action.tool_calls
                    ]
                    # 为每个工具调用独立发出 tool_call 事件
                    for sub in sub_actions:
                        self._emit(
                            "tool_call",
                            {
                                "step": steps,
                                "tool_name": sub.tool_name or "",
                                "args": sub.args,
                            },
                        )
                    # 并行执行：每个工具只执行一次，不重试
                    # 重试语义在并行场景下会让 gather 等待且打乱顺序，
                    # 失败统一交回 PLAN 阶段由 Decider 决策
                    parallel_results = await asyncio.gather(
                        *[self.tool_executor.execute(sa) for sa in sub_actions]
                    )
                    parallel_observations: list[Observation] = list(
                        parallel_results
                    )
                    # 为每个结果独立发出 tool_result 事件 + trace
                    for sub, obs in zip(sub_actions, parallel_observations):
                        self._emit(
                            "tool_result",
                            {
                                "step": steps,
                                "tool_name": sub.tool_name or "",
                                "success": obs.success,
                                "output": (obs.output or "")[:500],
                                "error": obs.error or "",
                            },
                        )
                        trace.append(
                            {
                                "phase": "act",
                                "step": steps,
                                "tool_name": sub.tool_name,
                                "retries": 0,
                                "success": obs.success,
                                "parallel": True,
                            }
                        )
                        # post_tool_use hook：工具执行后触发，不拦截
                        if self._hook_manager is not None and sub.tool_name:
                            post_context: dict[str, Any] = {
                                "tool_name": sub.tool_name,
                                "args": sub.args,
                                "result": {
                                    "success": obs.success,
                                    "output": obs.output,
                                    "error": obs.error,
                                },
                                "contract_id": self.contract.contract_id,
                                "step": steps,
                            }
                            await self._hook_manager.run_hooks(
                                HookEvent.POST_TOOL_USE, post_context
                            )

                    # fail 策略：并行调用中任一失败立即进入 FAILED
                    any_failed = any(
                        not o.success for o in parallel_observations
                    )
                    if any_failed and (
                        self.contract.escalation.on_tool_failure == "fail"
                    ):
                        state = AgentState.FAILED
                        failed_obs = next(
                            o for o in parallel_observations if not o.success
                        )
                        error_msg = failed_obs.error or failed_obs.output
                        failure_reason = (
                            f"工具失败（fail 策略，并行）："
                            f"{failed_obs.tool_name} - {error_msg}"
                        )
                        break

                    # 所有 Observation 追加到观察历史
                    for obs in parallel_observations:
                        observations.append(obs)
                    # 无进展检测：任一成功视为进展
                    any_progress = any(
                        o.success for o in parallel_observations
                    )
                    if any_progress:
                        no_progress = 0
                    else:
                        no_progress += 1
                    trace.append(
                        {
                            "phase": "observe",
                            "step": steps,
                            "no_progress": no_progress,
                            "parallel": True,
                        }
                    )
                    state = AgentState.REFLECT
                    continue

                # 单调用路径（向后兼容）
                # 流式输出：工具调用开始
                self._emit(
                    "tool_call",
                    {
                        "step": steps,
                        "tool_name": current_action.tool_name or "",
                        "args": current_action.args,
                    },
                )

                # pre_tool_use hook：可拦截工具调用
                hook_intercepted = False
                if self._hook_manager is not None and current_action.tool_name:
                    pre_context: dict[str, Any] = {
                        "tool_name": current_action.tool_name,
                        "args": current_action.args,
                        "contract_id": self.contract.contract_id,
                        "step": steps,
                    }
                    intercept = await self._hook_manager.run_hooks(
                        HookEvent.PRE_TOOL_USE, pre_context
                    )
                    if intercept is not None:
                        # 被 hook 拦截：构造被拦截的 Observation，跳过工具执行
                        reason = str(intercept.get("reason", "hook 拦截"))
                        observation = Observation(
                            tool_name=current_action.tool_name,
                            success=False,
                            output="",
                            error=f"被 pre_tool_use hook 拦截：{reason}",
                            metadata={
                                "hook_intercepted": True,
                                "hook_command": intercept.get("command", ""),
                                "hook_exit_code": intercept.get("exit_code", 0),
                            },
                        )
                        hook_intercepted = True
                        trace.append(
                            {
                                "phase": "act",
                                "step": steps,
                                "tool_name": current_action.tool_name,
                                "retries": 0,
                                "success": False,
                                "hook_intercepted": True,
                                "hook_reason": reason,
                            }
                        )
                        # 流式输出：工具调用结果（被拦截）
                        self._emit(
                            "tool_result",
                            {
                                "step": steps,
                                "tool_name": current_action.tool_name or "",
                                "success": False,
                                "output": "",
                                "error": observation.error or "",
                            },
                        )

                if not hook_intercepted:
                    observation, retries = await self._execute_with_retry(
                        current_action
                    )
                    trace.append(
                        {
                            "phase": "act",
                            "step": steps,
                            "tool_name": current_action.tool_name,
                            "retries": retries,
                            "success": observation.success,
                        }
                    )
                    # 流式输出：工具调用结果
                    self._emit(
                        "tool_result",
                        {
                            "step": steps,
                            "tool_name": current_action.tool_name or "",
                            "success": observation.success,
                            "output": (observation.output or "")[:500],
                            "error": observation.error or "",
                        },
                    )

                    # post_tool_use hook：工具执行后触发，不拦截
                    if self._hook_manager is not None and current_action.tool_name:
                        post_context: dict[str, Any] = {
                            "tool_name": current_action.tool_name,
                            "args": current_action.args,
                            "result": {
                                "success": observation.success,
                                "output": observation.output,
                                "error": observation.error,
                            },
                            "contract_id": self.contract.contract_id,
                            "step": steps,
                        }
                        await self._hook_manager.run_hooks(
                            HookEvent.POST_TOOL_USE, post_context
                        )

                current_observation = observation
                if observation.success:
                    state = AgentState.OBSERVE
                else:
                    # fail 策略：工具失败立即 FAILED（保留原语义）
                    if self.contract.escalation.on_tool_failure == "fail":
                        state = AgentState.FAILED
                        error_msg = observation.error or observation.output
                        failure_reason = (
                            f"工具失败（fail 策略）："
                            f"{observation.tool_name} - {error_msg}"
                        )
                    else:
                        # retry 策略：失败回 OBSERVE，让 Decider 基于失败信息重新决策
                        # 失败 Observation 会经过无进展检测，避免无限循环
                        state = AgentState.OBSERVE

            elif state == AgentState.OBSERVE:
                if current_observation is None:
                    state = AgentState.FAILED
                    failure_reason = "内部错误：OBSERVE 阶段缺少 current_observation"
                    break
                observations.append(current_observation)
                # 无进展检测：成功且输出非重复视为进展
                if self._is_progress(current_observation, observations):
                    no_progress = 0
                else:
                    no_progress += 1
                trace.append(
                    {
                        "phase": "observe",
                        "step": steps,
                        "no_progress": no_progress,
                        "output_preview": current_observation.output[:200],
                    }
                )
                state = AgentState.REFLECT

            elif state == AgentState.REFLECT:
                steps += 1
                # 反思阶段检查预算（REFLECT 后回到 PLAN，由循环顶部再次检查）
                state = AgentState.PLAN

        time_used = time.monotonic() - start_time
        is_complete = state == AgentState.DONE and self.contract.is_complete

        return AgentResult(
            contract_id=self.contract.contract_id,
            final_state=state,
            is_complete=is_complete,
            steps_taken=steps,
            time_used=time_used,
            tokens_used=tokens_used,
            failure_reason=failure_reason,
            trace=trace,
        )

    # ------------------------------------------------------------
    # 完成验收
    # ------------------------------------------------------------

    def _verify_completion(self) -> tuple[AgentState, str | None]:
        """模型声明完成时，由代码核对契约验收（T4 独立控制）。

        若提供了 verifier，先调用 verifier 更新验收状态；
        然后检查契约是否全部通过。

        Returns:
            (状态, 失败原因) 元组。DONE 时原因为 None。
        """
        if self.verifier is not None:
            self.verifier.verify(self.contract)

        if self.contract.is_complete:
            return AgentState.DONE, None
        # 模型说完成但验收未通过，标记失败
        unpassed = [
            criteria.description
            for criteria in self.contract.acceptance_criteria
            if not criteria.passed
        ]
        reason = "模型声明完成，但验收标准未全部通过：" + "; ".join(unpassed)
        return AgentState.FAILED, reason

    # ------------------------------------------------------------
    # 工具执行与重试
    # ------------------------------------------------------------

    async def _execute_with_retry(
        self, action: Action
    ) -> tuple[Observation, int]:
        """执行工具调用，按升级策略处理失败重试。

        对应 spec "重试与升级策略"：
        - on_tool_failure="retry": 瞬时性失败重试，最多 max_tool_retries 次；
          确定性失败立即返回，由调用方回规划
        - on_tool_failure="escalate"/"fail": 失败立即返回

        工具可通过 Observation.metadata["retry_kind"] 标注失败类别：
        - "deterministic": 确定性失败，同 action 重跑必然失败，不重试
        - "transient" 或未标注: 瞬时性失败，按 max_tool_retries 重试

        Args:
            action: 工具调用 Action。

        Returns:
            (最终 Observation, 重试次数) 元组。
        """
        policy = self.contract.escalation
        # fail / escalate 策略：不重试，由调用方决定是否直接 FAILED
        if policy.on_tool_failure != "retry":
            observation = await self.tool_executor.execute(action)
            return observation, 0

        max_retries = policy.max_tool_retries
        retries = 0
        last_observation: Observation | None = None
        while retries <= max_retries:
            observation = await self.tool_executor.execute(action)
            last_observation = observation
            if observation.success:
                return observation, retries

            # 读取失败类别信号：确定性失败不重试，立即返回由调用方回规划
            retry_kind = observation.metadata.get("retry_kind", "transient")
            if retry_kind == "deterministic":
                return observation, retries

            # 瞬时性失败：继续重试
            retries += 1

        assert last_observation is not None
        return last_observation, retries - 1

    # ------------------------------------------------------------
    # 无进展检测
    # ------------------------------------------------------------

    @staticmethod
    def _is_progress(
        observation: Observation,
        observations: list[Observation],
    ) -> bool:
        """判断当前观察是否构成进展。

        判定规则（由代码执行，不依赖模型自觉）：
        - 失败的观察不构成进展
        - 输出与前一次完全相同视为重复，不构成进展
        - 连续3步都是只读操作（file_read/glob/grep/list_dir）视为无进展
        - 其余情况视为进展

        Args:
            observation: 当前观察。
            observations: 含当前观察的完整历史。

        Returns:
            True 表示构成进展。
        """
        if not observation.success:
            return False
        # 至少 2 条历史时才比较重复
        if len(observations) >= 2:
            previous = observations[-2]
            if (
                previous.tool_name == observation.tool_name
                and previous.output == observation.output
            ):
                return False
        # 增强：连续3步都是只读操作（无写入/编辑），视为无进展
        # 避免模型反复读取但不执行写入的情况
        if len(observations) >= 3:
            read_only_tools = {"file_read", "glob_find", "grep_search", "list_dir"}
            recent_tools = [o.tool_name for o in observations[-3:]]
            if all(t in read_only_tools for t in recent_tools):
                return False
        return True


# ------------------------------------------------------------
# 独立验收器接口
# ------------------------------------------------------------


class AcceptanceVerifier:
    """独立验收器接口（T4 独立控制）。

    模型声明 stop 后，由验收器核对契约验收标准，
    而不是只看模型输出。具体实现由 Task 17 提供（运行测试、状态断言等）。
    AgentLoop 仅依赖此接口，不耦合具体验收实现。
    """

    def verify(self, contract: TaskContract) -> None:
        """核对契约验收标准，更新各 AcceptanceCriteria 的 passed 字段。

        Args:
            contract: 待验收的任务契约。
        """
        raise NotImplementedError("子类必须实现 verify 方法")
