"""Skills 加载器测试用例。

覆盖 src/skills/loader.py 的主要功能：
- SkillsLoader.load_from_dict 加载与校验
- SkillsLoader.load_from_file 文件解析（Markdown + YAML frontmatter）
- SkillsLoader.load_from_dir 目录扫描
- SkillsLoader.get_skill / list_skills / list_names 查询
- SkillsLoader.select_skills 渐进式披露（按分数排序、max_skills、min_score）
- SkillsLoader.select_by_tags 标签匹配
- 中文关键词匹配

使用 pytest 的 tmp_path fixture 创建临时技能文件。
"""

from __future__ import annotations

import pytest

from src.skills.loader import SkillsLoader
from src.skills.types import Skill, SkillFormatError


# ============================================================
# load_from_dict 测试
# ============================================================


def test_load_from_dict_basic() -> None:
    """应能从字典构造技能。"""
    loader = SkillsLoader()
    skill = loader.load_from_dict({
        "name": "rest-api",
        "description": "REST API 指南",
        "content": "## 内容",
        "tags": ["api", "rest"],
        "when_to_use": "设计 API 时",
    })

    assert skill.name == "rest-api"
    assert skill.description == "REST API 指南"
    assert skill.tags == ["api", "rest"]
    assert "rest-api" in loader


def test_load_from_dict_missing_name_raises() -> None:
    """缺少 name 字段应抛 SkillFormatError。"""
    loader = SkillsLoader()
    with pytest.raises(SkillFormatError, match="缺少 name"):
        loader.load_from_dict({"description": "无名字技能"})


def test_load_from_dict_overwrites_existing() -> None:
    """重复加载同名技能应覆盖旧版本。"""
    loader = SkillsLoader()
    loader.load_from_dict({"name": "skill", "description": "v1"})
    loader.load_from_dict({"name": "skill", "description": "v2"})

    skill = loader.get_skill("skill")
    assert skill is not None
    assert skill.description == "v2"
    assert len(loader) == 1


# ============================================================
# load_from_file 测试
# ============================================================


def test_load_from_file_basic(tmp_path) -> None:
    """应能从 Markdown 文件加载技能。"""
    skill_file = tmp_path / "api.md"
    skill_file.write_text(
        "---\n"
        "name: rest-api\n"
        "description: REST API 指南\n"
        "tags: [api, rest]\n"
        "when_to_use: 设计 API 时\n"
        "---\n"
        "\n"
        "## 设计原则\n"
        "保持接口简洁\n",
        encoding="utf-8",
    )

    loader = SkillsLoader()
    skill = loader.load_from_file(str(skill_file))

    assert skill.name == "rest-api"
    assert skill.description == "REST API 指南"
    assert skill.tags == ["api", "rest"]
    assert skill.when_to_use == "设计 API 时"
    assert "设计原则" in skill.content
    assert skill.source_path == str(skill_file)


def test_load_from_file_missing_frontmatter_raises(tmp_path) -> None:
    """缺少 YAML frontmatter 应抛 SkillFormatError。"""
    skill_file = tmp_path / "no-frontmatter.md"
    skill_file.write_text("这只是普通 Markdown，没有 frontmatter", encoding="utf-8")

    loader = SkillsLoader()
    with pytest.raises(SkillFormatError, match="frontmatter"):
        loader.load_from_file(str(skill_file))


def test_load_from_file_missing_name_raises(tmp_path) -> None:
    """缺少 name 字段应抛 SkillFormatError。"""
    skill_file = tmp_path / "no-name.md"
    skill_file.write_text(
        "---\ndescription: 无名字技能\n---\n内容",
        encoding="utf-8",
    )

    loader = SkillsLoader()
    with pytest.raises(SkillFormatError, match="缺少 name"):
        loader.load_from_file(str(skill_file))


def test_load_from_file_not_exist_raises(tmp_path) -> None:
    """文件不存在应抛 FileNotFoundError。"""
    loader = SkillsLoader()
    with pytest.raises(FileNotFoundError):
        loader.load_from_file(str(tmp_path / "not-exist.md"))


def test_load_from_file_tags_comma_separated(tmp_path) -> None:
    """tags 应支持逗号分隔格式。"""
    skill_file = tmp_path / "tags.md"
    skill_file.write_text(
        "---\nname: test\ntags: api, rest, design\n---\n内容",
        encoding="utf-8",
    )

    loader = SkillsLoader()
    skill = loader.load_from_file(str(skill_file))

    assert skill.tags == ["api", "rest", "design"]


