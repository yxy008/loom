"""AskUser 工具：让模型在执行过程中向用户提问。

把"主动询问用户"能力接入 AgentLoop 的工具调用回路。模型遇到歧义、
需要澄清或需要用户做决策时，调用此工具向用户提问并等待回答。

设计依据：
- 抽取靠模型，治理靠代码：模型决定何时提问、问什么，参数校验由代码执行
- 风险等级 READONLY：仅向用户展示问题并读取输入，不改变外部环境
- 非阻塞：input_callback 是同步调用，用 asyncio.to_thread 包装避免阻塞事件循环
- 非交互降级：未注入 input_callback 时返回失败结果，便于在非交互场景安全降级
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from src.tools.base import (
    ParameterValidationError,
    RiskLevel,
    ToolBase,
    ToolResult,
)


# input_callback 类型：接受提示字符串，返回用户输入字符串
InputCallback = Callable[[str], str]


class AskUserTool(ToolBase):
    """AskUser 工具：让模型向用户提问。

    风险等级：READONLY（仅向用户展示问题并读取输入，不改变外部环境）。

    参数：
    - question: 要问用户的问题（必填）
    - options: 可选列表，提供则用户从选项中选择
    - context: 可选，为什么需要问这个问题的背景说明
    """

    name = "ask_user"
    description = (
        "向用户提问以获取澄清、确认或决策。"
        "当任务有歧义或需要用户选择时使用。"
    )
    parameters_schema = {
        "question": {
            "type": "string",
            "description": "要问用户的问题",
            "required": True,
        },
        "options": {
            "type": "array",
            "description": "可选选项列表，提供则用户从选项中选择",
            "required": False,
        },
        "context": {
            "type": "string",
            "description": "为什么需要问这个问题的背景说明",
            "required": False,
        },
    }
    risk_level = RiskLevel.READONLY

    def __init__(self, input_callback: InputCallback | None = None) -> None:
        """初始化工具。

        Args:
            input_callback: 输入回调，接受提示字符串，返回用户输入字符串。
                None 时表示非交互模式，execute 会返回失败结果。
                默认 None，便于在非交互场景（如服务器模式）安全降级。
        """
        self._input_callback = input_callback

    def validate_args(self, args: dict[str, Any]) -> None:
        """校验参数合法性。

        在基类 type / required 校验之上，追加对 options 数组每项的校验，
        并确保 question 非空字符串。

        Args:
            args: 待校验的参数 dict。

        Raises:
            ParameterValidationError: 参数不合法时。
        """
        super().validate_args(args)

        question = str(args.get("question", "")).strip()
        if not question:
            raise ParameterValidationError("参数 'question' 不能为空字符串")

        options = args.get("options")
        if options is not None:
            if not isinstance(options, list):
                raise ParameterValidationError("参数 'options' 必须为数组")
            for index, item in enumerate(options):
                if not isinstance(item, str):
                    raise ParameterValidationError(
                        f"选项第 {index + 1} 项必须为字符串，"
                        f"得到 {type(item).__name__}"
                    )
                if not item.strip():
                    raise ParameterValidationError(
                        f"选项第 {index + 1} 项不能为空字符串"
                    )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """向用户提问并等待回答。

        通过注入的 input_callback 展示问题和选项，等待用户输入。
        input_callback 是同步调用，用 asyncio.to_thread 包装避免阻塞事件循环。
        如果没有 input_callback（非交互模式），返回失败结果。

        Args:
            args: 含 question / options / context 的参数 dict
                （已通过 validate_args 校验）。

        Returns:
            ToolResult，成功时 output 为用户的回答；
            未注入 input_callback 或用户输入为空时返回 failure_result。
        """
        if self._input_callback is None:
            return ToolResult.failure_result(
                "当前为非交互模式，无法向用户提问",
                exit_code=1,
                retry_kind="deterministic",
            )

        question = str(args.get("question", "")).strip()
        options = args.get("options")
        context = args.get("context")

        # 组装展示给用户的提示文本
        prompt = self._format_prompt(question, options, context)

        # 用 asyncio.to_thread 包装同步调用，避免阻塞事件循环
        try:
            user_input = await asyncio.to_thread(self._input_callback, prompt)
        except (EOFError, KeyboardInterrupt):
            return ToolResult.failure_result(
                "用户中断了输入",
                exit_code=1,
                question=question,
                retry_kind="deterministic",
            )
        except Exception as error:  # noqa: BLE001
            return ToolResult.failure_result(
                f"读取用户输入失败：{type(error).__name__}: {error}",
                exit_code=1,
                question=question,
                retry_kind="deterministic",
            )

        if user_input is None:
            return ToolResult.failure_result(
                "用户输入为 None",
                exit_code=1,
                question=question,
                retry_kind="deterministic",
            )

        answer = str(user_input).strip()
        if not answer:
            return ToolResult.failure_result(
                "用户未提供回答（输入为空）",
                exit_code=1,
                question=question,
                retry_kind="deterministic",
            )

        return ToolResult.success_result(
            answer,
            question=question,
            has_options=options is not None,
        )

    @staticmethod
    def _format_prompt(
        question: str,
        options: Any,
        context: Any,
    ) -> str:
        """组装展示给用户的提示文本。

        Args:
            question: 问题文本。
            options: 选项列表（可能为 None）。
            context: 背景说明（可能为 None 或非字符串）。

        Returns:
            组装好的提示文本。
        """
        parts: list[str] = []

        if isinstance(context, str) and context.strip():
            parts.append(f"【背景】{context.strip()}")
            parts.append("")

        parts.append(f"【问题】{question}")

        if isinstance(options, list) and options:
            parts.append("")
            parts.append("【选项】")
            for index, option in enumerate(options, start=1):
                parts.append(f"  {index}. {option}")
            parts.append("")
            parts.append("请输入选项编号或直接输入你的回答：")
        else:
            parts.append("")
            parts.append("请输入你的回答：")

        return "\n".join(parts)
