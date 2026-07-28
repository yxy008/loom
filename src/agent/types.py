"""Agent Loop 的数据结构与抽象接口。

定义 Action / Observation / AgentResult 数据结构，
以及 Decider / ToolExecutor 抽象接口（Protocol）。

设计依据：
- AgentLoop 不直接耦合 ModelClient 与具体 Tool 实现，
  而是依赖 Decider 与 ToolExecutor 两个抽象接口，
  便于测试时完全 mock（对应 TDD 红绿灯测试）
- Decider 输入包含完整观察历史，保证上一步观察能改变下一步行动（T1 闭环）
- Observation 的 success 字段由代码核对（工具执行结果），
  不由模型自述（T4 独立控制）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from src.agent.state import AgentState
from src.contract.types import TaskContract


# Action kind 合法值
ACTION_KINDS: frozenset[str] = frozenset({"tool_call", "stop", "fail"})


@dataclass
class Action:
    """模型决策的行动。

    由 Decider 产出，描述下一步要做什么。
    kind 取值：
    - "tool_call": 调用工具，需提供 tool_name 与 args
    - "stop": 模型认为任务完成，进入 REFLECT 由代码核对契约验收
    - "fail": 模型认为无法完成，进入 REFLECT 由代码判定失败原因

    属性说明：
    - kind: 行动类型
    - tool_name: 工具名称（kind="tool_call" 时必填）；
        当提供 tool_calls 时自动取第一个调用的工具名
    - args: 工具参数（kind="tool_call" 时使用）
    - reason: 决策理由，用于 trace 与归因
    - tool_calls: 并行工具调用列表，每项为 (tool_name, args) 元组；
        非 None 时表示本轮决策并行调用多个工具，AgentLoop 用
        asyncio.gather 并行执行。None 时走单调用路径（向后兼容）
    """

    kind: str
    tool_name: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    tool_calls: list[tuple[str, dict[str, Any]]] | None = None

    def __post_init__(self) -> None:
        """校验 kind 合法性与 tool_call 必填项。"""
        if self.kind not in ACTION_KINDS:
            raise ValueError(
                f"Action.kind 必须为 {ACTION_KINDS}，得到 {self.kind!r}"
            )
        if self.kind == "tool_call":
            # 有 tool_calls 时，tool_name 自动取第一个调用的工具名
            if self.tool_calls:
                if not self.tool_name:
                    self.tool_name = self.tool_calls[0][0]
            elif not self.tool_name:
                raise ValueError("kind='tool_call' 时必须提供 tool_name")


@dataclass
class Observation:
    """工具执行后的观察。

    由 ToolExecutor 产出，描述工具执行结果。
    success 字段由代码核对（工具返回的 exit_code / 异常等），
    不由模型自述（T4 独立控制）。

    属性说明：
    - tool_name: 被调用的工具名称
    - success: 工具执行是否成功（由代码判定）
    - output: 工具输出（stdout / 结果文本）
    - error: 失败时的错误信息
    - metadata: 附加元数据（如 exit_code、耗时），不进入决策必填字段
    """

    tool_name: str
    success: bool
    output: str
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentResult:
    """Agent Loop 的最终结果。

    对应 spec "完成由证据决定"：
    is_complete 由契约验收结果决定，不由模型自述。
    trace 记录完整执行过程，便于回放与归因。

    属性说明：
    - contract_id: 关联的任务契约 ID
    - final_state: 终态（DONE / FAILED）
    - is_complete: 是否真正完成（契约验收全部通过）
    - steps_taken: 已执行步数
    - time_used: 已用时间（秒）
    - tokens_used: 已用 token 数
    - failure_reason: 失败原因（final_state=FAILED 时填写）
    - trace: 执行轨迹，每步含 state / action / observation
    """

    contract_id: str
    final_state: AgentState
    is_complete: bool
    steps_taken: int
    time_used: float
    tokens_used: int
    failure_reason: str | None = None
    trace: list[dict[str, Any]] = field(default_factory=list)


@runtime_checkable
class Decider(Protocol):
    """决策器接口。

    输入任务契约与观察历史，输出下一步行动。
    观察历史保证上一步观察能改变下一步行动（T1 闭环）。

    实现方可基于 ModelClient + PromptBuilder + ContextWindow 构建决策器，
    但 AgentLoop 不直接耦合这些实现细节。
    """

    async def decide(
        self,
        contract: TaskContract,
        observations: list[Observation],
    ) -> Action:
        """根据契约与历史观察决策下一步行动。

        Args:
            contract: 任务契约，提供意图、范围、验收标准。
            observations: 截至当前的观察历史（按时间顺序）。

        Returns:
            下一步 Action。
        """
        ...


@runtime_checkable
class ToolExecutor(Protocol):
    """工具执行器接口。

    输入 Action（工具调用），输出 Observation。
    具体实现由 Task 6/7 的工具注册表提供，AgentLoop 不直接耦合。
    """

    async def execute(self, action: Action) -> Observation:
        """执行工具调用并返回观察结果。

        Args:
            action: 工具调用 Action。

        Returns:
            工具执行 Observation。
        """
        ...
