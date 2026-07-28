"""子任务分发器：功能 → 子契约 → 子 Agent。

对应 spec SubTask 12.2：实现子任务分发（功能→子任务契约，分配给子 Agent）。

TaskDispatcher 把每个 FeatureItem 转化为可执行的子 Agent：
1. 用 ContractBuilder.build_subtask 生成子任务契约（继承父契约升级策略）
2. 创建子 Session（parent_session_id 指向父会话）
3. 用 AgentLoopFactory 构造子 Agent 的 AgentLoop
4. 包装为 SubAgent（注入契约、会话、AgentLoop）

设计依据：
- 任务从契约开始：每个子 Agent 必须有契约，不裸跑
- 会话身份贯穿：子 Session 含 parent_session_id，便于追溯
- 工厂模式解耦：AgentLoopFactory 抽象 AgentLoop 构造，便于测试 mock
- 错误不抛给上层：分发失败转为失败的 DispatchResult
"""

from __future__ import annotations

import uuid
from typing import Protocol, runtime_checkable

from src.agent.loop import AgentLoop
from src.contract.builder import ContractBuilder
from src.contract.types import AcceptanceCriteria, Budget, TaskContract
from src.orchestrator.types import DispatchResult, FeatureItem
from src.session.types import Session
from src.subagent.subagent import SubAgent


@runtime_checkable
class AgentLoopFactory(Protocol):
    """AgentLoop 工厂接口。

    抽象 AgentLoop 的构造，便于测试时注入 mock。
    实现方根据契约与会话构造已配置的 AgentLoop（含 Decider、ToolExecutor）。
    """

    def create(
        self,
        contract: TaskContract,
        session: Session,
    ) -> AgentLoop:
        """构造 AgentLoop。

        Args:
            contract: 子任务契约。
            session: 子 Agent 会话。

        Returns:
            已配置的 AgentLoop 实例。
        """
        ...


class TaskDispatcher:
    """子任务分发器。

    把功能项转化为可执行的子 Agent。

    使用示例：
        dispatcher = TaskDispatcher(
            contract_builder=ContractBuilder(),
            agent_loop_factory=MyAgentLoopFactory(),
        )
        result = dispatcher.dispatch(
            feature=feature_item,
            parent_contract=parent_contract,
            parent_session=parent_session,
        )
        subagent = result.subagent
    """

    def __init__(
        self,
        contract_builder: ContractBuilder,
        agent_loop_factory: AgentLoopFactory,
    ) -> None:
        """初始化子任务分发器。

        Args:
            contract_builder: 契约生成器，用于生成子任务契约。
            agent_loop_factory: AgentLoop 工厂，用于构造子 Agent 的 Loop。
        """
        self._contract_builder = contract_builder
        self._agent_loop_factory = agent_loop_factory

    def dispatch(
        self,
        feature: FeatureItem,
        parent_contract: TaskContract,
        parent_session: Session,
    ) -> DispatchResult:
        """分发单个功能项：生成子契约、创建子会话、构造子 Agent。

        Args:
            feature: 功能项。
            parent_contract: 父契约（用于派生子契约）。
            parent_session: 父会话（用于派生子会话）。

        Returns:
            DispatchResult，含子契约、子会话、子 Agent。
        """
        # 1. 生成子任务契约
        try:
            sub_contract = self._build_sub_contract(feature, parent_contract)
        except Exception as error:  # noqa: BLE001
            return DispatchResult(
                feature_id=feature.feature_id,
                reason=f"子契约生成失败: {type(error).__name__}: {error}",
            )

        # 2. 创建子会话
        sub_session = self._create_sub_session(feature, parent_session, sub_contract)

        # 3. 构造 AgentLoop
        try:
            agent_loop = self._agent_loop_factory.create(sub_contract, sub_session)
        except Exception as error:  # noqa: BLE001
            return DispatchResult(
                feature_id=feature.feature_id,
                contract=sub_contract,
                session=sub_session,
                reason=f"AgentLoop 构造失败: {type(error).__name__}: {error}",
            )

        # 4. 包装为 SubAgent
        subagent = SubAgent(
            contract=sub_contract,
            session=sub_session,
            agent_loop=agent_loop,
            feature_id=feature.feature_id,
            subagent_id=self._generate_subagent_id(),
        )

        return DispatchResult(
            feature_id=feature.feature_id,
            contract=sub_contract,
            session=sub_session,
            subagent=subagent,
        )

    def dispatch_all(
        self,
        features: list[FeatureItem],
        parent_contract: TaskContract,
        parent_session: Session,
    ) -> list[DispatchResult]:
        """批量分发功能项。

        Args:
            features: 功能项列表。
            parent_contract: 父契约。
            parent_session: 父会话。

        Returns:
            DispatchResult 列表，顺序与 features 一致。
        """
        return [
            self.dispatch(feature, parent_contract, parent_session)
            for feature in features
        ]

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _build_sub_contract(
        self,
        feature: FeatureItem,
        parent_contract: TaskContract,
    ) -> TaskContract:
        """生成子任务契约。

        子契约继承父契约的升级策略，预算单独设置（更小）。
        验收标准来自 feature.acceptance。

        Args:
            feature: 功能项。
            parent_contract: 父契约。

        Returns:
            子任务 TaskContract。
        """
        # 用 feature.acceptance 构造验收标准
        criteria = AcceptanceCriteria(
            description=feature.acceptance or feature.description,
            verifier="assertion",
        )
        # 子任务预算更小（父任务的一半）
        parent_budget = parent_contract.budget
        sub_budget = Budget(
            max_steps=max(5, parent_budget.max_steps // 2),
            max_time_seconds=max(60.0, parent_budget.max_time_seconds / 2),
            max_cost_tokens=max(10_000, parent_budget.max_cost_tokens // 2),
            max_no_progress_steps=max(2, parent_budget.max_no_progress_steps),
        )

        return self._contract_builder.build_subtask(
            parent=parent_contract,
            sub_intent=feature.description,
            scope=feature.scope or None,
            acceptance_criteria=[criteria],
            budget=sub_budget,
        )

    def _create_sub_session(
        self,
        feature: FeatureItem,
        parent_session: Session,
        sub_contract: TaskContract,
    ) -> Session:
        """创建子会话。

        子会话继承父会话的项目与工作空间，parent_session_id 指向父会话。

        Args:
            feature: 功能项。
            parent_session: 父会话。
            sub_contract: 子契约。

        Returns:
            子 Session 实例。
        """
        sub_session = Session.create(
            session_id=self._generate_session_id(),
            project_id=parent_session.project_id,
            task_intent=feature.description,
            workspace_path=parent_session.workspace_path,
            contract_id=sub_contract.contract_id,
            parent_session_id=parent_session.session_id,
        )
        sub_session.record_event(
            "subsession_created",
            f"子会话创建，关联功能项 {feature.feature_id}",
            metadata={
                "feature_id": feature.feature_id,
                "parent_session_id": parent_session.session_id,
                "contract_id": sub_contract.contract_id,
            },
        )
        return sub_session

    @staticmethod
    def _generate_subagent_id() -> str:
        """生成子 Agent ID。"""
        return f"sub-{uuid.uuid4().hex[:8]}"

    @staticmethod
    def _generate_session_id() -> str:
        """生成会话 ID。"""
        return f"sess-{uuid.uuid4().hex[:8]}"