def test_load_from_file_tags_space_separated(tmp_path) -> None:
    """tags 应支持空格分隔格式。"""
    skill_file = tmp_path / "tags.md"
    skill_file.write_text(
        "---\nname: test\ntags: api rest design\n---\n内容",
        encoding="utf-8",
    )

    loader = SkillsLoader()
    skill = loader.load_from_file(str(skill_file))

    assert skill.tags == ["api", "rest", "design"]


def test_load_from_file_chinese_content(tmp_path) -> None:
    """应正确解析中文内容（UTF-8 编码，无乱码）。"""
    skill_file = tmp_path / "chinese.md"
    skill_file.write_text(
        "---\n"
        "name: 中文技能\n"
        "description: 这是一个中文技能\n"
        "---\n"
        "\n"
        "## 中文内容\n"
        "这是中文正文，应保持 UTF-8 编码无乱码。\n",
        encoding="utf-8",
    )

    loader = SkillsLoader()
    skill = loader.load_from_file(str(skill_file))

    assert skill.name == "中文技能"
    assert skill.description == "这是一个中文技能"
    assert "中文内容" in skill.content
    assert "无乱码" in skill.content


# ============================================================
# load_from_dir 测试
# ============================================================


def test_load_from_dir_basic(tmp_path) -> None:
    """应能从目录扫描加载多个技能文件。"""
    (tmp_path / "api.md").write_text(
        "---\nname: api\ndescription: API 技能\n---\n内容",
        encoding="utf-8",
    )
    (tmp_path / "git.md").write_text(
        "---\nname: git\ndescription: Git 技能\n---\n内容",
        encoding="utf-8",
    )

    loader = SkillsLoader()
    loaded = loader.load_from_dir(str(tmp_path))

    assert len(loaded) == 2
    assert len(loader) == 2
    assert "api" in loader
    assert "git" in loader


def test_load_from_dir_skips_invalid_files(tmp_path) -> None:
    """格式错误的文件应被跳过，不中断扫描。"""
    (tmp_path / "valid.md").write_text(
        "---\nname: valid\n---\n内容",
        encoding="utf-8",
    )
    (tmp_path / "invalid.md").write_text("无 frontmatter", encoding="utf-8")

    loader = SkillsLoader()
    loaded = loader.load_from_dir(str(tmp_path))

    assert len(loaded) == 1
    assert "valid" in loader


def test_load_from_dir_recursive(tmp_path) -> None:
    """应递归扫描子目录。"""
    (tmp_path / "api.md").write_text(
        "---\nname: api\n---\n内容",
        encoding="utf-8",
    )
    sub_dir = tmp_path / "sub"
    sub_dir.mkdir()
    (sub_dir / "git.md").write_text(
        "---\nname: git\n---\n内容",
        encoding="utf-8",
    )

    loader = SkillsLoader()
    loaded = loader.load_from_dir(str(tmp_path))

    assert len(loaded) == 2


def test_load_from_dir_not_exist_raises(tmp_path) -> None:
    """目录不存在应抛 FileNotFoundError。"""
    loader = SkillsLoader()
    with pytest.raises(FileNotFoundError):
        loader.load_from_dir(str(tmp_path / "not-exist"))


def test_load_from_dir_skips_non_markdown(tmp_path) -> None:
    """应跳过非 .md 文件。"""
    (tmp_path / "api.md").write_text(
        "---\nname: api\n---\n内容",
        encoding="utf-8",
    )
    (tmp_path / "readme.txt").write_text("text file", encoding="utf-8")
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")

    loader = SkillsLoader()
    loaded = loader.load_from_dir(str(tmp_path))

    assert len(loaded) == 1


# ============================================================
# 查询方法测试
# ============================================================


def test_get_skill_returns_none_for_not_exist() -> None:
    """get_skill 不存在时应返回 None。"""
    loader = SkillsLoader()
    assert loader.get_skill("not-exist") is None


def test_list_skills_and_names() -> None:
    """list_skills 与 list_names 应返回已加载技能。"""
    loader = SkillsLoader()
    loader.load_from_dict({"name": "a"})
    loader.load_from_dict({"name": "b"})

    skills = loader.list_skills()
    names = loader.list_names()

    assert len(skills) == 2
    assert set(names) == {"a", "b"}


