"""任务完成/放弃工具：让模型通过 native function calling 声明完成或放弃。

设计依据：
- tool_choice="auto" 时模型可以不调用工具、返回文本，但也可以调用
  finish_task/give_up 工具来明确声明任务状态
- 这两种工具被 decider 的 _parse_action 拦截，转成 stop/fail Action，
  不会真正执行工具逻辑
- 工具存在的主要目的是让模型在 native function calling 模式下有明确的
  "完成"和"放弃"出口，而不是被迫在 content 中写 JSON 文本
"""

from __future__ import annotations

from typing import Any

from src.tools.base import RiskLevel, ToolBase, ToolResult


class FinishTaskTool(ToolBase):
    """声明任务完成工具。

    模型调用此工具表示任务已完成，系统会转成 stop Action，
    然后由 AgentLoop 的验收机制核对是否真正完成。
    """

    name = "finish_task"
    description = (
        "声明任务已完成。调用此工具后，系统会核实验收标准是否全部通过。"
        "只有当你确信所有验收标准都已满足时才调用。"
        "如果还有未完成的工作，请继续调用其他工具而非声明完成。"
    )
    parameters_schema: dict[str, dict[str, Any]] = {
        "summary": {
            "type": "string",
            "description": "完成的任务摘要，简述你做了什么",
            "required": False,
        },
    }
    risk_level = RiskLevel.READONLY

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """执行声明完成。

        实际上不会被真正执行——decider 的 _parse_action 会拦截
        finish_task 调用并转成 stop Action。此方法仅为满足 ToolBase 接口。
        """
        summary = args.get("summary", "")
        return ToolResult.success_result(
            f"任务完成声明：{summary}" if summary else "任务完成声明",
        )


class GiveUpTool(ToolBase):
    """声明无法完成任务工具。

    模型调用此工具表示任务无法完成，系统会转成 fail Action。
    """

    name = "give_up"
    description = (
        "声明任务无法完成。当你尝试了所有可行方案仍然无法达成目标时调用。"
        "调用前请在 reason 中说明无法完成的原因。"
    )
    parameters_schema: dict[str, dict[str, Any]] = {
        "reason": {
            "type": "string",
            "description": "无法完成的原因",
            "required": True,
        },
    }
    risk_level = RiskLevel.READONLY

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """执行声明放弃。

        实际上不会被真正执行——decider 的 _parse_action 会拦截
        give_up 调用并转成 fail Action。此方法仅为满足 ToolBase 接口。
        """
        reason = args.get("reason", "")
        return ToolResult.success_result(
            f"任务放弃：{reason}" if reason else "任务放弃",
        )
