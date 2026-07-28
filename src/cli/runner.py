"""默认任务运行器：把 ContractBuilder + AgentLoop 串成 TaskRunner。

对应 spec SubTask 14.1：实现交互式命令行界面（输入任务、展示过程）。
对应 spec SubTask 14.2：实现任务运行与事件流输出。

DefaultTaskRunner 实现 TaskRunner Protocol，把用户输入转为任务契约，
驱动 Agent Loop 执行，并发布事件流供 CLI 流式渲染。

设计依据：
- CLI 不直接耦合 AgentLoop/Orchestrator：通过 TaskRunner Protocol 注入，
  DefaultTaskRunner 是默认实现，测试时可替换为 MockTaskRunner
- 任务从契约开始：每次 run 都用 ContractBuilder 构造 TaskContract
- 完成由证据决定：AgentLoop 返回的 is_complete 由契约验收结果决定
- 取消协作式：在 AgentLoop 每步开始前检查 cancel.is_cancelled
- 事件流贯穿：RUN_STARTED → (步内事件) → RUN_COMPLETED/FAILED/CANCELLED

执行流程：
1. 生成 session_id 与 Session
2. ContractBuilder 构造 TaskContract
3. 发布 RUN_STARTED 事件
4. 创建 AgentLoop（decider + tool_executor + contract）
5. 在后台执行 loop.run()，主线程周期性检查取消信号
6. loop 结束后发布 RUN_COMPLETED / RUN_FAILED / RUN_CANCELLED
7. 返回 RunResult
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from src.agent.decider import ModelDecider
from src.agent.loop import AgentLoop, AcceptanceVerifier
from src.cli.app import RunResult, TaskRunner, finish_run, start_run
from src.cli.cancel import CancelController, CancelRequested
from src.context.compactor import ContextCompactor
from src.context.project_context import ProjectContext
from src.contract.builder import ContractBuilder
from src.contract.types import TaskContract
from src.events.bus import EventBus
from src.events.types import EventType, RunContext
from src.observability.verifier import (
    AcceptanceVerifierImpl,
    AssertionChecker,
    LintRunner,
    ManualVerifier,
    TestRunner,
    VerifierRegistry,
)
from src.session.types import Session
from src.tools.registry import ToolRegistry


class DefaultTaskRunner(TaskRunner):
    """默认任务运行器。

    实现 TaskRunner Protocol，把"用户输入 → 任务契约 → Agent Loop → 结果"串起来。

    依赖注入：
    - decider: 决策器（通常是 ModelDecider）
    - tool_registry: 工具注册表（实现 ToolExecutor 接口）
    - contract_builder: 契约生成器（通常是 ContractBuilder）
    - project_id: 项目标识，用于生成 session_id

    设计原则：
    - 不直接耦合 ModelClient：只接收已构造好的 Decider
    - 取消信号协作式：在 loop.run() 外层包装，每步检查取消
    - 事件流贯穿：发布 RUN_STARTED/RUN_COMPLETED/RUN_FAILED/RUN_CANCELLED
    - 失败不抛异常：所有失败转为 RunResult，由 CLIApp 处理
    """

    def __init__(
        self,
        decider: ModelDecider,
        tool_registry: ToolRegistry,
        *,
        contract_builder: ContractBuilder | None = None,
        project_id: str = "loom",
        model_client: Any = None,
        checkpoint_manager: Any = None,
        project_context: ProjectContext | None = None,
    ) -> None:
        """初始化任务运行器。

        Args:
            decider: 决策器，通常是 ModelDecider。
            tool_registry: 工具注册表，实现 ToolExecutor 接口。
            contract_builder: 契约生成器。None 时使用默认 ContractBuilder。
            project_id: 项目标识，用于生成 session_id。
            model_client: 模型客户端引用，供 CLI 命令（如 /model）查询与切换。
            checkpoint_manager: 检查点管理器，用于会话保存与恢复。
                None 时不支持 -r/-c 恢复。
            project_context: 项目级上下文管理器。None 时自动创建一个
                指向当前工作目录的 ProjectContext。非 None 时使用传入实例。
                会通过 decider.set_project_context 注入到 ModelDecider，
                使其在每次决策时把 LOOM.md 内容拼入系统提示。
        """
        self._decider = decider
        self._tool_registry = tool_registry
        self._contract_builder = contract_builder or ContractBuilder()
        self._project_id = project_id
        self._model_client = model_client
        self._checkpoint_manager = checkpoint_manager
        # 项目级上下文：未传入时创建默认实例（指向当前工作目录）
        self._project_context = project_context or ProjectContext(project_dir=".")
        # 把项目上下文注入到 decider，使其在系统提示中加入 LOOM.md 内容
        # 仅当 decider 暴露 set_project_context 方法时注入
        set_ctx = getattr(decider, "set_project_context", None)
        if callable(set_ctx):
            set_ctx(self._project_context)
        # 上下文压缩器：注入 ModelClient 以支持全压缩
        self._compactor = ContextCompactor(model_client=model_client)
        # 独立验收器：注册 test/lint/assertion/manual 四类验收器，
        # 在模型声明 stop 后由代码核对契约验收标准（T4 独立控制）。
        # workspace 指向当前工作目录，AssertionChecker 据此扫描代码文件。
        self._verifier = self._build_verifier()
        # session 序号（进程内递增）
        self._session_seq = 0
        # 恢复会话上下文（由 set_resume_session 设置）
        self._resume_session_id: str | None = None
        self._resume_checkpoint_id: str | None = None
        self._resume_observations: list[Any] = []

    # ------------------------------------------------------------
    # 公开属性（供 CLI 命令访问）
    # ------------------------------------------------------------

    @property
    def model_client(self) -> Any:
        """返回模型客户端引用。"""
        return self._model_client

    @property
    def tool_registry(self) -> ToolRegistry:
        """返回工具注册表。"""
        return self._tool_registry

    @property
    def decider(self) -> ModelDecider:
        """返回决策器。"""
        return self._decider

    @property
    def checkpoint_manager(self) -> Any:
        """返回检查点管理器。"""
        return self._checkpoint_manager

    @property
    def compactor(self) -> ContextCompactor:
        """返回上下文压缩器。"""
        return self._compactor

    @property
    def verifier(self) -> AcceptanceVerifier:
        """返回独立验收器。"""
        return self._verifier

    @property
    def project_context(self) -> ProjectContext:
        """返回项目级上下文管理器。"""
        return self._project_context

    def set_resume_session(
        self,
        session_id: str,
        checkpoint_id: str | None = None,
    ) -> None:
        """设置恢复会话上下文。

        下次 run() 时，将使用此 session_id 而非生成新 ID，
        并从检查点恢复观察历史，使 Agent Loop 能在原会话基础上继续。

        Args:
            session_id: 要恢复的会话 ID。
            checkpoint_id: 检查点 ID。None 时取该会话最新的检查点。
        """
        self._resume_session_id = session_id
        self._resume_checkpoint_id = checkpoint_id
        # 预加载观察历史
        self._resume_observations = self._load_observations_from_checkpoint(
            session_id, checkpoint_id
        )

    def _load_observations_from_checkpoint(
        self,
        session_id: str,
        checkpoint_id: str | None,
    ) -> list[Any]:
        """从检查点加载观察历史。

        Args:
            session_id: 会话 ID。
            checkpoint_id: 检查点 ID。

        Returns:
            观察列表（可能为空）。
        """
        if self._checkpoint_manager is None:
            return []

        try:
            if checkpoint_id is not None:
                cp = self._checkpoint_manager.load_checkpoint(checkpoint_id)
            else:
                cps = self._checkpoint_manager.list_checkpoints(session_id=session_id)
                cp = cps[0] if cps else None

            if cp is None:
                return []

            # 从 progress_state 提取观察历史
            progress_state = cp.progress_state or {}
            if not isinstance(progress_state, dict):
                return []
            # Progress 工件中可能保存了观察历史
            items = progress_state.get("items", [])
            observations: list[Any] = []
            from src.agent.types import Observation

            for item in items:
                if isinstance(item, dict):
                    observations.append(
                        Observation(
                            tool_name=str(item.get("tool_name", "")),
                            success=bool(item.get("success", False)),
                            output=str(item.get("output", "")),
                            error=item.get("error"),
                            metadata=item.get("metadata", {}),
                        )
                    )
            return observations
        except Exception:  # noqa: BLE001
            # 恢复失败时返回空列表，不影响新会话启动
            return []

    async def run(
        self,
        user_input: str,
        bus: EventBus,
        cancel: CancelController,
    ) -> RunResult:
        """执行用户任务。

        如果之前调用了 set_resume_session，将使用恢复的 session_id，
        并把检查点中的观察历史注入 AgentLoop，实现跨会话连续推理。

        Args:
            user_input: 用户原始输入。
            bus: 事件总线。
            cancel: 取消控制器。

        Returns:
            RunResult 描述执行结果。
        """
        # 1. 生成 session_id 与 Session（恢复模式时复用原 session_id）
        if self._resume_session_id is not None:
            session_id = self._resume_session_id
            # 恢复模式用完后清除，避免后续 run 继续复用
            self._resume_session_id = None
            self._resume_checkpoint_id = None
        else:
            self._session_seq += 1
            session_id = f"{self._project_id}-session-{self._session_seq:04d}"

        run_id = uuid.uuid4().hex
        session = Session.create(
            session_id=session_id,
            project_id=self._project_id,
            task_intent=user_input,
        )

        # 2. 构造任务契约（启发式或模型增强，异步版本避免事件循环冲突）
        try:
            contract = await self._contract_builder.build_async(user_input)
        except Exception as error:  # noqa: BLE001
            # 契约构造失败，直接返回失败结果
            return RunResult(
                run_id=run_id,
                session_id=session_id,
                failure_reason=f"契约构造失败：{error}",
            )
        session.meta.contract_id = contract.contract_id

        # 3. 发布 RUN_STARTED 事件
        ctx = RunContext.new_run(session_id=session_id, run_id=run_id)
        start_run(session, contract, bus)

        # 4. 检查取消（在开始前）
        if cancel.is_cancelled:
            return self._finish_cancelled(ctx, bus, contract, cancel.reason)

        # 5. 运行 Agent Loop
        try:
            result = await self._run_loop(contract, ctx, bus, cancel)
        except CancelRequested as error:
            return self._finish_cancelled(ctx, bus, contract, str(error))
        except Exception as error:  # noqa: BLE001
            # AgentLoop 异常：发布 RUN_FAILED 并返回
            finish_run(
                ctx,
                bus,
                is_complete=False,
                failure_reason=f"运行器异常：{error}",
            )
            return RunResult(
                run_id=run_id,
                session_id=session_id,
                failure_reason=f"运行器异常：{error}",
            )

        # 6. 发布终态事件并返回 RunResult
        return self._finish_result(ctx, bus, contract, result, run_id, session_id)

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _build_verifier(self) -> AcceptanceVerifierImpl:
        """构建独立验收器，注册 test/lint/assertion/manual 四类验收器。

        - test: 运行 pytest（工作目录为项目根）
        - lint: 运行 pyright src（工作目录为项目根）
        - assertion: 状态断言（文件存在/包含/非空/实际逻辑检测）
        - manual: 手动验收（默认未通过）

        workspace 指向当前工作目录，AssertionChecker 据此扫描代码文件，
        判断是否为桩代码或含实际实现。
        """
        registry = VerifierRegistry()
        cwd = str(self._project_context.project_dir)
        registry.register("test", TestRunner(cwd=cwd))
        registry.register("lint", LintRunner(cwd=cwd))
        registry.register("assertion", AssertionChecker(workspace=cwd))
        registry.register("manual", ManualVerifier())
        return AcceptanceVerifierImpl(registry)

    async def _run_loop(
        self,
        contract: TaskContract,
        ctx: RunContext,
        bus: EventBus,
        cancel: CancelController,
    ) -> Any:
        """运行 Agent Loop，并在每步前后检查取消信号。

        AgentLoop 本身不感知取消信号，由本方法在外层包装：
        - 在 loop.run() 之前检查取消
        - loop.run() 是阻塞调用，取消信号通过本方法的检查点生效

        由于 AgentLoop.run() 是一个完整的协程，无法在步间插入取消检查，
        所以这里采用"前置检查 + 后置清理"策略：
        - 进入 run 前检查取消，已取消则抛 CancelRequested
        - run 期间用户按 Ctrl+C，cancel 标志位被设置
        - 当前步执行完成后（loop.run() 仍阻塞中），无法立即中断
        - 改进方案：将 AgentLoop 改为步进式，但本阶段保持简单实现

        Args:
            contract: 任务契约。
            ctx: 运行上下文。
            bus: 事件总线。
            cancel: 取消控制器。

        Returns:
            AgentResult。

        Raises:
            CancelRequested: 进入 run 前已被取消。
        """
        # 前置检查
        cancel.check_cancelled()

        loop = AgentLoop(
            contract=contract,
            decider=self._decider,
            tool_executor=self._tool_registry,
            verifier=self._verifier,
            event_callback=self._make_event_callback(bus, ctx),
            compactor=self._compactor,
        )

        # 异步执行 loop.run()，同时监控取消信号
        # 通过 asyncio.wait_for + 取消任务的方式实现步间取消
        loop_task = asyncio.create_task(loop.run())
        cancel_checker = asyncio.create_task(self._watch_cancel(cancel))

        try:
            done, pending = await asyncio.wait(
                {loop_task, cancel_checker},
                return_when=asyncio.FIRST_COMPLETED,
            )

            if cancel_checker in done and not loop_task.done():
                # 取消信号先到：取消 loop 任务
                loop_task.cancel()
                try:
                    await loop_task
                except (asyncio.CancelledError, Exception):
                    pass
                raise CancelRequested(cancel.reason)

            # loop 先完成
            cancel_checker.cancel()
            try:
                await cancel_checker
            except (asyncio.CancelledError, Exception):
                pass

            return loop_task.result()

        except CancelRequested:
            raise
        except asyncio.CancelledError:
            # 外层取消，传播
            raise

    async def _watch_cancel(self, cancel: CancelController) -> None:
        """监控取消信号，被请求时返回。

        通过短轮询方式检查取消标志位，避免阻塞事件循环。

        Args:
            cancel: 取消控制器。
        """
        while not cancel.is_cancelled:
            await asyncio.sleep(0.1)
        return

    def _make_event_callback(self, bus: EventBus, ctx: RunContext) -> Any:
        """构造 AgentLoop 事件回调，把内部事件转发到 EventBus。

        AgentLoop 的 event_callback 是同步的，
        通过 RunContext.make_event 构造 Event，再经 EventBus.publish 发布，
        供 StreamingRenderer 流式渲染。

        Args:
            bus: 事件总线。
            ctx: 运行上下文（提供 run_id / session_id / sequence）。

        Returns:
            回调函数 (event_type: str, payload: dict) -> None。
        """

        def callback(event_type: str, payload: dict[str, Any]) -> None:
            event_type_map = {
                "decision": EventType.AGENT_DECISION,
                "tool_call": EventType.TOOL_CALLED,
                "tool_result": EventType.TOOL_RESULT,
                "compact": EventType.LOG,
                # Token 级流式输出：模型 reasoning/explanation 文本 chunk
                "token": EventType.TOKEN_STREAMED,
            }
            et = event_type_map.get(event_type)
            if et is not None:
                bus.publish(ctx.make_event(et, payload=payload))

        return callback

    def _finish_cancelled(
        self,
        ctx: RunContext,
        bus: EventBus,
        contract: TaskContract,
        reason: str,
    ) -> RunResult:
        """发布 RUN_CANCELLED 事件并返回 cancelled 结果。

        Args:
            ctx: 运行上下文。
            bus: 事件总线。
            contract: 任务契约。
            reason: 取消原因。

        Returns:
            cancelled 的 RunResult。
        """
        bus.publish(
            ctx.make_event(
                EventType.RUN_CANCELLED,
                payload={
                    "reason": reason,
                    "contract_id": contract.contract_id,
                },
            )
        )
        return RunResult(
            run_id=ctx.run_id,
            session_id=ctx.session_id,
            is_cancelled=True,
            failure_reason=reason,
            summary={"取消原因": reason},
        )

    def _finish_result(
        self,
        ctx: RunContext,
        bus: EventBus,
        contract: TaskContract,
        result: Any,
        run_id: str,
        session_id: str,
    ) -> RunResult:
        """根据 AgentResult 发布终态事件并返回 RunResult。

        Args:
            ctx: 运行上下文。
            bus: 事件总线。
            contract: 任务契约。
            result: AgentLoop 返回的 AgentResult。
            run_id: 运行 ID。
            session_id: 会话 ID。

        Returns:
            对应的 RunResult。
        """
        is_complete = bool(result.is_complete)
        summary = {
            "步数": result.steps_taken,
            "耗时": f"{result.time_used:.2f}s",
            "终态": str(result.final_state),
        }

        if is_complete:
            finish_run(
                ctx,
                bus,
                is_complete=True,
                extra_payload=summary,
            )
            return RunResult(
                run_id=run_id,
                session_id=session_id,
                is_complete=True,
                summary=summary,
            )

        # 失败
        summary["失败原因"] = result.failure_reason or "未知"
        finish_run(
            ctx,
            bus,
            is_complete=False,
            failure_reason=result.failure_reason,
            extra_payload=summary,
        )
        return RunResult(
            run_id=run_id,
            session_id=session_id,
            is_complete=False,
            failure_reason=result.failure_reason,
            summary=summary,
        )
