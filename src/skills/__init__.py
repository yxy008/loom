"""Skills 技能系统模块。

对应 spec Task 9.2：定义 Skills 格式与加载机制（按任务渐进式披露）。

Skills 是可撰写、可发现、按任务加载的过程知识：
- SkillsLoader: 从文件系统加载技能，按任务上下文渐进式披露
- Skill: 技能数据结构，含 name / description / content / tags / when_to_use
- 技能文件格式: Markdown + YAML frontmatter

设计依据：
- 渐进式披露：不一次性加载所有技能到上下文，按任务匹配选择相关技能
- 可撰写可发现：技能以 Markdown 文件存储，便于人工撰写与版本管理
- 与 PromptBuilder 集成：选中的技能注入系统提示的"记忆简报"段
"""

from src.skills.loader import SkillsLoader
from src.skills.types import Skill, SkillFormatError

__all__ = [
    "Skill",
    "SkillFormatError",
    "SkillsLoader",
]
