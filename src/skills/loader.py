"""Skills 加载器。

对应 spec SubTask 9.2：按任务渐进式披露的加载机制。

SkillsLoader 从文件系统加载技能（Markdown + YAML frontmatter），
并提供按任务上下文选择相关技能的方法。

设计依据：
- 渐进式披露：不一次性加载所有技能到上下文，按任务匹配选择
- 关键词匹配：从任务文本提取关键词，与技能 tags/name/description 匹配
- 上限控制：select_skills 限制返回数量，避免上下文膨胀
- 与 PromptBuilder 集成：选中的技能可注入系统提示的"记忆简报"段

技能文件格式见 src/skills/types.py 的 Skill 文档。
"""

from __future__ import annotations

import os
import re
from typing import Any

from src.skills.types import Skill, SkillFormatError


# YAML frontmatter 正则（--- 包围的块）
_FRONTMATTER_PATTERN = re.compile(
    r"^---\s*\n(.*?)\n---\s*\n?(.*)$",
    re.DOTALL,
)


class SkillsLoader:
    """技能加载器。

    从文件系统加载技能，并按任务上下文渐进式披露相关技能。

    设计原则：
    - 懒加载：load_from_dir 扫描目录但只解析 frontmatter
    - 渐进式披露：select_skills 按关键词匹配返回最相关的 N 个技能
    - 格式校验：缺少 name 字段的文件抛 SkillFormatError
    - 幂等性：重复加载同名技能会覆盖旧版本

    使用示例：
        loader = SkillsLoader()
        loader.load_from_dir("/path/to/skills")
        selected = loader.select_skills("实现一个 REST API 接口", max_skills=3)
        for skill in selected:
            prompt_builder.add_skill(skill.to_prompt_section())
    """

    def __init__(self) -> None:
        """初始化空加载器。"""
        self._skills: dict[str, Skill] = {}

    # ------------------------------------------------------------
    # 加载方法
    # ------------------------------------------------------------

    def load_from_file(self, file_path: str) -> Skill:
        """从单个文件加载技能。

        Args:
            file_path: 技能文件路径（Markdown + YAML frontmatter）。

        Returns:
            加载的 Skill 对象。

        Raises:
            SkillFormatError: 文件格式错误或缺少必要字段时。
            FileNotFoundError: 文件不存在时。
        """
        if not os.path.isfile(file_path):
            raise FileNotFoundError(f"技能文件不存在: {file_path}")

        with open(file_path, "r", encoding="utf-8") as file:
            raw_content = file.read()

        skill = self._parse_skill(raw_content, file_path)
        self._skills[skill.name] = skill
        return skill

    def load_from_dir(
        self, dir_path: str, *, recursive: bool = True
    ) -> list[Skill]:
        """从目录加载所有技能文件。

        扫描目录下的 .md 文件，解析为 Skill 对象。
        解析失败的文件跳过（不抛异常，便于容错）。

        Args:
            dir_path: 技能目录路径。
            recursive: 是否递归扫描子目录。

        Returns:
            加载的 Skill 对象列表。

        Raises:
            FileNotFoundError: 目录不存在时。
        """
        if not os.path.isdir(dir_path):
            raise FileNotFoundError(f"技能目录不存在: {dir_path}")

        loaded: list[Skill] = []
        for root, _dirs, files in os.walk(dir_path):
            for filename in files:
                if not filename.endswith(".md"):
                    continue
                file_path = os.path.join(root, filename)
                try:
                    skill = self.load_from_file(file_path)
                    loaded.append(skill)
                except SkillFormatError:
                    # 格式错误的文件跳过
                    continue
            if not recursive:
                break
        return loaded

    def load_from_dict(self, data: dict[str, Any]) -> Skill:
        """从字典直接构造技能（用于测试或动态加载）。

        Args:
            data: 含 name / description / content / tags / when_to_use 的字典。

        Returns:
            Skill 对象。

        Raises:
            SkillFormatError: 缺少 name 字段时。
        """
        name = data.get("name", "")
        if not name:
            raise SkillFormatError("技能缺少 name 字段")
        skill = Skill(
            name=name,
            description=data.get("description", ""),
            content=data.get("content", ""),
            tags=list(data.get("tags", [])),
            when_to_use=data.get("when_to_use", ""),
            version=data.get("version", "1.0"),
            source_path=data.get("source_path", ""),
        )
        self._skills[skill.name] = skill
        return skill

    # ------------------------------------------------------------
    # 查询方法
    # ------------------------------------------------------------

    def get_skill(self, name: str) -> Skill | None:
        """获取单个技能。

        Args:
            name: 技能名。

        Returns:
            Skill 对象，不存在时返回 None。
        """
        return self._skills.get(name)

    def list_skills(self) -> list[Skill]:
        """列出所有已加载技能。

        Returns:
            Skill 对象列表。
        """
        return list(self._skills.values())

    def list_names(self) -> list[str]:
        """列出所有已加载技能名。

        Returns:
            技能名列表。
        """
        return list(self._skills.keys())

    def __len__(self) -> int:
        """返回已加载技能数量。"""
        return len(self._skills)

    def __contains__(self, name: object) -> bool:
        """判断技能是否已加载。"""
        return name in self._skills

    # ------------------------------------------------------------
    # 渐进式披露：按任务选择技能
    # ------------------------------------------------------------

    def select_skills(
        self,
        task_text: str,
        *,
        max_skills: int = 5,
        min_score: int = 1,
    ) -> list[Skill]:
        """按任务文本选择相关技能（渐进式披露）。

        从任务文本提取关键词，与所有技能计算匹配分数，
        返回分数最高的 N 个技能。

        设计依据：
        - 渐进式披露：不一次性加载所有技能，按相关性选择
        - 上限控制：max_skills 限制返回数量，避免上下文膨胀
        - 最低分数：min_score 过滤无关技能

        Args:
            task_text: 任务文本（用户输入或任务契约的 intent）。
            max_skills: 最多返回的技能数量。
            min_score: 最低匹配分数，低于此分数的技能不返回。

        Returns:
            按匹配分数降序排列的 Skill 列表。
        """
        keywords = self._extract_keywords(task_text)
        if not keywords:
            return []

        scored: list[tuple[int, Skill]] = []
        for skill in self._skills.values():
            score = skill.match_score(keywords)
            if score >= min_score:
                scored.append((score, skill))

        # 按分数降序，分数相同按名字排序（稳定排序）
        scored.sort(key=lambda item: (-item[0], item[1].name))
        return [skill for _score, skill in scored[:max_skills]]

    def select_by_tags(self, tags: list[str]) -> list[Skill]:
        """按标签选择技能。

        Args:
            tags: 标签列表（已小写化或原样均可）。

        Returns:
            含任意匹配标签的 Skill 列表。
        """
        if not tags:
            return []
        tags_lower = {tag.lower() for tag in tags}
        result: list[Skill] = []
        for skill in self._skills.values():
            skill_tags_lower = {tag.lower() for tag in skill.tags}
            if skill_tags_lower & tags_lower:
                result.append(skill)
        return result

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    @staticmethod
    def _parse_skill(raw_content: str, source_path: str) -> Skill:
        """解析技能文件内容。

        Args:
            raw_content: 文件原始内容。
            source_path: 来源路径（用于错误信息）。

        Returns:
            Skill 对象。

        Raises:
            SkillFormatError: 格式错误或缺少必要字段时。
        """
        match = _FRONTMATTER_PATTERN.match(raw_content)
        if not match:
            raise SkillFormatError(
                f"技能文件缺少 YAML frontmatter: {source_path}"
            )

        frontmatter_text = match.group(1)
        body = match.group(2).strip()
        fields = SkillsLoader._parse_simple_yaml(frontmatter_text)

        name = fields.get("name", "")
        if not name:
            raise SkillFormatError(
                f"技能文件缺少 name 字段: {source_path}"
            )

        tags_raw = fields.get("tags", "")
        tags = SkillsLoader._parse_tags(tags_raw)

        return Skill(
            name=name,
            description=fields.get("description", ""),
            content=body,
            tags=tags,
            when_to_use=fields.get("when_to_use", ""),
            version=fields.get("version", "1.0"),
            source_path=source_path,
        )

    @staticmethod
    def _parse_simple_yaml(text: str) -> dict[str, str]:
        """解析简单的 YAML frontmatter（key: value 格式）。

        不依赖 PyYAML，支持简单的 key: value 与 key: [item1, item2] 格式。
        复杂 YAML 场景请使用 load_from_dict 直接构造。

        Args:
            text: frontmatter 文本。

        Returns:
            字段字典。
        """
        fields: dict[str, str] = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if ":" not in line:
                continue
            key, _, value = line.partition(":")
            fields[key.strip()] = value.strip()
        return fields

    @staticmethod
    def _parse_tags(raw: str) -> list[str]:
        """解析 tags 字段。

        支持格式：
        - "[tag1, tag2]"（YAML 列表）
        - "tag1, tag2"（逗号分隔）
        - "tag1 tag2"（空格分隔）

        Args:
            raw: tags 原始文本。

        Returns:
            标签列表。
        """
        if not raw:
            return []
        # 去除方括号
        cleaned = raw.strip().strip("[]").strip()
        if not cleaned:
            return []
        # 优先按逗号分隔
        if "," in cleaned:
            return [tag.strip() for tag in cleaned.split(",") if tag.strip()]
        # 退化为空格分隔
        return [tag.strip() for tag in cleaned.split() if tag.strip()]

    @staticmethod
    def _extract_keywords(text: str) -> list[str]:
        """从文本提取关键词。

        简单分词策略：
        - 英文：按空格/标点分词，过滤停用词与短词
        - 中文：按字符切分（2-gram），保留有意义的片段

        Args:
            text: 原始文本。

        Returns:
            关键词列表（已小写化）。
        """
        if not text:
            return []

        # 停用词（英文）
        stop_words = {
            "a", "an", "the", "is", "are", "was", "were", "be", "been",
            "being", "have", "has", "had", "do", "does", "did", "will",
            "would", "should", "could", "may", "might", "must", "can",
            "to", "of", "in", "on", "at", "by", "for", "with", "about",
            "as", "into", "through", "during", "and", "or", "but", "not",
            "no", "if", "then", "else", "when", "where", "why", "how",
            "all", "each", "every", "both", "few", "more", "most", "other",
            "some", "such", "only", "own", "same", "so", "than", "too",
            "very", "just", "i", "you", "he", "she", "it", "we", "they",
        }

        keywords: list[str] = []
        # 英文分词（按非字母数字字符分割）
        words = re.split(r"[^a-zA-Z0-9\u4e00-\u9fa5]+", text.lower())
        for word in words:
            if not word:
                continue
            if len(word) < 2:
                continue
            if word in stop_words:
                continue
            keywords.append(word)

        # 中文 2-gram（如果有中文字符）
        chinese_chars = re.findall(r"[\u4e00-\u9fa5]+", text)
        for segment in chinese_chars:
            if len(segment) >= 2:
                for i in range(len(segment) - 1):
                    keywords.append(segment[i : i + 2])

        return keywords
