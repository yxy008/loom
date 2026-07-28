"""Agent 状态机定义。

对应 spec SubTask 5.1：定义 PLAN / ACT / OBSERVE / REFLECT / DONE / FAILED 六状态。

状态语义：
- PLAN:     决策下一步行动（调用 Decider 产出 Action）
- ACT:      执行工具调用（含重试）
- OBSERVE:  记录观察结果，更新无进展计数
- REFLECT:  代码规则反思，决定下一个状态（继续 PLAN / DONE / FAILED）
- DONE:     任务完成（契约验收全部通过）
- FAILED:   任务失败（预算耗尽、无进展超限、模型自述失败且未通过验收）

转移规则：
  PLAN -> ACT | DONE | FAILED
  ACT  -> OBSERVE | FAILED
  OBSERVE -> REFLECT
  REFLECT -> PLAN | DONE | FAILED
  DONE / FAILED -> 终态，不再转移

设计依据：
- T1 运行时闭环：PLAN-ACT-OBSERVE-REFLECT 构成闭环，
  上一步观察通过 observations 列表传给下一步 PLAN，改变下一步行动
- T4 独立控制：REFLECT 阶段的完成判定由代码核对契约验收，
  不依赖模型自觉
"""

from __future__ import annotations

from enum import Enum


class AgentState(Enum):
    """Agent 状态机枚举。"""

    PLAN = "plan"
    ACT = "act"
    OBSERVE = "observe"
    REFLECT = "reflect"
    DONE = "done"
    FAILED = "failed"


# 合法状态转移表：key 是源状态，value 是可达目标状态集合
# 终态（DONE / FAILED）无后续转移
TRANSITIONS: dict[AgentState, frozenset[AgentState]] = {
    AgentState.PLAN: frozenset(
        {AgentState.ACT, AgentState.DONE, AgentState.FAILED}
    ),
    AgentState.ACT: frozenset({AgentState.OBSERVE, AgentState.FAILED}),
    AgentState.OBSERVE: frozenset({AgentState.REFLECT}),
    AgentState.REFLECT: frozenset(
        {AgentState.PLAN, AgentState.DONE, AgentState.FAILED}
    ),
    AgentState.DONE: frozenset(),
    AgentState.FAILED: frozenset(),
}

# 终态集合
TERMINAL_STATES: frozenset[AgentState] = frozenset(
    {AgentState.DONE, AgentState.FAILED}
)


def can_transition(source: AgentState, target: AgentState) -> bool:
    """判断状态转移是否合法。

    Args:
        source: 源状态。
        target: 目标状态。

    Returns:
        True 表示合法转移。
    """
    return target in TRANSITIONS.get(source, frozenset())


def validate_transition(source: AgentState, target: AgentState) -> None:
    """校验状态转移合法性，非法转移抛 ValueError。

    用于在 Loop 内部断言状态机不被破坏（T4 独立控制）。

    Args:
        source: 源状态。
        target: 目标状态。

    Raises:
        ValueError: 当转移不合法时。
    """
    if not can_transition(source, target):
        raise ValueError(
            f"非法状态转移：{source.value} -> {target.value}。"
            f"合法目标：{[s.value for s in TRANSITIONS.get(source, frozenset())]}"
        )


def is_terminal(state: AgentState) -> bool:
    """判断是否为终态。

    Args:
        state: 待判断的状态。

    Returns:
        True 表示终态（DONE / FAILED）。
    """
    return state in TERMINAL_STATES
