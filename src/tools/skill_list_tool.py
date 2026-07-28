"""SkillList 工具：列出所有已加载的 Skills。

让模型能查看当前可用 Skills 及其描述，便于决定何时调用哪个 skill。

设计依据：
- 风险等级 READONLY：仅返回 skill 列表，不改变任何状态
- 与 SkillsLoader 集成：复用 loader 的 list_skills 方法
- 输出格式简洁：每行一个 skill，含 name / description / when_to_use
"""

from __future__ import annotations

from typing import Any

from src.skills.loader import SkillsLoader
from src.tools.base import RiskLevel, ToolBase, ToolResult


class SkillListTool(ToolBase):
    """SkillList 工具：列出所有已加载的 Skills 及其描述。

    风险等级：READONLY。

    参数：无（直接返回 SkillsLoader 中所有已注册 skills）。
    """

    name = "skill_list"
    description = (
        "列出所有可用的 Skills 及其描述。"
        "调用此工具查看当前已加载的领域专家知识模块。"
    )
    parameters_schema: dict[str, dict[str, Any]] = {}
    risk_level = RiskLevel.READONLY

    def __init__(self, loader: SkillsLoader | None = None) -> None:
        """初始化工具。

        Args:
            loader: Skills 加载器实例。None 时使用内部新建的空 loader，
                此时返回空列表。
        """
        self._loader = loader if loader is not None else SkillsLoader()

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """返回所有已加载 skills 的列表。

        Args:
            args: 无参数（保留以匹配 ToolBase 接口）。

        Returns:
            ToolResult，output 为 skills 列表文本，含 name / description / when_to_use。
        """
        skills = self._loader.list_skills()
        if not skills:
            return ToolResult.success_result(
                "当前没有已加载的 Skills。",
                skill_count=0,
            )

        lines: list[str] = [f"已加载 {len(skills)} 个 Skills："]
        for index, skill in enumerate(skills, start=1):
            desc = skill.description or "(无描述)"
            when = skill.when_to_use or "(未指定)"
            lines.append(
                f"  {index}. [{skill.name}] {desc}\n"
                f"     使用场景: {when}"
            )

        return ToolResult.success_result(
            "\n".join(lines),
            skill_count=len(skills),
            skill_names=self._loader.list_names(),
        )
