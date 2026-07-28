"""系统提示组装器：把角色、工具定义、记忆简报、行为指令拼成最终 system prompt。

对应 spec 的"任务感知上下文"Requirement 与概念导论 T3：
- 进入模型窗口的内容由当前任务和观察决定，而不是把全部历史堆回去
- 记忆简报（stable_rules / candidate_memory）由记忆系统提供，本模块只负责格式化
- 工具定义来自工具注册表，本模块只负责渲染成模型可读的文本
- 行为指令（spec 中的关键约束）由调用方追加，本模块保证顺序稳定

设计依据：
- 抽取靠模型，治理靠代码：哪些规则进 prompt 由代码按层级决定，不由模型自选
- 上下文窗口不等于任务状态：本模块只负责"组装窗口内的内容"，
  任务状态（计划、进度、决策、证据）由 Session/Progress 等模块独立持久化
"""

from __future__ import annotations

from typing import Any


class PromptBuilder:
    """系统提示组装器。

    通过链式调用收集系统提示的各组成部分，最终调用 build() 输出完整字符串。
    组装顺序固定为：角色 -> 行为指令 -> 工具定义 -> 记忆简报 -> 任务上下文。
    固定顺序保证模型每次看到的提示结构稳定，便于调试与归因。

    设计原则：
    - 不直接耦合记忆系统或工具注册表，仅接收已结构化的数据
    - 缺省部分（无工具、无记忆简报）应优雅降级，不输出空标题
    """

    # 默认角色描述：编码 Agent 的基本职责
    DEFAULT_ROLE = (
        "你是一个编码 Agent。你的任务是在真实工作空间中持续推进编码任务，"
        "通过工具调用改变外部环境，并依据观察结果调整下一步行动。"
    )

    def __init__(self, role: str | None = None) -> None:
        """初始化组装器。

        Args:
            role: 系统角色描述。None 时使用 DEFAULT_ROLE。
        """
        self._role: str = role if role is not None else self.DEFAULT_ROLE
        self._instructions: list[str] = []
        self._tools: list[dict[str, Any]] = []
        self._stable_rules: list[str] = []
        self._candidate_memory: list[dict[str, Any]] = []
        self._task_context: dict[str, Any] = {}

    # ------------------------------------------------------------
    # 链式添加方法
    # ------------------------------------------------------------

    def add_instruction(self, text: str) -> "PromptBuilder":
        """追加一条行为指令。

        行为指令对应 spec 中的关键约束（如"完成由证据决定"、"高风险动作需审批"）。
        多次调用按追加顺序输出。

        Args:
            text: 指令文本。

        Returns:
            self，支持链式调用。
        """
        if text:
            self._instructions.append(text)
        return self

    def add_tool(self, name: str, description: str, parameters: dict[str, Any]) -> "PromptBuilder":
        """添加一个工具定义。

        工具定义来自工具注册表，本模块负责渲染成模型可读的文本块。
        工具描述应包含：名称、用途、参数 schema。

        Args:
            name: 工具名称。
            description: 工具用途描述。
            parameters: 参数 schema（key -> 类型描述或 schema dict）。

        Returns:
            self，支持链式调用。
        """
        self._tools.append(
            {
                "name": name,
                "description": description,
                "parameters": parameters,
            }
        )
        return self

    def set_memory_brief(
        self,
        stable_rules: list[str] | None = None,
        candidate_memory: list[dict[str, Any]] | None = None,
    ) -> "PromptBuilder":
        """设置记忆简报。

        记忆简报来自记忆系统的 working memory 构建（task_brief）：
        - stable_rules: 来自 semantic_rules 的稳定规则，必须遵守
        - candidate_memory: 来自 consolidated_sessions 的候选经验，可参考

        本模块只负责格式化，不负责检索或过滤（那是记忆系统的责任）。

        Args:
            stable_rules: 必须遵守的长期规则列表。
            candidate_memory: 可参考的过往经验列表，每项至少含 summary 字段。

        Returns:
            self，支持链式调用。
        """
        self._stable_rules = list(stable_rules or [])
        self._candidate_memory = list(candidate_memory or [])
        return self

    def set_task_context(self, context: dict[str, Any]) -> "PromptBuilder":
        """设置当前任务上下文。

        任务上下文包括当前任务目标、范围、已完成的步骤、剩余步骤等。
        这些信息由 Session/Progress 模块维护，不是聊天历史的一部分。

        Args:
            context: 任务上下文 dict。

        Returns:
            self，支持链式调用。
        """
        self._task_context = dict(context)
        return self

    # ------------------------------------------------------------
    # 构建方法
    # ------------------------------------------------------------

    def build(self) -> str:
        """组装并返回完整系统提示。

        组装顺序固定：角色 -> 行为指令 -> 工具定义 -> 记忆简报 -> 任务上下文。
        缺省部分（如无工具、无记忆简报）不输出对应标题，避免噪声。

        Returns:
            完整的系统提示字符串。
        """
        sections: list[str] = []

        # 1. 角色描述（始终输出）
        sections.append(f"# 角色\n{self._role}")

        # 2. 行为指令（仅在存在时输出）
        if self._instructions:
            items = "\n".join(f"- {item}" for item in self._instructions)
            sections.append(f"# 行为指令\n{items}")

        # 3. 工具定义（仅在存在时输出）
        if self._tools:
            tool_blocks = [self._format_tool(tool) for tool in self._tools]
            sections.append("# 可用工具\n" + "\n\n".join(tool_blocks))

        # 4. 记忆简报（仅在存在时输出）
        memory_section = self._format_memory_brief()
        if memory_section:
            sections.append(memory_section)

        # 5. 任务上下文（仅在存在时输出）
        if self._task_context:
            context_lines = "\n".join(
                f"- {key}: {value}" for key, value in self._task_context.items()
            )
            sections.append(f"# 任务上下文\n{context_lines}")

        return "\n\n".join(sections)

    # ------------------------------------------------------------
    # 内部格式化方法
    # ------------------------------------------------------------

    def _format_tool(self, tool: dict[str, Any]) -> str:
        """格式化单个工具定义。

        Args:
            tool: 工具定义 dict，含 name / description / parameters。

        Returns:
            工具描述文本块。
        """
        params = tool.get("parameters", {})
        if params:
            param_lines = "\n".join(
                f"  - {name}: {schema}" for name, schema in params.items()
            )
            params_text = f"\n参数:\n{param_lines}"
        else:
            params_text = ""

        return f"## {tool['name']}\n{tool['description']}{params_text}"

    def _format_memory_brief(self) -> str:
        """格式化记忆简报段落。

        稳定规则与候选经验分两个子段输出，便于模型区分"必须遵守"与"可参考"。
        缺省时不输出对应子段。

        Returns:
            记忆简报文本，无内容时返回空字符串。
        """
        sub_sections: list[str] = []

        if self._stable_rules:
            rules = "\n".join(f"- {rule}" for rule in self._stable_rules)
            sub_sections.append(
                "## 必须遵守的长期规则（来自记忆系统，不是本次用户输入）\n"
                f"{rules}"
            )

        if self._candidate_memory:
            items = "\n".join(
                f"- {memory.get('summary', str(memory))}"
                for memory in self._candidate_memory
            )
            sub_sections.append(f"## 可参考的过往经验\n{items}")

        if not sub_sections:
            return ""
        return "# 记忆简报\n" + "\n\n".join(sub_sections)
