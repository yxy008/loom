"""Native function calling 适配器：统一 OpenAI / Anthropic tool_call 格式。

把不同 provider 的原生 tool_call 转成 decider 已能消费的 dict 格式，
使 decider 的 _parse_action 无需感知 provider 差异。

设计依据：
- 抽取靠模型，治理靠代码：provider 负责调用 SDK 与格式适配，
  decider 只消费统一的 dict 结构
- 输出含 kind + reason 字段，确保通过 ModelClient._validate_result
  （output_schema 要求的顶层字段都存在）
- 不改变 ToolResult / Observation / Action 数据结构，纯函数适配
"""

from __future__ import annotations

from typing import Any


def tool_call_to_action_dict(
    tool_name: str, args: dict[str, Any]
) -> dict[str, Any]:
    """把 native tool_call 适配成 decider 可消费的 dict。

    Args:
        tool_name: 工具名称（来自 OpenAI function.name / Anthropic tool_use.name）。
        args: 工具参数 dict（来自 OpenAI function.arguments 解析 /
            Anthropic tool_use.input）。

    Returns:
        含 kind / tool_name / args / reason 的 dict，格式与 decider 的
        _parse_action 期望一致，可通过 ModelClient._validate_result 校验。
        - kind="tool_call"：标识工具调用行动
        - reason=""：占位空串，保持 output_schema 顶层字段完整
    """
    return {
        "kind": "tool_call",
        "tool_name": tool_name,
        "args": args,
        "reason": "",
    }


def tool_calls_to_action_dict(
    calls: list[tuple[str, dict[str, Any]]],
) -> dict[str, Any]:
    """把多个 native tool_call 适配成含 tool_calls 列表的 dict。

    用于并行工具调用场景：模型一轮返回多个 tool_call 时，provider 收集
    所有调用后用此函数生成含 tool_calls 列表的 dict，decider 的
    _parse_action 据此构造带 tool_calls 字段的 Action。

    Args:
        calls: 工具调用列表，每项为 (tool_name, args) 元组。
            至少包含一个元素。

    Returns:
        含 kind / tool_name / tool_calls / reason 的 dict：
        - kind="tool_call"：标识工具调用行动
        - tool_name：取第一个调用的工具名（保持向后兼容字段）
        - tool_calls：list[dict]，每项 {"tool_name":..., "args":...}
        - reason=""：占位空串，保持 output_schema 顶层字段完整
    """
    return {
        "kind": "tool_call",
        "tool_name": calls[0][0] if calls else "",
        "tool_calls": [
            {"tool_name": name, "args": args} for name, args in calls
        ],
        "reason": "",
    }
