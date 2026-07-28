"""GrepTool 与 GlobTool 测试用例。

覆盖 src/tools/search.py：
- GrepTool 搜索匹配内容
- GrepTool 无匹配
- GrepTool 无效正则失败
- GrepTool glob 过滤
- GrepTool 跳过 SKIP_DIRS
- GlobTool 匹配文件
- GlobTool 无匹配
- GlobTool 跳过 SKIP_DIRS
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from src.tools.base import RiskLevel
from src.tools.search import GlobTool, GrepTool


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ============================================================
# 测试夹具：构造测试目录
# ============================================================


@pytest.fixture
def search_root(tmp_path: Path) -> Path:
    """构造测试目录结构。"""
    # 创建测试文件
    (tmp_path / "a.py").write_text(
        "def hello():\n    print('hello')\n", encoding="utf-8"
    )
    (tmp_path / "b.py").write_text(
        "def world():\n    print('world')\n", encoding="utf-8"
    )
    (tmp_path / "readme.md").write_text(
        "# 项目说明\n这是一个测试项目\n", encoding="utf-8"
    )
    (tmp_path / "data.json").write_text(
        '{"key": "value"}\n', encoding="utf-8"
    )
    # 创建子目录与文件
    sub = tmp_path / "subdir"
    sub.mkdir()
    (sub / "c.py").write_text(
        "def hello():\n    return 'hello from subdir'\n", encoding="utf-8"
    )
    # 创建 __pycache__ 目录（应被跳过）
    pycache = tmp_path / "__pycache__"
    pycache.mkdir()
    (pycache / "a.cpython.pyc").write_text("binary content", encoding="utf-8")
    return tmp_path


# ============================================================
# GrepTool 测试
# ============================================================


def test_grep_tool_finds_matches(search_root: Path) -> None:
    """应找到匹配的行。"""
    tool = GrepTool()
    result = _run(
        tool.execute({"pattern": "hello", "path": str(search_root)})
    )

    assert result.success is True
    assert "hello" in result.output
    assert result.metadata["match_count"] >= 2  # a.py 和 subdir/c.py


def test_grep_tool_returns_no_match(search_root: Path) -> None:
    """无匹配时应返回成功但 match_count=0。"""
    tool = GrepTool()
    result = _run(
        tool.execute({"pattern": "nonexistent_word_xyz", "path": str(search_root)})
    )

    assert result.success is True
    assert "无匹配" in result.output
    assert result.metadata["match_count"] == 0


def test_grep_tool_fails_on_invalid_regex(search_root: Path) -> None:
    """无效正则应返回失败。"""
    tool = GrepTool()
    result = _run(
        tool.execute({"pattern": "[invalid", "path": str(search_root)})
    )

    assert result.success is False
    assert "正则表达式无效" in (result.error or "")


def test_grep_tool_fails_on_nonexistent_path(tmp_path: Path) -> None:
    """搜索路径不存在应返回失败。"""
    tool = GrepTool()
    result = _run(
        tool.execute({"path": str(tmp_path / "missing")})
    )

    assert result.success is False
    assert "不存在" in (result.error or "")


def test_grep_tool_with_glob_filter(search_root: Path) -> None:
    """glob_pattern 应过滤搜索的文件。"""
    tool = GrepTool()
    # 只搜索 .md 文件
    result = _run(
        tool.execute(
            {
                "pattern": "项目",
                "path": str(search_root),
                "glob_pattern": "*.md",
            }
        )
    )

    assert result.success is True
    assert result.metadata["match_count"] == 2
    assert "readme.md" in result.output


def test_grep_tool_skips_pycache(search_root: Path) -> None:
    """应跳过 __pycache__ 目录。"""
    tool = GrepTool()
    result = _run(
        tool.execute({"pattern": "binary", "path": str(search_root)})
    )

    assert result.success is True
    # __pycache__ 中的 "binary content" 不应被搜索到
    assert "无匹配" in result.output or "pycache" not in result.output


def test_grep_tool_max_results_limit(search_root: Path) -> None:
    """max_results 应限制返回的匹配数。"""
    tool = GrepTool()
    result = _run(
        tool.execute(
            {
                "pattern": "def",
                "path": str(search_root),
                "max_results": 1,
            }
        )
    )

    assert result.success is True
    assert result.metadata["match_count"] == 1
    assert result.metadata["truncated"] is True


def test_grep_tool_risk_level_is_readonly() -> None:
    """GrepTool 风险等级应为 READONLY。"""
    assert GrepTool.risk_level == RiskLevel.READONLY


def test_grep_tool_searches_chinese(search_root: Path) -> None:
    """应能搜索中文内容。"""
    tool = GrepTool()
    result = _run(
        tool.execute({"pattern": "项目", "path": str(search_root)})
    )

    assert result.success is True
    assert "readme.md" in result.output


# ============================================================
# GlobTool 测试
# ============================================================


def test_glob_tool_finds_python_files(search_root: Path) -> None:
    """应找到所有 .py 文件。"""
    tool = GlobTool()
    result = _run(
        tool.execute({"pattern": "**/*.py", "path": str(search_root)})
    )

    assert result.success is True
    assert result.metadata["match_count"] >= 3  # a.py, b.py, subdir/c.py
    assert "a.py" in result.output
    assert "b.py" in result.output
    assert "c.py" in result.output


def test_glob_tool_finds_no_match(tmp_path: Path) -> None:
    """无匹配文件时应返回成功但 match_count=0。"""
    tool = GlobTool()
    result = _run(
        tool.execute({"pattern": "**/*.nonexistent", "path": str(tmp_path)})
    )

    assert result.success is True
    assert "无匹配" in result.output
    assert result.metadata["match_count"] == 0


def test_glob_tool_fails_on_nonexistent_path(tmp_path: Path) -> None:
    """搜索路径不存在应返回失败。"""
    tool = GlobTool()
    result = _run(
        tool.execute({"path": str(tmp_path / "missing")})
    )

    assert result.success is False
    assert "不存在" in (result.error or "")


def test_glob_tool_skips_pycache(search_root: Path) -> None:
    """应跳过 __pycache__ 目录。"""
    tool = GlobTool()
    result = _run(
        tool.execute({"pattern": "**/*", "path": str(search_root)})
    )

    assert result.success is True
    # __pycache__ 下的文件不应出现
    assert "pycache" not in result.output or "__pycache__" not in result.output


def test_glob_tool_max_results_limit(search_root: Path) -> None:
    """max_results 应限制返回的文件数。"""
    tool = GlobTool()
    result = _run(
        tool.execute(
            {
                "pattern": "**/*",
                "path": str(search_root),
                "max_results": 2,
            }
        )
    )

    assert result.success is True
    assert result.metadata["match_count"] == 2
    assert result.metadata["truncated"] is True


def test_glob_tool_risk_level_is_readonly() -> None:
    """GlobTool 风险等级应为 READONLY。"""
    assert GlobTool.risk_level == RiskLevel.READONLY


def test_glob_tool_specific_pattern(search_root: Path) -> None:
    """应支持特定 glob 模式。"""
    tool = GlobTool()
    result = _run(
        tool.execute({"pattern": "*.md", "path": str(search_root)})
    )

    assert result.success is True
    assert result.metadata["match_count"] == 1
    assert "readme.md" in result.output
