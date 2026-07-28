"""项目上下文管理器测试用例。

覆盖 src/context/project_context.py 的主要功能：
- ProjectContext.FILE_NAMES 含 LOOM.md 与 CLAUDE.md
- find_context_file：找到返回绝对路径，找不到返回 None；优先 LOOM.md
- load_context：加载文件内容，文件不存在返回空字符串
- get_context_section：返回格式化的上下文段落（含【项目上下文】标识）
- 用 tmp_path fixture 创建临时目录与文件测试
"""

from __future__ import annotations

from src.context.project_context import ProjectContext


# ============================================================
# FILE_NAMES 测试
# ============================================================


def test_file_names_contains_loom_and_claude() -> None:
    """FILE_NAMES 应包含 LOOM.md 与 CLAUDE.md。"""
    assert "LOOM.md" in ProjectContext.FILE_NAMES
    assert "CLAUDE.md" in ProjectContext.FILE_NAMES


def test_file_names_loom_before_claude() -> None:
    """LOOM.md 应排在 CLAUDE.md 之前（优先级更高）。"""
    names = ProjectContext.FILE_NAMES
    assert names.index("LOOM.md") < names.index("CLAUDE.md")


# ============================================================
# project_dir 属性测试
# ============================================================


def test_project_dir_resolves_to_absolute(tmp_path) -> None:
    """project_dir 应解析为绝对路径。"""
    ctx = ProjectContext(project_dir=str(tmp_path))

    assert ctx.project_dir.is_absolute()
    assert ctx.project_dir == tmp_path.resolve()


# ============================================================
# find_context_file 测试
# ============================================================


def test_find_context_file_returns_none_when_absent(tmp_path) -> None:
    """无上下文文件时 find_context_file 应返回 None。"""
    ctx = ProjectContext(project_dir=str(tmp_path))

    assert ctx.find_context_file() is None


def test_find_context_file_finds_loom_md(tmp_path) -> None:
    """存在 LOOM.md 时应返回其绝对路径。"""
    loom = tmp_path / "LOOM.md"
    loom.write_text("内容", encoding="utf-8")
    ctx = ProjectContext(project_dir=str(tmp_path))

    result = ctx.find_context_file()

    assert result is not None
    assert result.endswith("LOOM.md")


def test_find_context_file_finds_claude_md(tmp_path) -> None:
    """仅存在 CLAUDE.md 时应返回其路径。"""
    claude = tmp_path / "CLAUDE.md"
    claude.write_text("内容", encoding="utf-8")
    ctx = ProjectContext(project_dir=str(tmp_path))

    result = ctx.find_context_file()

    assert result is not None
    assert result.endswith("CLAUDE.md")


def test_find_context_file_prefers_loom_over_claude(tmp_path) -> None:
    """同时存在 LOOM.md 与 CLAUDE.md 时应优先返回 LOOM.md。"""
    (tmp_path / "LOOM.md").write_text("loom", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("claude", encoding="utf-8")
    ctx = ProjectContext(project_dir=str(tmp_path))

    result = ctx.find_context_file()

    assert result is not None
    assert result.endswith("LOOM.md")


def test_find_context_file_returns_absolute_path(tmp_path) -> None:
    """返回的路径应为绝对路径字符串。"""
    (tmp_path / "LOOM.md").write_text("内容", encoding="utf-8")
    ctx = ProjectContext(project_dir=str(tmp_path))

    result = ctx.find_context_file()

    assert result is not None
    from pathlib import Path

    assert Path(result).is_absolute()


# ============================================================
# load_context 测试
# ============================================================


def test_load_context_returns_empty_when_absent(tmp_path) -> None:
    """无上下文文件时 load_context 应返回空字符串。"""
    ctx = ProjectContext(project_dir=str(tmp_path))

    assert ctx.load_context() == ""


def test_load_context_reads_loom_md(tmp_path) -> None:
    """应能读取 LOOM.md 的内容。"""
    (tmp_path / "LOOM.md").write_text(
        "# 项目规范\n中文内容测试", encoding="utf-8"
    )
    ctx = ProjectContext(project_dir=str(tmp_path))

    content = ctx.load_context()

    assert "# 项目规范" in content
    assert "中文内容测试" in content


def test_load_context_reads_claude_md(tmp_path) -> None:
    """仅存在 CLAUDE.md 时应读取其内容。"""
    (tmp_path / "CLAUDE.md").write_text("claude 内容", encoding="utf-8")
    ctx = ProjectContext(project_dir=str(tmp_path))

    assert ctx.load_context() == "claude 内容"


def test_load_context_utf8_chinese(tmp_path) -> None:
    """应以 UTF-8 编码读取中文内容，不出现乱码。"""
    chinese = "项目编码规范：使用 UTF-8 编码，注释用中文。"
    (tmp_path / "LOOM.md").write_text(chinese, encoding="utf-8")
    ctx = ProjectContext(project_dir=str(tmp_path))

    assert ctx.load_context() == chinese


# ============================================================
# get_context_section 测试
# ============================================================


def test_get_context_section_empty_when_absent(tmp_path) -> None:
    """无上下文文件时 get_context_section 应返回空字符串。"""
    ctx = ProjectContext(project_dir=str(tmp_path))

    assert ctx.get_context_section() == ""


def test_get_context_section_contains_marker_and_filename(tmp_path) -> None:
    """get_context_section 应包含【项目上下文】标识与文件名。"""
    (tmp_path / "LOOM.md").write_text("规则内容", encoding="utf-8")
    ctx = ProjectContext(project_dir=str(tmp_path))

    section = ctx.get_context_section()

    assert "【项目上下文】" in section
    assert "LOOM.md" in section
    assert "规则内容" in section


def test_get_context_section_uses_claude_filename(tmp_path) -> None:
    """仅有 CLAUDE.md 时段落标识应使用 CLAUDE.md 文件名。"""
    (tmp_path / "CLAUDE.md").write_text("claude 规则", encoding="utf-8")
    ctx = ProjectContext(project_dir=str(tmp_path))

    section = ctx.get_context_section()

    assert "【项目上下文】" in section
    assert "CLAUDE.md" in section
    assert "claude 规则" in section
    assert "LOOM.md" not in section


def test_get_context_section_format(tmp_path) -> None:
    """get_context_section 应按固定格式输出。"""
    (tmp_path / "LOOM.md").write_text("正文内容", encoding="utf-8")
    ctx = ProjectContext(project_dir=str(tmp_path))

    section = ctx.get_context_section()

    expected = "【项目上下文】\n以下来自 LOOM.md：\n正文内容"
    assert section == expected


def test_get_context_section_with_multiline_content(tmp_path) -> None:
    """多行文件内容应完整保留在段落中。"""
    content = "行1\n行2\n行3"
    (tmp_path / "LOOM.md").write_text(content, encoding="utf-8")
    ctx = ProjectContext(project_dir=str(tmp_path))

    section = ctx.get_context_section()

    assert "行1" in section
    assert "行2" in section
    assert "行3" in section
