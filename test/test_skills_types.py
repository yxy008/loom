"""Skills 数据结构测试用例。

覆盖 src/skills/types.py 的主要功能：
- Skill 默认值与自定义值
- Skill.to_prompt_section 格式
- Skill.match_score 关键词匹配（name/tags/description/when_to_use/content）
- SkillFormatError 异常
"""

from __future__ import annotations

import pytest

from src.skills.types import Skill, SkillFormatError


# ============================================================
# Skill 默认值测试
# ============================================================


def test_skill_defaults() -> None:
    """Skill 默认值应为空字符串与空列表。"""
    skill = Skill(name="test-skill")
    assert skill.name == "test-skill"
    assert skill.description == ""
    assert skill.content == ""
    assert skill.tags == []
    assert skill.when_to_use == ""
    assert skill.version == "1.0"
    assert skill.source_path == ""


def test_skill_custom_values() -> None:
    """Skill 应支持自定义所有字段。"""
    skill = Skill(
        name="rest-api-design",
        description="REST API 设计指南",
        content="## 设计原则\n保持接口简洁",
        tags=["api", "rest", "design"],
        when_to_use="设计 REST API 接口时",
        version="2.0",
        source_path="/skills/api.md",
    )
    assert skill.name == "rest-api-design"
    assert skill.description == "REST API 设计指南"
    assert "设计原则" in skill.content
    assert "api" in skill.tags
    assert skill.when_to_use == "设计 REST API 接口时"
    assert skill.version == "2.0"
    assert skill.source_path == "/skills/api.md"


# ============================================================
# Skill.to_prompt_section 测试
# ============================================================


def test_to_prompt_section_full() -> None:
    """to_prompt_section 应包含 name / description / when_to_use / content。"""
    skill = Skill(
        name="git-workflow",
        description="Git 工作流指南",
        content="使用 conventional commits",
        when_to_use="提交代码时",
    )
    section = skill.to_prompt_section()

    assert "## 技能: git-workflow" in section
    assert "Git 工作流指南" in section
    assert "使用场景: 提交代码时" in section
    assert "使用 conventional commits" in section


def test_to_prompt_section_only_name() -> None:
    """只有 name 时 to_prompt_section 应只输出标题。"""
    skill = Skill(name="empty-skill")
    section = skill.to_prompt_section()

    assert section == "## 技能: empty-skill"


def test_to_prompt_section_no_content() -> None:
    """无 content 时不应输出空行。"""
    skill = Skill(
        name="brief-skill",
        description="简短技能",
        when_to_use="特定场景",
    )
    section = skill.to_prompt_section()

    assert "## 技能: brief-skill" in section
    assert "简短技能" in section
    assert "使用场景: 特定场景" in section
    # 无 content 时不应有空行
    assert section.endswith("特定场景")


# ============================================================
# Skill.match_score 测试
# ============================================================


def test_match_score_empty_keywords() -> None:
    """空关键词列表应返回 0 分。"""
    skill = Skill(name="test")
    assert skill.match_score([]) == 0


def test_match_score_name_hit() -> None:
    """name 命中应 +3 分。"""
    skill = Skill(name="rest-api")
    score = skill.match_score(["rest", "api"])
    # "rest" 在 name 中 +3, "api" 在 name 中 +3
    assert score == 6


def test_match_score_description_hit() -> None:
    """description 命中应 +2 分。"""
    skill = Skill(name="skill", description="rest api design")
    score = skill.match_score(["rest"])
    assert score == 2


def test_match_score_tags_hit() -> None:
    """tags 命中应 +2 分。"""
    skill = Skill(name="skill", tags=["rest", "api"])
    score = skill.match_score(["rest"])
    assert score == 2


def test_match_score_when_to_use_hit() -> None:
    """when_to_use 命中应 +1 分。"""
    skill = Skill(name="skill", when_to_use="when building rest api")
    score = skill.match_score(["rest"])
    assert score == 1


def test_match_score_content_hit() -> None:
    """content 命中应 +1 分。"""
    skill = Skill(name="skill", content="use rest api for backend")
    score = skill.match_score(["rest"])
    assert score == 1


def test_match_score_multiple_fields_accumulate() -> None:
    """多字段命中应累加分数。"""
    skill = Skill(
        name="rest-api",
        description="rest api guide",
        tags=["rest", "api"],
        when_to_use="when building rest api",
        content="rest api best practices",
    )
    # "rest" 命中: name(+3) + desc(+2) + tags(+2) + when(+1) + content(+1) = 9
    score = skill.match_score(["rest"])
    assert score == 9


def test_match_score_no_match() -> None:
    """无匹配应返回 0 分。"""
    skill = Skill(name="python-guide", tags=["python"])
    score = skill.match_score(["java", "rust"])
    assert score == 0


def test_match_score_case_insensitive() -> None:
    """匹配应大小写不敏感。"""
    skill = Skill(name="REST-API")
    # 关键词已小写化
    score = skill.match_score(["rest"])
    assert score == 3


# ============================================================
# SkillFormatError 测试
# ============================================================


def test_skill_format_error_is_exception() -> None:
    """SkillFormatError 应是 Exception 子类。"""
    error = SkillFormatError("格式错误")
    assert isinstance(error, Exception)
    assert "格式错误" in str(error)


def test_skill_format_error_can_be_raised() -> None:
    """SkillFormatError 应可被 raise 与捕获。"""
    with pytest.raises(SkillFormatError, match="缺少 name"):
        raise SkillFormatError("技能缺少 name 字段")