def test_contains_operator() -> None:
    """__contains__ 应支持 in 操作符。"""
    loader = SkillsLoader()
    loader.load_from_dict({"name": "test"})

    assert "test" in loader
    assert "not-exist" not in loader


# ============================================================
# select_skills 渐进式披露测试
# ============================================================


def test_select_skills_returns_matched() -> None:
    """select_skills 应返回匹配的技能。"""
    loader = SkillsLoader()
    loader.load_from_dict({
        "name": "rest-api",
        "description": "REST API 设计指南",
        "tags": ["api", "rest"],
    })
    loader.load_from_dict({
        "name": "python-style",
        "description": "Python 代码风格",
        "tags": ["python"],
    })

    selected = loader.select_skills("实现 rest api 接口")

    # rest-api 应被选中
    assert len(selected) >= 1
    assert selected[0].name == "rest-api"


def test_select_skills_max_skills_limit() -> None:
    """select_skills 应限制返回数量。"""
    loader = SkillsLoader()
    for i in range(5):
        loader.load_from_dict({
            "name": f"api-skill-{i}",
            "description": "api design guide",
            "tags": ["api"],
        })

    selected = loader.select_skills("api design", max_skills=2)

    assert len(selected) == 2


def test_select_skills_min_score_filter() -> None:
    """select_skills 应过滤低于 min_score 的技能。"""
    loader = SkillsLoader()
    loader.load_from_dict({
        "name": "high-score",
        "description": "api api api",  # 多次命中提高分数
        "tags": ["api"],
        "content": "api api",
    })
    loader.load_from_dict({
        "name": "low-score",
        "description": "no match here",
        "tags": ["other"],
    })

    # min_score=5 应过滤掉 low-score
    selected = loader.select_skills("api", min_score=5)

    assert all(s.name == "high-score" for s in selected)
    assert "low-score" not in [s.name for s in selected]


def test_select_skills_empty_keywords() -> None:
    """空任务文本应返回空列表。"""
    loader = SkillsLoader()
    loader.load_from_dict({"name": "test"})

    selected = loader.select_skills("")

    assert selected == []


def test_select_skills_sorted_by_score_desc() -> None:
    """select_skills 应按分数降序排列。"""
    loader = SkillsLoader()
    loader.load_from_dict({
        "name": "low",
        "description": "api guide",
    })  # "api" 命中 description +2
    loader.load_from_dict({
        "name": "api-high",  # "api" 命中 name +3
        "description": "api",
    })  # +3 +2 = 5

    selected = loader.select_skills("api")

    assert selected[0].name == "api-high"  # 分数更高


def test_select_skills_chinese_keywords() -> None:
    """应支持中文关键词匹配。"""
    loader = SkillsLoader()
    loader.load_from_dict({
        "name": "接口设计",
        "description": "REST API 接口设计指南",
        "tags": ["接口", "api"],
    })
    loader.load_from_dict({
        "name": "代码风格",
        "description": "Python 代码风格",
        "tags": ["python"],
    })

    selected = loader.select_skills("设计接口")

    assert len(selected) >= 1
    assert selected[0].name == "接口设计"


# ============================================================
# select_by_tags 测试
# ============================================================


def test_select_by_tags_basic() -> None:
    """应按标签选择技能。"""
    loader = SkillsLoader()
    loader.load_from_dict({"name": "a", "tags": ["api", "rest"]})
    loader.load_from_dict({"name": "b", "tags": ["python"]})
    loader.load_from_dict({"name": "c", "tags": ["api", "design"]})

    selected = loader.select_by_tags(["api"])

    names = {s.name for s in selected}
    assert names == {"a", "c"}


def test_select_by_tags_empty_returns_empty() -> None:
    """空标签列表应返回空列表。"""
    loader = SkillsLoader()
    loader.load_from_dict({"name": "a", "tags": ["api"]})

    selected = loader.select_by_tags([])

    assert selected == []


def test_select_by_tags_case_insensitive() -> None:
    """标签匹配应大小写不敏感。"""
    loader = SkillsLoader()
    loader.load_from_dict({"name": "a", "tags": ["API"]})

    selected = loader.select_by_tags(["api"])

    assert len(selected) == 1
    assert selected[0].name == "a"


def test_select_by_tags_no_match() -> None:
    """无匹配标签应返回空列表。"""
    loader = SkillsLoader()
    loader.load_from_dict({"name": "a", "tags": ["api"]})

    selected = loader.select_by_tags(["java"])

    assert selected == []
