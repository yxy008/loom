"""基于模型客户端的决策器：把 ModelClient 适配为 Decider。

对应 spec 的"主 Agent Loop 闭环"与概念导论 T1（运行时闭环）：
- PLAN 阶段由 Decider 产出 Action，Action 来源于模型对契约与观察历史的推理
- 上一步观察通过 observations 列表传给模型，模型据此改变下一步行动
- 行动类型由代码约束为合法枚举（tool_call / stop / fail），不交给模型自由发挥

设计依据：
- 抽取靠模型，治理靠代码：模型只产出结构化决策，合法性校验由代码执行
- 上下文窗口不等于任务状态：观察历史以 Observation 列表形式传入，
  不依赖模型内部记忆，保证跨步推理可追溯
- 失败降级：模型调用失败或返回非法结构时，产出 fail Action，
  由 AgentLoop 按 escalation 策略处理，不向上抛异常
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
import re

from src.agent.plan_mode import PlanManager
from src.agent.types import Action, Decider, Observation
from src.contract.types import TaskContract
from src.context.project_context import ProjectContext
from src.context.prompt import PromptBuilder
from src.context.repo_map import RepoMapGenerator
from src.context.window import ContextWindow
from src.model.client import ModelClient
from src.model.types import ModelRequest, ModelResponse
from src.tools.todo_store import TodoStore


# 模型决策输出的结构化 schema
# 字段说明：
# - kind: 行动类型，必须为 tool_call / stop / fail 之一
# - tool_name: 工具名（kind=tool_call 时必填，其他场景可为空字符串）
# - args: 工具参数 dict（kind=tool_call 时使用）
# - reason: 决策理由，用于 trace 与归因
_DECISION_SCHEMA: dict[str, Any] = {
    "kind": "str",
    "reason": "str",
}


# 合法的 Action kind 值（与 src/agent/types.py 的 ACTION_KINDS 保持一致）
_VALID_KINDS: frozenset[str] = frozenset({"tool_call", "stop", "fail"})

# 文件读取工具集合：这些工具的观察结果包含文件内容，标记为 file_content category
# 在 ContextWindow 压缩时优先丢弃（文件内容可重新读取）
# 注意：file_write/file_edit 的观察记录了任务进度（已生成/修改了哪些文件），
# 不应被最先丢弃，因此不放入此集合，而是走 tool_result 优先级
_FILE_READ_TOOLS: frozenset[str] = frozenset({"file_read"})


class _ToolCallCounter:
    """递增的 tool_call_id 生成器。

    生成 call_1, call_2, ... 格式的唯一 ID，
    用于关联 assistant 的 tool_call 与 tool 角色的结果消息。
    """

    def __init__(self) -> None:
        self._count = 0

    def next(self) -> str:
        """返回下一个 tool_call_id。"""
        self._count += 1
        return f"call_{self._count}"

    def reset(self) -> None:
        """重置计数器（新会话时调用）。"""
        self._count = 0


# 模块级单例：decider 内部使用，保证整个会话 tool_call_id 唯一
_tool_call_counter = _ToolCallCounter()


class ModelDecider(Decider):
    """基于 ModelClient 的决策器。

    实现 Decider Protocol，把"契约 + 观察历史"转为模型请求，
    再把模型返回的结构化结果转为 Action。

    依赖注入：
    - model_client: 模型调用客户端（已配置好 Provider 与重试策略）
    - tool_schemas: 可用工具的 schema 列表（来自 ToolRegistry.get_schemas），
      注入到系统提示，让模型知道可调用哪些工具
    - prompt_builder: 系统提示组装器，None 时使用默认

    设计原则：
    - 不直接耦合 ToolRegistry：只接收已结构化的 tool_schemas 列表
    - 模型调用失败时降级为 fail Action，不抛异常给 AgentLoop
    - 返回的 Action 始终通过 Action 自身的合法性校验（kind/tool_name 必填）
    """

    def __init__(
        self,
        model_client: ModelClient,
        tool_schemas: list[dict[str, Any]] | None = None,
        *,
        prompt_builder: PromptBuilder | None = None,
        model_role: str = "primary",
        project_context: ProjectContext | None = None,
        plan_manager: PlanManager | None = None,
        context_window: ContextWindow | None = None,
        token_callback: Callable[[str], None] | None = None,
    ) -> None:
        """初始化决策器。

        Args:
            model_client: 模型调用客户端。
            tool_schemas: 可用工具 schema 列表。None 时视为无工具可用，
                模型只能选择 stop 或 fail。
            prompt_builder: 自定义提示组装器。None 时使用默认 PromptBuilder。
            model_role: 模型角色，primary 或 secondary。
            project_context: 项目级上下文管理器。非 None 时，
                会在系统提示中注入项目根目录 LOOM.md 的内容。
                None 时不注入项目上下文（保持原有行为）。
            plan_manager: 可选的 Plan 模式管理器。提供时，若 needs_plan() 为 True，
                会在系统提示中注入"请先用 todo_write 制定计划"的指令。
                None 时不注入 Plan 指令（保持原有行为）。
            context_window: 可选的上下文窗口管理器。非 None 时，decide() 跨调用
                维护多轮对话历史（初始 user 消息 + 每步 assistant 决策 + tool 结果），
                通过 ContextWindow 的字符预算裁剪旧消息。None 时内部创建默认窗口
                （8000 字符预算）。
            token_callback: 可选的文本 chunk 回调。提供时 decide() 走流式路径
                （model_client.stream_request），把模型 reasoning/explanation 文本
                实时回调给上层（如 AgentLoop 的 event_callback）。
                None 时走阻塞 request() 路径（保持原有行为）。
        """
        self._model_client = model_client
        self._tool_schemas = list(tool_schemas or [])
        self._prompt_builder = prompt_builder or PromptBuilder()
        self._model_role = model_role
        self._project_context = project_context
        self._plan_manager = plan_manager
        # 上一次 decide() 调用消耗的 total_tokens；AgentLoop 据此累加 tokens_used
        self._last_usage: int = 0
        # 多轮对话历史管理
        # 注意：不能用 `or`，因为 ContextWindow 实现了 __len__，
        # 空 window（0 条消息）会被判定为 falsy，导致传入的 window 被丢弃
        self._context_window = (
            context_window if context_window is not None else ContextWindow(char_budget=48000)
        )
        self._last_action: Action | None = None
        self._processed_obs_count: int = 0
        # Token 流式回调：由 AgentLoop 注入，把模型文本 chunk 实时发到 event_callback
        self._token_callback = token_callback
        # 已生成/修改的文件清单：从 observations 中提取，注入系统提示，
        # 让模型始终知道当前已产出哪些文件，避免重复生成或遗漏
        self._generated_files: set[str] = set()

    # ------------------------------------------------------------
    # 公开属性
    # ------------------------------------------------------------

    @property
    def project_context(self) -> ProjectContext | None:
        """返回项目级上下文管理器（可能为 None）。"""
        return self._project_context

    @property
    def last_usage(self) -> int:
        """返回上一次 decide() 调用消耗的 total_tokens。

        AgentLoop 在每次 decide() 后读取此值累加到 tokens_used，
        使 Budget.max_cost_tokens 检查真正生效。模型调用失败或
        provider 不暴露用量时为 0。
        """
        return self._last_usage

    def set_project_context(self, context: ProjectContext | None) -> None:
        """设置项目级上下文管理器。

        允许在 Decider 构造后注入 ProjectContext（例如由 TaskRunner 在
        初始化时创建并注入）。传入 None 可清除已注入的上下文。

        Args:
            context: 项目级上下文管理器，或 None。
        """
        self._project_context = context

    def set_plan_manager(self, plan_manager: PlanManager | None) -> None:
        """设置 Plan 模式管理器。

        允许在 Decider 构造后注入 PlanManager（例如由 TaskRunner 在
        初始化时创建并注入）。传入 None 可清除已注入的管理器。

        Args:
            plan_manager: Plan 模式管理器，或 None。
        """
        self._plan_manager = plan_manager

    def set_token_callback(
        self, callback: Callable[[str], None] | None
    ) -> None:
        """设置 Token 流式回调。

        允许在 Decider 构造后注入 token_callback（例如由 AgentLoop 在
        初始化时创建并注入）。提供后 decide() 走流式路径
        （model_client.stream_request），把模型 reasoning/explanation 文本
        实时回调给上层。传入 None 可清除已注入的回调，回退到阻塞 request()。

        Args:
            callback: 文本 chunk 回调，或 None。
        """
        self._token_callback = callback

    async def decide(
        self,
        contract: TaskContract,
        observations: list[Observation],
    ) -> Action:
        """根据契约与历史观察决策下一步行动。

        多轮对话历史流程：
        1. 组装系统提示（角色 + 行为指令 + 工具定义 + 任务上下文）
        2. 更新 ContextWindow：
           - 首次调用：添加初始 user 消息（任务意图）
           - 后续调用：追加上一步 Action（assistant）+ 新 Observation（user）
        3. 从 ContextWindow.build() 获取裁剪后的消息序列
        4. 调用模型获取结构化决策
        5. 把决策 dict 转为 Action 对象，存为 self._last_action
        6. 任何环节失败均降级为 fail Action

        Args:
            contract: 任务契约，提供意图、范围、验收标准。
            observations: 截至当前的观察历史（按时间顺序）。

        Returns:
            下一步 Action。
        """
        # 扫描观察历史，更新已生成文件清单（注入系统提示用）
        self._update_generated_files(observations)
        system_prompt = self._build_system_prompt(contract)

        # 更新多轮对话历史
        self._update_conversation_history(contract, observations)

        # 从 ContextWindow 构建裁剪后的消息序列
        conversation_messages = self._context_window.build()

        # 有 tools 时优先 native function calling：不传 output_schema，
        # 避免模型在 content 中手动构造 JSON 时转义错误（特别是大段代码 content）。
        # 无 tools 时（如纯决策场景）保留 output_schema 引导模型输出结构化 JSON。
        output_schema = _DECISION_SCHEMA if not self._tool_schemas else None

        request = ModelRequest(
            input="",  # 多轮模式下 input 为空，使用 messages
            instructions=[system_prompt],
            output_schema=output_schema,
            tools=self._tool_schemas,
            model_role=self._model_role,
            messages=conversation_messages,
        )

        # 模型调用：注入 token_callback 且 model_client 支持流式时走 stream_request，
        # 把模型 reasoning/explanation 文本实时回调给上层（AgentLoop 的 event_callback）；
        # 否则走阻塞 request() 保持原有行为
        #
        # transient 错误（如模型偶发返回非结构化内容导致解析失败）做有限重试，
        # 避免偶发解析失败直接导致任务 FAILED。非 transient 错误不重试。
        #
        # 流式降级策略：流式路径连续 transient 失败后，降级到非流式 request() 再试。
        # 某些 OpenAI 兼容 API（如第三方代理）在流式 + tool_choice="required" 时不稳定，
        # 非流式模式下 tool_choice 更可靠。降级到非流式作为恢复手段。
        max_attempts = 3  # 共 3 次尝试（1 次原始 + 2 次重试）
        use_stream = (
            self._token_callback is not None
            and hasattr(self._model_client, "stream_request")
        )
        response: ModelResponse | None = None
        for attempt in range(1, max_attempts + 1):
            if use_stream:
                response = await self._model_client.stream_request(
                    request, on_token=self._token_callback
                )
            else:
                response = await self._model_client.request(request)
            # 累计本次模型调用的 token 用量（供 AgentLoop 读取累加 tokens_used）
            self._last_usage = self._extract_total_tokens(response)
            if response.is_valid and isinstance(response.content, dict):
                break  # 成功，退出重试循环
            # 失败：判断是否 transient 且未达上限
            error_msg = response.error or ""
            error_lower = error_msg.lower()
            # transient 错误 + 网络/API 偶发错误均允许有限重试
            is_transient = (
                error_msg.startswith("transient_")
                or "流式调用失败" in error_msg
                or "timeout" in error_lower
                or "timed out" in error_lower
                or "connection" in error_lower
                or "rate limit" in error_lower
                or "overloaded" in error_lower
            )
            if is_transient and attempt < max_attempts:
                # 流式 transient 失败 2 次后降级到非流式（第 3 次用非流式）
                # 某些 API 在流式 + tool_choice="required" 时不稳定，
                # 非流式模式下 tool_choice 更可靠
                if use_stream and attempt >= 2:
                    use_stream = False
                continue
            # 非 transient 或已达上限，降级为 fail（保留原有逻辑）
            self._last_action = Action(
                kind="fail",
                reason=f"模型调用失败：{response.error or '返回结构非 dict'}",
            )
            return self._last_action

        # response 非 None（循环至少执行一次且成功才会到此）
        assert response is not None, "循环成功退出后 response 必非 None"
        content = response.content
        assert isinstance(content, dict), "response.content 已通过 isinstance 校验"
        self._last_action = self._parse_action(content)
        return self._last_action

    def _update_conversation_history(
        self,
        contract: TaskContract,
        observations: list[Observation],
    ) -> None:
        """更新多轮对话历史。

        采用 OpenAI 标准对话结构，让模型能用训练先验正确理解：
        - assistant(tool_call) → tool(result, tool_call_id) → assistant(next)
        - assistant(stop/fail) → user(feedback) → assistant(next)

        assistant 消息携带 tool_calls 字段（标准格式），content 为简洁自然语言。
        工具结果用 tool 角色 + tool_call_id，不再用 user 角色 + [工具结果] 格式。
        动作摘要 category 从 reasoning 降为 default（动作记录不是模型推理，
        不需要最高优先级保护，避免诱导复制消息被保留）。

        Args:
            contract: 任务契约。
            observations: 完整观察历史。
        """
        if self._last_action is None:
            # 首次调用：添加初始用户消息并 pin 住（永不丢弃）
            # 初始消息包含任务意图和验收标准，模型必须始终能看到，
            # 否则上下文裁剪后模型会忘记任务目标
            initial_message = self._build_initial_user_message(contract)
            self._context_window.add_user(initial_message)
            self._context_window.pin_last()
        else:
            # 后续调用：追加上一步 Action（assistant）
            # 动作摘要降为 default：动作记录不是模型推理，不需要最高优先级保护
            action_tool_calls = self._action_to_tool_calls(self._last_action)
            action_content = self._format_action_as_message(self._last_action)
            self._context_window.add_assistant(
                action_content,
                category="default",
                tool_calls=action_tool_calls,
            )
            # 追加新增观察（自上次处理后的）
            new_observations = observations[self._processed_obs_count:]
            # 为每个 tool_call 生成关联 ID
            if action_tool_calls:
                # 按顺序关联 observation 与 tool_call
                for i, obs in enumerate(new_observations):
                    # 按工具类型标记 category
                    obs_category = (
                        "file_content"
                        if obs.tool_name in _FILE_READ_TOOLS
                        else "tool_result"
                    )
                    # 关联到对应的 tool_call_id
                    tc_id = (
                        action_tool_calls[i]["id"]
                        if i < len(action_tool_calls)
                        else action_tool_calls[0]["id"]
                    )
                    self._context_window.add_tool(
                        self._format_observation_as_message(obs),
                        meta={"tool_name": obs.tool_name},
                        category=obs_category,
                        tool_call_id=tc_id,
                    )
            else:
                # stop/fail：用 user 角色反馈（非工具调用场景）
                for obs in new_observations:
                    obs_category = (
                        "file_content"
                        if obs.tool_name in _FILE_READ_TOOLS
                        else "tool_result"
                    )
                    self._context_window.add_user(
                        self._format_observation_as_message(obs),
                        category=obs_category,
                    )

        self._processed_obs_count = len(observations)

    @staticmethod
    def _action_to_tool_calls(action: Action) -> list[dict[str, Any]] | None:
        """把 Action 转为 OpenAI 标准 tool_calls 格式。

        tool_call 类型的 Action 转为 [{"id":..., "name":..., "arguments":...}]，
        stop/fail 类型返回 None（无 tool_call）。

        Args:
            action: 上一步的 Action。

        Returns:
            tool_calls 列表或 None。
        """
        if action.kind != "tool_call":
            return None
        if action.tool_calls:
            # 并行调用：每个调用一个 id
            result: list[dict[str, Any]] = []
            for name, args in action.tool_calls:
                result.append(
                    {
                        # _tool_call_counter.next() 已返回 "call_N" 格式，无需再加前缀
                        "id": _tool_call_counter.next(),
                        "name": name,
                        "arguments": args,
                    }
                )
            return result
        # 单调用
        return [
            {
                "id": _tool_call_counter.next(),
                "name": action.tool_name or "",
                "arguments": action.args,
            }
        ]

    @staticmethod
    def _build_initial_user_message(contract: TaskContract) -> str:
        """构建首次调用的初始用户消息。

        包含任务意图、范围、验收标准，让模型一开始就明确目标。
        验收标准是模型判断"何时可以调用 finish_task"的关键依据。

        Args:
            contract: 任务契约。

        Returns:
            初始用户消息字符串。
        """
        parts = [f"任务：{contract.intent}"]
        if contract.scope:
            parts.append(f"范围：{', '.join(contract.scope)}")
        if contract.acceptance_criteria:
            criteria_text = "\n".join(
                f"  - {c.description}" for c in contract.acceptance_criteria
            )
            parts.append(
                f"验收标准（必须逐条全部满足后才能调用 finish_task 声明完成）：\n{criteria_text}"
            )
            parts.append(
                "声明完成前请逐条自检：每个验收标准是否都有对应的实现证据。"
                "如有未满足的标准，继续使用 file_write/file_edit 等工具完善实现。"
            )
        parts.append("请开始执行任务。")
        return "\n".join(parts)

    @staticmethod
    def _format_action_as_message(action: Action) -> str:
        """把 Action 格式化为 assistant 消息的 content。

        废弃 [上一步] tool_call -> X | 理由: Y 格式（该格式诱导模型复制）。
        tool_call 类型的 Action 携带 tool_calls 字段，content 为简洁自然语言，
        让模型理解为"我刚调用了工具"，而不是可复制的模板格式。
        stop/fail 类型用简洁描述。

        Args:
            action: 上一步的 Action。

        Returns:
            assistant 消息内容字符串。
        """
        if action.kind == "tool_call":
            # tool_calls 字段携带实际调用信息，content 用简洁自然语言描述
            # 对于文件操作工具，保留文件路径，让模型知道操作了哪个文件
            if action.tool_calls:
                parts: list[str] = []
                for tool_name, args in action.tool_calls:
                    if tool_name in ("file_write", "file_edit") and isinstance(args, dict):
                        path = args.get("path", "")
                        parts.append(f"{tool_name}({path})" if path else tool_name)
                    else:
                        parts.append(tool_name)
                return f"调用了工具：{', '.join(parts)}"
            if action.tool_name:
                if action.tool_name in ("file_write", "file_edit") and isinstance(action.args, dict):
                    path = action.args.get("path", "")
                    if path:
                        return f"调用了 {action.tool_name} 操作文件 {path}"
                return f"调用了 {action.tool_name}"
            return "调用了工具"
        if action.kind == "stop":
            return action.reason or "声明任务完成"
        # fail
        return action.reason or "声明无法完成"

    @staticmethod
    def _format_observation_as_message(obs: Observation) -> str:
        """把 Observation 格式化为 tool 消息内容（工具结果）。

        单条工具输出截断到 2000 字符，避免一条观察耗尽整个上下文预算。
        失败时把 metadata 中的 hint/suggestion 等自我纠正线索拼入反馈，
        让模型能看到具体的纠正建议而非只看到错误信息。

        Args:
            obs: 工具执行观察。

        Returns:
            tool 消息内容字符串。
        """
        output = obs.output[:6000] if obs.output else ""
        error_info = f"\n错误：{obs.error}" if obs.error else ""
        # 从 metadata 中提取自我纠正线索，拼入反馈文本
        hints_text = ""
        if not obs.success and obs.metadata:
            hint = obs.metadata.get("hint")
            suggestion = obs.metadata.get("suggestion")
            occurrence_count = obs.metadata.get("occurrence_count")
            parts: list[str] = []
            if hint:
                parts.append(f"纠正建议：{hint}")
            if occurrence_count and isinstance(occurrence_count, int) and occurrence_count > 1:
                parts.append(
                    f"old_string 在文件中出现 {occurrence_count} 次，"
                    "请在 old_string 中包含更多上下文行使其唯一"
                )
            if suggestion:
                # suggestion 可能很长，截断到 800 字符避免占用过多上下文
                sug_preview = str(suggestion)[:800]
                parts.append(f"文件中最相似的内容（参考）：\n{sug_preview}")
            if parts:
                hints_text = "\n" + "；".join(parts)
        return f"{output}{error_info}{hints_text}"

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    @staticmethod
    def _extract_total_tokens(response: ModelResponse) -> int:
        """从 ModelResponse.usage 提取 total_tokens。

        AgentLoop 据此累加 tokens_used，使 Budget.max_cost_tokens 检查生效。
        usage 为 None（provider 不暴露用量或调用失败）时返回 0。

        Args:
            response: 模型响应对象。

        Returns:
            本次调用的 total_tokens，无用量信息时为 0。
        """
        usage = response.usage
        if not usage:
            return 0
        return int(usage.get("total_tokens", 0) or 0)

    def _build_system_prompt(self, contract: TaskContract) -> str:
        """组装系统提示。

        如果注入了 project_context，会在系统提示开头注入项目级上下文段落
        （来自项目根目录 LOOM.md），让模型始终能看到项目规范、架构约定等。
        RepoMap 仅对 Python 任务注入（非 Python 任务如前端游戏不需要扫描 Python 文件）。

        Args:
            contract: 任务契约。

        Returns:
            完整的系统提示字符串。
        """
        builder = PromptBuilder()
        # 注入项目级上下文（LOOM.md），放在最前面，作为基础规范
        # 限制大小避免占用过多 token（截断到 2000 字符）
        if self._project_context is not None:
            project_section = self._project_context.get_context_section()
            if project_section:
                # 截断过长的项目上下文，避免挤占任务上下文
                if len(project_section) > 2000:
                    project_section = project_section[:2000] + "\n...(项目上下文已截断)"
                builder.add_instruction(project_section)
            # 注入项目结构感知（repo map），仅对 Python 任务注入
            # 非 Python 任务（如前端 HTML/JS/CSS 游戏）不需要扫描 Python 文件，
            # 注入只会浪费 token 并分散模型注意力
            task_text = contract.intent.lower()
            is_python_task = any(
                kw in task_text for kw in (
                    "python", "pytest", "pyright", "pip", ".py",
                    "django", "flask", "fastapi", "pandas", "numpy",
                )
            )
            if is_python_task:
                repo_map = RepoMapGenerator(self._project_context.project_dir)
                repo_section = repo_map.get_context_section()
                if repo_section:
                    builder.add_instruction(repo_section)
        # 角色描述由 PromptBuilder.DEFAULT_ROLE 提供，不在此重复
        # 行为指令：验收 + 工具使用 + 任务执行原则合并为精简指令
        builder.add_instruction(
            "完成由证据决定：只有当所有验收标准都满足时才调用 finish_task 声明完成。"
            "尚未满足时继续调用工具，无法完成时调用 give_up。"
            "创建新文件用 file_write（一次性写入完整内容）；"
            "修改已有文件用 file_edit（编辑前先用 file_read 读取当前内容）。"
            "复杂任务（如Web应用、游戏）需要多个文件协作时，务必生成所有必要文件"
            "（如 HTML 入口、CSS 样式、JS 逻辑），不要只生成单个文件。"
            "大文件请拆分为多个小文件（如把游戏拆为 index.html + style.css + game.js + entities.js），"
            "每个文件保持在 400 行以内，避免单次输出过长被截断。"
        )
        # 结构化任务分解引导：避免模型生成桩代码或过早声明完成
        builder.add_instruction(
            "任务执行原则："
            "1. 复杂任务先用 todo_write 分解为可执行的子步骤，每步对应一个明确的产出物；"
            "2. 每个子步骤必须产出完整可用的实现，禁止生成占位符、桩代码、TODO 注释或"
            "\u201c后续实现\u201d等不完整内容；"
            "3. 生成代码后用 file_read 读取文件确认内容完整、未被截断，"
            "检查函数是否有完整实现体、是否有真实逻辑而非空壳，"
            "所有功能点是否都已落地，发现问题立即用 file_edit 修补；"
            "4. 声明 finish_task 前，逐条核对验收标准，确保每一条都有对应的实现证据。"
        )

        # Plan 模式：若需要制定计划，注入指令让模型先用 todo_write 制定计划
        if self._plan_manager is not None and self._plan_manager.needs_plan():
            builder.add_instruction(
                "【Plan 模式】"
                "这是复杂任务，请先用 todo_write 工具制定详细的执行计划，"
                "然后再按计划逐步执行。计划应包含：分解的步骤、每步使用的工具、预期结果。"
                "制定计划后立即按计划开始执行，使用 file_write 等工具完成每一步。"
                "每完成一步后更新 todo 状态，全部完成后调用 finish_task 声明完成。"
            )
            # 若已有被拒绝的计划，附上拒绝原因供模型参考
            plan = self._plan_manager.get_plan()
            if plan is not None and plan.rejection_reason:
                builder.add_instruction(
                    f"上一次计划被拒绝，原因：{plan.rejection_reason}。"
                    "请根据此原因调整计划。"
                )

        # 注入工具定义
        for schema in self._tool_schemas:
            name = schema.get("name", "")
            description = schema.get("description", "")
            parameters = schema.get("parameters", {})
            if name:
                builder.add_tool(name, description, parameters)

        # 注入任务上下文
        task_context: dict[str, Any] = {
            "任务意图": contract.intent,
            "任务范围": ", ".join(contract.scope) if contract.scope else "未指定",
            "验收标准": "; ".join(
                c.description for c in contract.acceptance_criteria
            ) or "无",
            "预算上限": (
                f"步数 {contract.budget.max_steps}, "
                f"时间 {contract.budget.max_time_seconds}s"
            ),
        }

        # 如果 TodoStore 非空，注入当前待办清单到任务上下文
        todo_store = TodoStore.get_instance()
        if not todo_store.is_empty():
            task_context["当前待办清单"] = todo_store.get_summary()

        # 注入已生成文件清单，让模型始终知道当前已产出哪些文件
        if self._generated_files:
            task_context["已生成文件"] = ", ".join(sorted(self._generated_files))

        builder.set_task_context(task_context)

        return builder.build()

    def _update_generated_files(self, observations: list[Observation]) -> None:
        """扫描观察历史，更新已生成/修改的文件清单。

        从 file_write / file_edit 工具的观察中提取文件路径，
        维护到 self._generated_files，供 _build_system_prompt 注入。

        Args:
            observations: 截至当前的观察历史。
        """
        for obs in observations:
            if obs.tool_name in ("file_write", "file_edit"):
                path = obs.metadata.get("path")
                if path:
                    self._generated_files.add(str(path))

    def _parse_action(self, content: dict[str, Any]) -> Action:
        """把模型返回的 dict 转为 Action 对象。

        Args:
            content: 模型返回的结构化决策。

        Returns:
            Action 实例。非法结构时降级为 fail Action。
        """
        kind = str(content.get("kind", "")).strip().lower()
        reason_text = str(content.get("reason", ""))

        # 非法 kind 处理：模型可能把工具名误填到 kind 字段
        if kind not in _VALID_KINDS:
            known_tools = {s.get("name", "") for s in self._tool_schemas}
            if kind in known_tools:
                # 模型把工具名填到了 kind，自动修正为 tool_call
                tool_name = kind
                args = content.get("args") or {}
                if not isinstance(args, dict):
                    args = {}
                try:
                    return Action(
                        kind="tool_call",
                        tool_name=tool_name,
                        args=args,
                        reason=reason_text or f"自动修正：kind={tool_name} -> tool_call",
                    )
                except ValueError as error:
                    return Action(kind="fail", reason=f"Action 构造失败：{error}")
            return Action(
                kind="fail",
                reason=f"模型返回非法 kind：{kind!r}，合法值为 {_VALID_KINDS}",
            )

        tool_name = content.get("tool_name")
        args = content.get("args") or {}
        reason = str(content.get("reason", ""))

        if kind == "tool_call":
            # 拦截 finish_task / give_up 工具调用，转成 stop / fail Action
            # 这两种工具是模型通过 native function calling 声明完成/放弃的出口
            if tool_name == "finish_task":
                summary = args.get("summary", "") if isinstance(args, dict) else ""
                return Action(
                    kind="stop",
                    reason=str(summary) if summary else "任务完成",
                )
            if tool_name == "give_up":
                give_up_reason = args.get("reason", "") if isinstance(args, dict) else ""
                return Action(
                    kind="fail",
                    reason=str(give_up_reason) if give_up_reason else "模型声明无法完成",
                )

            # 优先检查 tool_calls 列表（并行调用）
            raw_tool_calls = content.get("tool_calls")
            if isinstance(raw_tool_calls, list) and raw_tool_calls:
                calls: list[tuple[str, dict[str, Any]]] = []
                for item in raw_tool_calls:
                    if not isinstance(item, dict):
                        continue
                    item_name = item.get("tool_name")
                    item_args = item.get("args") or {}
                    if not isinstance(item_name, str) or not item_name:
                        continue
                    if not isinstance(item_args, dict):
                        item_args = {}
                    calls.append((item_name, item_args))
                if calls:
                    try:
                        return Action(
                            kind="tool_call",
                            tool_calls=calls,
                            reason=reason,
                        )
                    except ValueError as error:
                        return Action(
                            kind="fail", reason=f"Action 构造失败：{error}"
                        )

            # 单调用路径（向后兼容）
            # tool_call 必须有 tool_name
            if not tool_name or not isinstance(tool_name, str):
                return Action(
                    kind="fail",
                    reason="kind=tool_call 但未提供有效的 tool_name",
                )
            if not isinstance(args, dict):
                args = {}
            try:
                return Action(
                    kind="tool_call",
                    tool_name=tool_name,
                    args=args,
                    reason=reason,
                )
            except ValueError as error:
                return Action(kind="fail", reason=f"Action 构造失败：{error}")

        # stop 或 fail
        # 注意：不再检测 [上一步] 模式。模型在 premature_stop 反馈后可能输出
        # 含 [上一步] 的 reason，由 loop.py 的 premature_stop 处理器统一处理
        # 并提供格式反馈。在 decider 层转 fail 会绕过 loop 的重试机制。
        try:
            return Action(kind=kind, reason=reason)
        except ValueError as error:
            return Action(kind="fail", reason=f"Action 构造失败：{error}")
