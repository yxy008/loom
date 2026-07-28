"""Skill 调用工具：让模型能调用已加载的 Skills。

把 SkillsLoader 接入 AgentLoop 的工具调用回路。模型通过 skill 工具
按名获取已注册 Skill 的内容（领域专家知识），用于在执行任务时参考。

设计依据：
- 抽取靠模型：模型自动决定何时调用 skill 以及调用哪个 skill
- 治理靠代码：skill 是否存在、参数是否合法由代码校验
- 风险等级 READONLY：skill 仅返回知识内容，不改变外部环境
- 与 SkillsLoader 集成：从注入的 loader 获取 skill，未找到时返回失败
"""

from __future__ import annotations

from typing import Any

from src.skills.loader import SkillsLoader
from src.tools.base import RiskLevel, ToolBase, ToolResult


class SkillTool(ToolBase):
    """Skill 调用工具：让模型能调用已加载的 Skills。

    风险等级：READONLY。

    参数：
    - name: Skill 名称（必填）
    - args: 传递给 skill 的参数描述（可选，字符串）
    """

    name = "skill"
    description = (
        "调用已注册的 Skill（领域专家知识）。"
        "用 skill_list 查看可用 Skills。"
        "Skill 是可撰写的过程知识模块，模型自动决定何时调用。"
    )
    parameters_schema = {
        "name": {
            "type": "string",
            "description": "Skill 名称（来自 skill_list 的输出）",
            "required": True,
        },
        "args": {
            "type": "string",
            "description": "传递给 skill 的参数描述（可选）",
            "required": False,
        },
    }
    risk_level = RiskLevel.READONLY

    def __init__(self, loader: SkillsLoader | None = None) -> None:
        """初始化工具。

        Args:
            loader: Skills 加载器实例。None 时使用内部新建的空 loader，
                此时所有 skill 调用都会返回未找到。
        """
        self._loader = loader if loader is not None else SkillsLoader()

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """调用指定 skill，返回其内容。

        Args:
            args: 含 name / args 的参数 dict（已通过 validate_args 校验）。

        Returns:
            ToolResult，成功时 output 为 skill 的可注入文本段；
            skill 不存在时返回 failure_result。
        """
        skill_name = str(args.get("name", "")).strip()
        if not skill_name:
            return ToolResult.failure_result(
                "参数 'name' 不能为空",
                exit_code=1,
                retry_kind="deterministic",
            )

        skill = self._loader.get_skill(skill_name)
        if skill is None:
            available = self._loader.list_names()
            hint = ", ".join(available) if available else "（无已加载 skill）"
            return ToolResult.failure_result(
                f"未找到 skill: {skill_name}。可用 skill: {hint}",
                exit_code=1,
                skill_name=skill_name,
                retry_kind="deterministic",
            )

        # 把 skill 内容作为知识返回给模型
        content = skill.to_prompt_section()
        extra_args = args.get("args", "")
        if isinstance(extra_args, str) and extra_args:
            content = f"调用参数：{extra_args}\n\n{content}"

        return ToolResult.success_result(
            content,
            skill_name=skill.name,
            skill_version=skill.version,
            skill_source=skill.source_path,
        )
