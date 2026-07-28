"""Task 工具：让模型能委派子任务给独立子代理。

把 SubAgent 能力接入 AgentLoop 的工具调用回路。模型通过 task 工具
把复杂任务分解为子任务，委派给独立子代理执行，结果返回主对话。

设计依据：
- 抽取靠模型，治理靠代码：模型决定何时委派、委派什么，参数校验由代码执行
- 风险等级 REVERSIBLE：子代理在独立上下文中执行，结果可被主对话丢弃重试
- 简化实现：子代理用 ModelClient 做一次单轮调用，不依赖完整 SubAgent 框架
- 独立上下文：子代理的输入输出不进入主对话观察历史，仅返回最终结果
- 可取消：用 asyncio.create_task 包装模型调用，支持外部取消
"""

from __future__ import annotations

import asyncio
from typing import Any

from src.model.client import ModelClient
from src.model.types import ModelRequest
from src.tools.base import (
    ParameterValidationError,
    RiskLevel,
    ToolBase,
    ToolResult,
)


# 子代理类型枚举（当前仅 general，预留扩展点）
_VALID_SUBAGENT_TYPES: frozenset[str] = frozenset({"general"})


class TaskTool(ToolBase):
    """Task 工具：让模型能委派子任务给独立子代理。

    风险等级：REVERSIBLE（子代理在独立上下文中执行，结果可被主对话丢弃重试）。

    参数：
    - description: 子任务描述（必填，简短说明委派什么）
    - prompt: 给子代理的详细指令（必填，含完整任务要求）
    - subagent_type: 子代理类型（可选，默认 "general"）
    """

    name = "task"
    description = (
        "委派子任务给独立子代理执行。子代理有自己的上下文窗口，"
        "结果返回主对话。适用于需要多步骤的搜索、分析任务。"
    )
    parameters_schema = {
        "description": {
            "type": "string",
            "description": "子任务描述（如'搜索所有处理认证的文件'）",
            "required": True,
        },
        "prompt": {
            "type": "string",
            "description": "给子代理的详细指令，含完整任务要求",
            "required": True,
        },
        "subagent_type": {
            "type": "string",
            "description": "子代理类型，目前仅支持 general",
            "required": False,
            "enum": ["general"],
        },
    }
    risk_level = RiskLevel.REVERSIBLE

    def __init__(self, model_client: ModelClient | None = None) -> None:
        """初始化工具。

        Args:
            model_client: 模型调用客户端。None 时 execute 会返回失败结果，
                便于在未配置模型的场景下安全降级。
        """
        self._model_client = model_client

    def validate_args(self, args: dict[str, Any]) -> None:
        """校验参数合法性。

        在基类 type / required 校验之上，追加对 subagent_type 取值的校验，
        并确保 description / prompt 非空字符串。

        Args:
            args: 待校验的参数 dict。

        Raises:
            ParameterValidationError: 参数不合法时。
        """
        super().validate_args(args)

        description = str(args.get("description", "")).strip()
        if not description:
            raise ParameterValidationError("参数 'description' 不能为空字符串")

        prompt = str(args.get("prompt", "")).strip()
        if not prompt:
            raise ParameterValidationError("参数 'prompt' 不能为空字符串")

        subagent_type = args.get("subagent_type")
        if subagent_type is not None:
            subagent_type_str = str(subagent_type).strip()
            if subagent_type_str not in _VALID_SUBAGENT_TYPES:
                raise ParameterValidationError(
                    f"参数 'subagent_type' 必须为 "
                    f"{sorted(_VALID_SUBAGENT_TYPES)} 之一，"
                    f"得到 {subagent_type_str!r}"
                )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """委派子任务给子代理执行。

        简化实现：用 ModelClient 做一次单轮调用。
        子代理输入 = prompt + 简短角色说明；输出 = 模型的回答。
        用 asyncio.create_task 包装模型调用，支持外部取消。

        Args:
            args: 含 description / prompt / subagent_type 的参数 dict
                （已通过 validate_args 校验）。

        Returns:
            ToolResult，成功时 output 为子代理的回答；
            模型未注入或调用失败时返回 failure_result。
        """
        if self._model_client is None:
            return ToolResult.failure_result(
                "TaskTool 未注入 ModelClient，无法委派子任务",
                exit_code=1,
                retry_kind="deterministic",
            )

        description = str(args.get("description", "")).strip()
        prompt = str(args.get("prompt", "")).strip()
        subagent_type = str(args.get("subagent_type", "general") or "general")

        # 组装子代理的系统指令：明确其作为独立子代理的角色
        instructions = [
            "你是一个被主代理委派的独立子代理，在独立上下文中执行子任务。",
            "请专注完成给定的子任务，直接给出结果，不要追问或要求更多上下文。",
            "结果应简洁明了，便于主对话直接使用。",
        ]

        # 组装子代理的输入：包含子任务描述与详细指令
        user_input = (
            f"【子任务描述】\n{description}\n\n"
            f"【详细指令】\n{prompt}"
        )

        request = ModelRequest(
            input=user_input,
            instructions=instructions,
            # 子代理不使用结构化输出，让模型自由返回文本
            output_schema=None,
            # 子代理不注入工具，保持单轮调用
            tools=[],
            model_role="primary",
        )

        # 用 asyncio.create_task 包装模型调用，支持外部取消
        try:
            model_task = asyncio.create_task(self._model_client.request(request))
            response = await model_task
        except asyncio.CancelledError:
            return ToolResult.failure_result(
                "子代理任务被取消",
                exit_code=1,
                description=description,
                subagent_type=subagent_type,
                retry_kind="deterministic",
            )

        if not response.is_valid:
            return ToolResult.failure_result(
                f"子代理模型调用失败：{response.error or '返回结构无效'}",
                exit_code=1,
                description=description,
                subagent_type=subagent_type,
                retry_kind="deterministic",
            )

        # 把模型返回内容转为字符串输出
        output_text = self._content_to_text(response.content)
        if not output_text:
            return ToolResult.failure_result(
                "子代理返回空结果",
                exit_code=1,
                description=description,
                subagent_type=subagent_type,
                retry_kind="deterministic",
            )

        return ToolResult.success_result(
            output_text,
            description=description,
            subagent_type=subagent_type,
        )

    @staticmethod
    def _content_to_text(content: Any) -> str:
        """把模型返回内容转为字符串。

        模型返回可能是 str / dict / list 等多种类型，统一转为可读字符串。

        Args:
            content: 模型返回内容。

        Returns:
            字符串形式的输出，无法识别时返回空字符串。
        """
        if content is None:
            return ""
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, (dict, list)):
            # 尝试提取常见字段，否则用 str 兜底
            import json

            try:
                return json.dumps(content, ensure_ascii=False, indent=2)
            except (TypeError, ValueError):
                return str(content)
        return str(content).strip()
