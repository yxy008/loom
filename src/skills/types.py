"""Skills 数据结构。

对应 spec SubTask 9.2：定义 Skills 格式。

技能文件格式为 Markdown + YAML frontmatter：
```
---
name: skill-name
description: 技能描述
tags: [tag1, tag2]
when_to_use: 使用场景描述
version: "1.0"
---

技能内容（Markdown）...
```

设计依据：
- Skill 与 PromptBuilder 集成：content 可直接注入系统提示
- tags 用于按任务上下文匹配（渐进式披露）
- when_to_use 描述使用场景，供模型理解何时应用此技能
"""

from __future__ import annotations

from dataclasses import dataclass, field


class SkillFormatError(Exception):
    """技能格式错误。

    当技能文件缺少必要字段或格式不合法时抛出。
    """


@dataclass
class Skill:
    """技能数据结构。

    对应 spec "可撰写、可发现、按任务加载的过程知识"。

    属性说明：
    - name: 技能名（唯一标识）
    - description: 技能简短描述（一两句话）
    - content: 技能正文（Markdown，注入系统提示）
    - tags: 标签列表（用于按任务匹配）
    - when_to_use: 使用场景描述（供模型判断何时应用）
    - version: 技能版本
    - source_path: 来源文件路径（便于追溯）
    """

    name: str
    description: str = ""
    content: str = ""
    tags: list[str] = field(default_factory=list)
    when_to_use: str = ""
    version: str = "1.0"
    source_path: str = ""

    def to_prompt_section(self) -> str:
        """转换为可注入系统提示的文本段。

        格式：
            ## 技能: {name}
            {description}

            使用场景: {when_to_use}

            {content}

        Returns:
            可注入 PromptBuilder 的文本段。
        """
        parts: list[str] = [f"## 技能: {self.name}"]
        if self.description:
            parts.append(self.description)
        if self.when_to_use:
            parts.append(f"使用场景: {self.when_to_use}")
        if self.content:
            parts.append("")
            parts.append(self.content)
        return "\n".join(parts)

    def match_score(self, keywords: list[str]) -> int:
        """计算技能与关键词的匹配分数。

        匹配规则（累加）：
        - name 命中: +3
        - description 命中: +2
        - tags 命中: +2
        - when_to_use 命中: +1
        - content 命中: +1

        Args:
            keywords: 关键词列表（已小写化）。

        Returns:
            匹配分数，0 表示无匹配。
        """
        if not keywords:
            return 0
        score = 0
        name_lower = self.name.lower()
        desc_lower = self.description.lower()
        when_lower = self.when_to_use.lower()
        content_lower = self.content.lower()
        tags_lower = [tag.lower() for tag in self.tags]

        for keyword in keywords:
            if keyword in name_lower:
                score += 3
            if keyword in desc_lower:
                score += 2
            if any(keyword in tag for tag in tags_lower):
                score += 2
            if keyword in when_lower:
                score += 1
            if keyword in content_lower:
                score += 1
        return score
