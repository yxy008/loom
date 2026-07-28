"""编辑工具容错增强测试用例。

对应 spec 优化项 3.4：编辑工具三层容错。

覆盖 src/tools/edit.py FileEditTool：
- Layer 0 精确匹配（向后兼容，match_mode=exact）
- Layer 1 模糊匹配（行尾空格容忍、换行符统一）
- Layer 2 最近匹配提示（difflib suggestion）
- Layer 3 line-range 模式（按行号定位）
- 模式选择与参数校验
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from src.tools.edit import FileEditTool


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ============================================================
# Layer 0：精确匹配（向后兼容）
# ============================================================


def test_exact_match_succeeds_with_exact_mode(tmp_path: Path) -> None:
    """精确匹配成功时 match_mode 应为 exact。"""
    f = tmp_path / "a.txt"
    f.write_text("hello world\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "hello world",
                "new_string": "hi world",
            }
        )
    )

    assert result.success is True
    assert result.metadata["match_mode"] == "exact"
    assert f.read_text(encoding="utf-8") == "hi world\n"


# ============================================================
# Layer 1：模糊匹配
# ============================================================


def test_fuzzy_match_tolerates_trailing_whitespace(tmp_path: Path) -> None:
    """行尾空格差异应通过模糊匹配成功。"""
    f = tmp_path / "a.txt"
    # 文件中行尾有多余空格
    f.write_text("def foo():\n    return 1   \n", encoding="utf-8")

    tool = FileEditTool()
    # old_string 行尾无空格
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "def foo():\n    return 1\n",
                "new_string": "def bar():\n    return 2\n",
            }
        )
    )

    assert result.success is True
    assert result.metadata["match_mode"] == "fuzzy"
    content = f.read_text(encoding="utf-8")
    assert "def bar()" in content
    assert "return 2" in content


def test_fuzzy_match_tolerates_line_ending_diff(tmp_path: Path) -> None:
    """换行符差异（\\r\\n vs \\n）应通过模糊匹配。"""
    f = tmp_path / "a.txt"
    # 文件用 \r\n 换行（用 write_bytes 避免 Windows write_text 的换行符转换）
    f.write_bytes(b"line1\r\nline2\r\n")

    tool = FileEditTool()
    # old_string 用 \n 换行
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "line1\nline2\n",
                "new_string": "new1\nnew2\n",
            }
        )
    )

    assert result.success is True
    assert result.metadata["match_mode"] in ("fuzzy", "exact")
    content = f.read_text(encoding="utf-8")
    assert "new1" in content
    assert "new2" in content


def test_fuzzy_match_returns_none_for_no_match(tmp_path: Path) -> None:
    """完全不同的内容应模糊匹配失败。"""
    f = tmp_path / "a.txt"
    f.write_text("hello world\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "completely different content",
                "new_string": "x",
            }
        )
    )

    assert result.success is False
    # 应回退到最近匹配提示
    assert result.metadata.get("match_mode") == "closest_match_hint"


def test_fuzzy_match_returns_none_for_multiple_matches(
    tmp_path: Path,
) -> None:
    """模糊匹配多处命中时应失败（不唯一）。"""
    f = tmp_path / "a.txt"
    f.write_text("dup\ndup\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "dup",
                "new_string": "unique",
            }
        )
    )

    assert result.success is False
    assert result.metadata["occurrence_count"] == 2


def test_fuzzy_match_preserves_original_formatting(tmp_path: Path) -> None:
    """模糊匹配成功时应保留原文格式（只替换匹配段）。"""
    f = tmp_path / "a.txt"
    f.write_text("keep1\n  target   \nkeep2\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "  target\n",
                "new_string": "  replaced\n",
            }
        )
    )

    assert result.success is True
    content = f.read_text(encoding="utf-8")
    assert "keep1" in content
    assert "keep2" in content
    assert "replaced" in content
    assert "target" not in content


# ============================================================
# Layer 2：最近匹配提示
# ============================================================


def test_closest_match_hint_returns_suggestion(tmp_path: Path) -> None:
    """精确与模糊都失败时应返回最近匹配段作为 suggestion。"""
    f = tmp_path / "a.txt"
    f.write_text("def hello_world():\n    return 1\n", encoding="utf-8")

    tool = FileEditTool()
    # old_string 接近但不精确
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "def hello_wrold():\n    return 1\n",
                "new_string": "x",
            }
        )
    )

    assert result.success is False
    assert "suggestion" in result.metadata
    suggestion = result.metadata["suggestion"]
    # suggestion 应包含相近的内容
    assert "hello_world" in suggestion


def test_closest_match_hint_empty_for_low_similarity(tmp_path: Path) -> None:
    """相似度过低时 suggestion 应为空字符串。"""
    f = tmp_path / "a.txt"
    f.write_text("hello world\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "zzzzzzzzz totally different",
                "new_string": "x",
            }
        )
    )

    assert result.success is False
    assert result.metadata["suggestion"] == ""


def test_closest_match_failure_message_contains_read_hint(
    tmp_path: Path,
) -> None:
    """失败消息应提示先用 file_read 读取。"""
    f = tmp_path / "a.txt"
    f.write_text("hello\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "missing content here",
                "new_string": "x",
            }
        )
    )

    assert result.success is False
    assert "不存在" in (result.error or "")
    assert result.metadata["hint"] == "read_file_first"


# ============================================================
# Layer 3：line-range 模式
# ============================================================


def test_line_range_replaces_multiple_lines(tmp_path: Path) -> None:
    """line-range 应替换指定行范围。"""
    f = tmp_path / "a.txt"
    f.write_text("line1\nline2\nline3\nline4\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "start_line": 2,
                "end_line": 3,
                "new_string": "replaced\n",
            }
        )
    )

    assert result.success is True
    assert result.metadata["match_mode"] == "line_range"
    assert result.metadata["start_line"] == 2
    assert result.metadata["end_line"] == 3
    content = f.read_text(encoding="utf-8")
    assert content == "line1\nreplaced\nline4\n"


def test_line_range_single_line(tmp_path: Path) -> None:
    """start_line == end_line 应替换单行。"""
    f = tmp_path / "a.txt"
    f.write_text("a\nb\nc\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "start_line": 2,
                "end_line": 2,
                "new_string": "B\n",
            }
        )
    )

    assert result.success is True
    assert f.read_text(encoding="utf-8") == "a\nB\nc\n"


def test_line_range_replace_entire_file(tmp_path: Path) -> None:
    """替换整个文件范围应清空原文。"""
    f = tmp_path / "a.txt"
    f.write_text("a\nb\nc\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "start_line": 1,
                "end_line": 3,
                "new_string": "all new\n",
            }
        )
    )

    assert result.success is True
    assert f.read_text(encoding="utf-8") == "all new\n"


def test_line_range_fails_when_start_exceeds_total(tmp_path: Path) -> None:
    """start_line 超出总行数应失败。"""
    f = tmp_path / "a.txt"
    f.write_text("only one line\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "start_line": 5,
                "end_line": 6,
                "new_string": "x",
            }
        )
    )

    assert result.success is False
    assert "超出" in (result.error or "")


def test_line_range_fails_when_end_exceeds_total(tmp_path: Path) -> None:
    """end_line 超出总行数应失败。"""
    f = tmp_path / "a.txt"
    f.write_text("a\nb\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "start_line": 1,
                "end_line": 5,
                "new_string": "x",
            }
        )
    )

    assert result.success is False
    assert "超出" in (result.error or "")


def test_line_range_fails_when_start_less_than_one(tmp_path: Path) -> None:
    """start_line < 1 应失败。"""
    f = tmp_path / "a.txt"
    f.write_text("a\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "start_line": 0,
                "end_line": 1,
                "new_string": "x",
            }
        )
    )

    assert result.success is False
    assert "start_line" in (result.error or "")


def test_line_range_fails_when_end_less_than_start(tmp_path: Path) -> None:
    """end_line < start_line 应失败。"""
    f = tmp_path / "a.txt"
    f.write_text("a\nb\nc\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "start_line": 3,
                "end_line": 1,
                "new_string": "x",
            }
        )
    )

    assert result.success is False
    assert "end_line" in (result.error or "")


# ============================================================
# 模式选择与参数校验
# ============================================================


def test_line_range_takes_priority_over_old_string(tmp_path: Path) -> None:
    """同时提供 start_line/end_line 与 old_string 时应走 line-range。"""
    f = tmp_path / "a.txt"
    f.write_text("a\nb\nc\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "b",
                "start_line": 2,
                "end_line": 2,
                "new_string": "B\n",
            }
        )
    )

    assert result.success is True
    assert result.metadata["match_mode"] == "line_range"
    assert f.read_text(encoding="utf-8") == "a\nB\nc\n"


def test_fails_when_neither_old_string_nor_line_range(tmp_path: Path) -> None:
    """既无 old_string 也无 start_line/end_line 应失败。"""
    f = tmp_path / "a.txt"
    f.write_text("content\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "new_string": "x",
            }
        )
    )

    assert result.success is False
    assert "old_string" in (result.error or "")


def test_fails_on_empty_old_string_in_match_mode(tmp_path: Path) -> None:
    """match 模式下空 old_string 应失败。"""
    f = tmp_path / "a.txt"
    f.write_text("content\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "",
                "new_string": "x",
            }
        )
    )

    assert result.success is False
    assert "old_string" in (result.error or "")


def test_fails_on_nonexistent_file(tmp_path: Path) -> None:
    """文件不存在应失败。"""
    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(tmp_path / "missing.txt"),
                "old_string": "a",
                "new_string": "b",
            }
        )
    )

    assert result.success is False
    assert "不存在" in (result.error or "")


# ============================================================
# _fuzzy_match / _find_closest_segment 直接测试
# ============================================================


def test_fuzzy_match_method_returns_actual_segment() -> None:
    """_fuzzy_match 应返回原文段（保留格式）。"""
    tool = FileEditTool()
    content = "a\n  target   \nb\n"
    old = "  target\n"
    result = tool._fuzzy_match(content, old)
    assert result == "  target   \n"


def test_fuzzy_match_method_returns_none_for_no_match() -> None:
    """_fuzzy_match 无匹配应返回 None。"""
    tool = FileEditTool()
    assert tool._fuzzy_match("hello\n", "world\n") is None


def test_find_closest_segment_returns_best_window() -> None:
    """_find_closest_segment 应返回最相似窗口。"""
    tool = FileEditTool()
    content = "def hello_world():\n    return 1\n"
    old = "def hello_wrold():\n    return 1\n"
    result = tool._find_closest_segment(content, old)
    assert "hello_world" in result


def test_find_closest_segment_empty_for_low_similarity() -> None:
    """_find_closest_segment 相似度过低应返回空。"""
    tool = FileEditTool()
    result = tool._find_closest_segment("hello\n", "zzzzzzzzz\n")
    assert result == ""


# ============================================================
# 集成：中文支持
# ============================================================


def test_line_range_supports_chinese(tmp_path: Path) -> None:
    """line-range 应支持中文内容无乱码。"""
    f = tmp_path / "cn.txt"
    f.write_text("你好\n世界\n测试\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "start_line": 2,
                "end_line": 2,
                "new_string": "中国\n",
            }
        )
    )

    assert result.success is True
    content = f.read_text(encoding="utf-8")
    assert content == "你好\n中国\n测试\n"


def test_fuzzy_match_supports_chinese(tmp_path: Path) -> None:
    """模糊匹配应支持中文内容。"""
    f = tmp_path / "cn.txt"
    f.write_text("你好世界   \n这是测试\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(f),
                "old_string": "你好世界\n这是测试\n",
                "new_string": "你好中国\n这是修改\n",
            }
        )
    )

    assert result.success is True
    assert result.metadata["match_mode"] == "fuzzy"
    content = f.read_text(encoding="utf-8")
    assert "你好中国" in content
    assert "这是修改" in content
