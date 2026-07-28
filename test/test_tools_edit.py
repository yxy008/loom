"""FileEditTool 与 FileMultiEditTool 测试用例。

覆盖 src/tools/edit.py：
- FileEditTool 单处替换成功
- FileEditTool old_string 不存在失败
- FileEditTool old_string 不唯一失败
- FileEditTool 中文替换无乱码
- FileEditTool 多行替换
- FileEditTool 文件不存在失败
- FileEditTool 空 old_string 失败
- FileMultiEditTool 多处替换成功
- FileMultiEditTool 一处失败全部回滚
- FileMultiEditTool 空列表失败
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from src.tools.base import RiskLevel
from src.tools.edit import FileEditTool, FileMultiEditTool


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ============================================================
# FileEditTool 测试
# ============================================================


def test_file_edit_tool_replaces_unique_string(tmp_path: Path) -> None:
    """应成功替换唯一的 old_string。"""
    file_path = tmp_path / "edit.txt"
    file_path.write_text("hello world\nfoo bar\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(file_path),
                "old_string": "hello world",
                "new_string": "hi world",
            }
        )
    )

    assert result.success is True
    assert file_path.read_text(encoding="utf-8") == "hi world\nfoo bar\n"
    assert result.metadata["old_length"] == len("hello world")
    assert result.metadata["new_length"] == len("hi world")


def test_file_edit_tool_fails_when_old_string_not_found(tmp_path: Path) -> None:
    """old_string 不存在应返回失败。"""
    file_path = tmp_path / "edit.txt"
    file_path.write_text("hello world", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(file_path),
                "old_string": "missing_string",
                "new_string": "replacement",
            }
        )
    )

    assert result.success is False
    assert "不存在" in (result.error or "")
    # 文件内容不应改变
    assert file_path.read_text(encoding="utf-8") == "hello world"


def test_file_edit_tool_fails_when_old_string_not_unique(tmp_path: Path) -> None:
    """old_string 出现多次应返回失败。"""
    file_path = tmp_path / "edit.txt"
    file_path.write_text("dup\ndup\ndup\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(file_path),
                "old_string": "dup",
                "new_string": "unique",
            }
        )
    )

    assert result.success is False
    assert "3 次" in (result.error or "")
    assert result.metadata["occurrence_count"] == 3
    # 文件内容不应改变
    assert file_path.read_text(encoding="utf-8") == "dup\ndup\ndup\n"


def test_file_edit_tool_fails_on_nonexistent_file(tmp_path: Path) -> None:
    """文件不存在应返回失败。"""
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


def test_file_edit_tool_fails_on_empty_old_string(tmp_path: Path) -> None:
    """空 old_string 应返回失败。"""
    file_path = tmp_path / "edit.txt"
    file_path.write_text("content", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(file_path),
                "old_string": "",
                "new_string": "replacement",
            }
        )
    )

    assert result.success is False
    assert "old_string" in (result.error or "")


def test_file_edit_tool_replaces_chinese_without_garble(tmp_path: Path) -> None:
    """中文替换应无乱码。"""
    file_path = tmp_path / "chinese.txt"
    file_path.write_text("你好世界\n这是测试\n", encoding="utf-8")

    tool = FileEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(file_path),
                "old_string": "你好世界",
                "new_string": "你好，中国",
            }
        )
    )

    assert result.success is True
    content = file_path.read_text(encoding="utf-8")
    assert "你好，中国" in content
    assert "这是测试" in content
    assert "你好世界" not in content


def test_file_edit_tool_multiline_replacement(tmp_path: Path) -> None:
    """应支持多行替换。"""
    file_path = tmp_path / "multiline.txt"
    original = "def old_func():\n    return 'old'\n"
    file_path.write_text(original, encoding="utf-8")

    tool = FileEditTool()
    new_block = "def new_func():\n    return 'new'\n    # 新增注释\n"
    result = _run(
        tool.execute(
            {
                "path": str(file_path),
                "old_string": "def old_func():\n    return 'old'\n",
                "new_string": new_block,
            }
        )
    )

    assert result.success is True
    content = file_path.read_text(encoding="utf-8")
    assert "new_func" in content
    assert "新增注释" in content
    assert "old_func" not in content


def test_file_edit_tool_risk_level_is_reversible() -> None:
    """FileEditTool 风险等级应为 REVERSIBLE。"""
    assert FileEditTool.risk_level == RiskLevel.REVERSIBLE


# ============================================================
# FileMultiEditTool 测试
# ============================================================


def test_multi_edit_tool_applies_multiple_edits(tmp_path: Path) -> None:
    """应成功应用多处替换。"""
    file_path = tmp_path / "multi.txt"
    file_path.write_text(
        "first line\nsecond line\nthird line\n", encoding="utf-8"
    )

    tool = FileMultiEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(file_path),
                "edits": [
                    {
                        "old_string": "first line",
                        "new_string": "1st line",
                    },
                    {
                        "old_string": "third line",
                        "new_string": "3rd line",
                    },
                ],
            }
        )
    )

    assert result.success is True
    assert result.metadata["applied_count"] == 2
    content = file_path.read_text(encoding="utf-8")
    assert "1st line" in content
    assert "3rd line" in content
    assert "first line" not in content
    assert "third line" not in content


def test_multi_edit_tool_rolls_back_on_failure(tmp_path: Path) -> None:
    """一处失败应全部回滚，文件不变。"""
    file_path = tmp_path / "multi.txt"
    original = "first line\nsecond line\n"
    file_path.write_text(original, encoding="utf-8")

    tool = FileMultiEditTool()
    # 第二处 old_string 不存在，应失败并回滚
    result = _run(
        tool.execute(
            {
                "path": str(file_path),
                "edits": [
                    {
                        "old_string": "first line",
                        "new_string": "1st line",
                    },
                    {
                        "old_string": "missing_line",
                        "new_string": "replacement",
                    },
                ],
            }
        )
    )

    assert result.success is False
    assert "不存在" in (result.error or "")
    # 文件内容应保持不变（回滚）
    assert file_path.read_text(encoding="utf-8") == original


def test_multi_edit_tool_fails_on_empty_edits(tmp_path: Path) -> None:
    """空 edits 列表应返回失败。"""
    file_path = tmp_path / "multi.txt"
    file_path.write_text("content", encoding="utf-8")

    tool = FileMultiEditTool()
    result = _run(
        tool.execute({"path": str(file_path), "edits": []})
    )

    assert result.success is False
    assert "edits" in (result.error or "")


def test_multi_edit_tool_fails_on_nonexistent_file(tmp_path: Path) -> None:
    """文件不存在应返回失败。"""
    tool = FileMultiEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(tmp_path / "missing.txt"),
                "edits": [{"old_string": "a", "new_string": "b"}],
            }
        )
    )

    assert result.success is False
    assert "不存在" in (result.error or "")


def test_multi_edit_tool_fails_on_non_unique_in_edit(tmp_path: Path) -> None:
    """某处 old_string 不唯一应失败。"""
    file_path = tmp_path / "multi.txt"
    file_path.write_text("dup\ndup\n", encoding="utf-8")

    tool = FileMultiEditTool()
    result = _run(
        tool.execute(
            {
                "path": str(file_path),
                "edits": [
                    {"old_string": "dup", "new_string": "unique"},
                ],
            }
        )
    )

    assert result.success is False
    assert "2 次" in (result.error or "")


def test_multi_edit_tool_sequential_edits(tmp_path: Path) -> None:
    """前一处替换应影响后一处的匹配范围。"""
    file_path = tmp_path / "seq.txt"
    file_path.write_text("A B C\n", encoding="utf-8")

    tool = FileMultiEditTool()
    # 第一处把 A B 替换为 X，第二处把 X C 替换为 Y
    result = _run(
        tool.execute(
            {
                "path": str(file_path),
                "edits": [
                    {"old_string": "A B", "new_string": "X"},
                    {"old_string": "X C", "new_string": "Y"},
                ],
            }
        )
    )

    assert result.success is True
    assert file_path.read_text(encoding="utf-8") == "Y\n"


def test_multi_edit_tool_risk_level_is_reversible() -> None:
    """FileMultiEditTool 风险等级应为 REVERSIBLE。"""
    assert FileMultiEditTool.risk_level == RiskLevel.REVERSIBLE
