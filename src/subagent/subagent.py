"""子 Agent 生命周期管理。

对应 spec SubTask 13.1：定义子 Agent 生命周期（创建、执行、回收、资源释放）。

SubAgent 封装一次 AgentLoop 执行的完整生命周期：
- 创建（CREATED）：注入契约、会话、AgentLoop，分配资源
- 执行（RUNNING）：调用 AgentLoop.run，等待结果
- 完成（COMPLETED/FAILED）：根据 AgentResult 判定终态
- 回收（TERMINATED）：被外部终止，记录原因
- 释放（release）：释放消息队列、文件句柄等资源

设计依据：
- T4 独立控制：终态由 AgentResult.is_complete 决定，不由子 Agent 自述
- 错误不抛给上层：AgentLoop 异常转为 FAILED 的 SubAgentResult
- 资源隔离：每个子 Agent 有独立的 session_id 与消息队列
- 状态机严格：非法状态转移抛 ValueError
"""

from __future__ import annotations

import uuid
from typing import Any

from src.agent.loop import AgentLoop
from src.agent.types import AgentResult
from src.contract.types import TaskContract
from src.session.types import Session
from src.subagent.types import (
    SUBAGENT_TRANSITIONS,
    SubAgentResult,
    SubAgentStatus,
)


class SubAgent:
    """子 Agent：封装一次 AgentLoop 执行的生命周期。

    生命周期：
        SubAgent(contract, session, agent_loop, feature_id)
            -> CREATED
        await run()
            -> RUNNING -> COMPLETED | FAILED
        terminate(reason)
            -> TERMINATED（仅 RUNNING 时可调用）
        release()
            -> 释放资源（终态后调用）

    设计原则：
    - 不直接耦合 ModelClient 与具体 Tool，依赖 AgentLoop 抽象
    - 状态转移严格遵守 SUBAGENT_TRANSITIONS 表
    - 异常被捕获转为 FAILED 结果，不向上抛
    """

    def __init__(
        self,
        contract: TaskContract,
        session: Session,
        agent_loop: AgentLoop,
        *,
        feature_id: str = "",
        subagent_id: str | None = None,
    ) -> None:
        """初始化子 Agent。

        Args:
            contract: 子任务契约。
            session: 子 Agent 关联的会话（含 parent_session_id）。
            agent_loop: 已配置的 AgentLoop 实例。
            feature_id: 关联的功能项 ID（来自目标分解）。
            subagent_id: 子 Agent ID。None 时自动生成。
        """
        self._contract = contract
        self._session = session
        self._agent_loop = agent_loop
        self._feature_id = feature_id
        self._subagent_id = subagent_id or f"sub-{uuid.uuid4().hex[:8]}"
        self._status: SubAgentStatus = SubAgentStatus.CREATED
        self._result: SubAgentResult | None = None
        self._released = False
        # 资源占位（消息队列等由 MessageChannel 注入时设置）
        self._resources: dict[str, Any] = {}

    # ------------------------------------------------------------
    # 属性访问
    # ------------------------------------------------------------

    @property
    def subagent_id(self) -> str:
        """返回子 Agent ID。"""
        return self._subagent_id

    @property
    def session_id(self) -> str:
        """返回关联的会话 ID。"""
        return self._session.session_id

    @property
    def contract_id(self) -> str:
        """返回契约 ID。"""
        return self._contract.contract_id

    @property
    def feature_id(self) -> str:
        """返回功能项 ID。"""
        return self._feature_id

    @property
    def status(self) -> SubAgentStatus:
        """返回当前状态。"""
        return self._status

    @property
    def is_terminal(self) -> bool:
        """是否处于终态。"""
        return self._status in (
            SubAgentStatus.COMPLETED,
            SubAgentStatus.FAILED,
            SubAgentStatus.TERMINATED,
        )

    @property
    def result(self) -> SubAgentResult | None:
        """返回执行结果（终态后才有值）。"""
        return self._result

    # ------------------------------------------------------------
    # 资源管理（消息队列等）
    # ------------------------------------------------------------

    def register_resource(self, key: str, resource: Any) -> None:
        """注册需释放的资源。

        Args:
            key: 资源键（如 "message_queue"）。
            resource: 资源对象。
        """
        self._resources[key] = resource

    def get_resource(self, key: str) -> Any | None:
        """获取已注册的资源。

        Args:
            key: 资源键。

        Returns:
            资源对象，不存在时返回 None。
        """
        return self._resources.get(key)

    # ------------------------------------------------------------
    # 状态转移
    # ------------------------------------------------------------

    def _transition(self, target: SubAgentStatus) -> None:
        """状态转移（带合法性校验）。

        Args:
            target: 目标状态。

        Raises:
            ValueError: 非法状态转移。
        """
        if target not in SUBAGENT_TRANSITIONS.get(self._status, frozenset()):
            raise ValueError(
                f"非法子 Agent 状态转移：{self._status.value} -> {target.value}"
            )
        self._status = target

    # ------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------

    async def run(self) -> SubAgentResult:
        """执行子 Agent。

        调用 AgentLoop.run，根据 AgentResult 判定终态：
        - AgentResult.is_complete=True 且 final_state=DONE -> COMPLETED
        - 其他 -> FAILED

        异常被捕获转为 FAILED 结果，不向上抛。

        Returns:
            SubAgentResult，含终态、完成标志、证据、轨迹。

        Raises:
            RuntimeError: 已处于终态时再次调用。
        """
        if self.is_terminal:
            raise RuntimeError(
                f"子 Agent {self._subagent_id} 已处于终态，不能再次执行"
            )

        # CREATED -> RUNNING
        self._transition(SubAgentStatus.RUNNING)
        self._session.record_event(
            "subagent_started",
            f"子 Agent {self._subagent_id} 开始执行契约 {self._contract.contract_id}",
            metadata={"feature_id": self._feature_id},
        )

        try:
            agent_result: AgentResult = await self._agent_loop.run()
        except Exception as error:  # noqa: BLE001
            # 异常转为 FAILED 结果，不向上抛
            self._transition(SubAgentStatus.FAILED)
            self._result = SubAgentResult(
                subagent_id=self._subagent_id,
                session_id=self._session.session_id,
                contract_id=self._contract.contract_id,
                feature_id=self._feature_id,
                status=SubAgentStatus.FAILED,
                is_complete=False,
                failure_reason=f"AgentLoop 抛出异常: {type(error).__name__}: {error}",
                steps_taken=0,
                time_used=0.0,
                trace=[],
            )
            self._session.record_event(
                "subagent_failed",
                f"子 Agent 异常终止: {error}",
                metadata={"failure_reason": self._result.failure_reason},
            )
            return self._result

        # 根据 AgentResult 判定终态
        if agent_result.is_complete and agent_result.final_state.value == "done":
            self._transition(SubAgentStatus.COMPLETED)
            evidence = self._collect_evidence(agent_result)
            self._result = SubAgentResult(
                subagent_id=self._subagent_id,
                session_id=self._session.session_id,
                contract_id=self._contract.contract_id,
                feature_id=self._feature_id,
                status=SubAgentStatus.COMPLETED,
                is_complete=True,
                evidence=evidence,
                steps_taken=agent_result.steps_taken,
                time_used=agent_result.time_used,
                trace=agent_result.trace,
            )
            self._session.record_event(
                "subagent_completed",
                f"子 Agent 完成契约，证据：{evidence}",
                metadata={"steps_taken": agent_result.steps_taken},
            )
        else:
            self._transition(SubAgentStatus.FAILED)
            failure_reason = (
                agent_result.failure_reason
                or f"final_state={agent_result.final_state.value}, is_complete={agent_result.is_complete}"
            )
            self._result = SubAgentResult(
                subagent_id=self._subagent_id,
                session_id=self._session.session_id,
                contract_id=self._contract.contract_id,
                feature_id=self._feature_id,
                status=SubAgentStatus.FAILED,
                is_complete=False,
                failure_reason=failure_reason,
                steps_taken=agent_result.steps_taken,
                time_used=agent_result.time_used,
                trace=agent_result.trace,
            )
            self._session.record_event(
                "subagent_failed",
                f"子 Agent 执行失败：{failure_reason}",
                metadata={"failure_reason": failure_reason},
            )

        return self._result

    # ------------------------------------------------------------
    # 回收（外部终止）
    # ------------------------------------------------------------

    def terminate(self, reason: str = "") -> SubAgentResult:
        """外部终止子 Agent。

        仅在 RUNNING 时可调用，进入 TERMINATED 终态。
        已在终态时返回现有结果。

        Args:
            reason: 终止原因。

        Returns:
            SubAgentResult，状态为 TERMINATED。

        Raises:
            RuntimeError: CREATED 状态不能直接终止（应先 run）。
        """
        if self.is_terminal:
            # 已终态：返回现有结果
            assert self._result is not None
            return self._result

        if self._status is SubAgentStatus.CREATED:
            # CREATED 也可直接 TERMINATED（未启动就取消）
            self._transition(SubAgentStatus.TERMINATED)
        else:
            # RUNNING -> TERMINATED
            self._transition(SubAgentStatus.TERMINATED)

        self._result = SubAgentResult(
            subagent_id=self._subagent_id,
            session_id=self._session.session_id,
            contract_id=self._contract.contract_id,
            feature_id=self._feature_id,
            status=SubAgentStatus.TERMINATED,
            is_complete=False,
            failure_reason=reason or "被外部终止",
            steps_taken=0,
            time_used=0.0,
            trace=[],
        )
        self._session.record_event(
            "subagent_terminated",
            f"子 Agent 被外部终止：{reason}",
            metadata={"reason": reason},
        )
        return self._result

    # ------------------------------------------------------------
    # 资源释放
    # ------------------------------------------------------------

    def release(self) -> None:
        """释放子 Agent 占用的资源。

        终态后调用，清理消息队列、文件句柄等。
        多次调用安全（幂等）。
        """
        if self._released:
            return
        self._released = True
        # 清理已注册资源（调用 close 方法若存在）
        for key, resource in list(self._resources.items()):
            try:
                close_method = getattr(resource, "close", None)
                if callable(close_method):
                    close_method()
            except Exception:  # noqa: BLE001
                # 释放失败不阻塞，仅记录
                pass
            finally:
                self._resources.pop(key, None)

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _collect_evidence(self, agent_result: AgentResult) -> str:
        """从 AgentResult 与契约收集完成证据。

        证据来源：
        - 契约验收标准的 evidence 字段
        - AgentResult.trace 的最后几步摘要

        Args:
            agent_result: AgentLoop 的执行结果。

        Returns:
            证据字符串。
        """
        evidences: list[str] = []
        for criteria in self._contract.acceptance_criteria:
            if criteria.passed and criteria.evidence:
                evidences.append(f"{criteria.description}: {criteria.evidence}")

        if not evidences:
            # 兜底：用 trace 末尾摘要
            if agent_result.trace:
                last_step = agent_result.trace[-1]
                evidences.append(
                    f"最后阶段：{last_step.get('phase', 'unknown')}"
                )

        return "; ".join(evidences) if evidences else "无显式证据"
