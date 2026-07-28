"""FileReadTool 与 FileWriteTool 测试用例。

覆盖 src/tools/file.py：
- FileReadTool 读取存在的文件
- FileReadTool 读取不存在的文件失败
- FileReadTool 读取目录失败
- FileReadTool 中文内容无乱码
- FileWriteTool 写入新文件
- FileWriteTool 自动创建父目录
- FileWriteTool 覆盖已有文件
- FileWriteTool 中文内容无乱码
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from src.tools.base import RiskLevel
from src.tools.file import FileReadTool, FileWriteTool


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ============================================================
# FileReadTool 测试
# ============================================================


def test_file_read_tool_reads_existing_file(tmp_path: Path) -> None:
    """应成功读取存在的文件（带行号前缀）。"""
    file_path = tmp_path / "test.txt"
    file_path.write_text("hello world", encoding="utf-8")

    tool = FileReadTool()
    result = _run(tool.execute({"path": str(file_path)}))

    assert result.success is True
    assert result.output == "1 | hello world"
    assert result.exit_code == 0
    assert result.metadata["size"] == len("hello world")


def test_file_read_tool_fails_on_nonexistent_file(tmp_path: Path) -> None:
    """读取不存在的文件应返回失败。"""
    tool = FileReadTool()
    result = _run(tool.execute({"path": str(tmp_path / "missing.txt")}))

    assert result.success is False
    assert "不存在" in (result.error or "")
    assert result.exit_code == 1


def test_file_read_tool_fails_on_directory(tmp_path: Path) -> None:
    """读取目录应返回失败。"""
    tool = FileReadTool()
    result = _run(tool.execute({"path": str(tmp_path)}))

    assert result.success is False
    assert "不是文件" in (result.error or "")


def test_file_read_tool_reads_chinese_without_garble(tmp_path: Path) -> None:
    """读取中文内容应无乱码（带行号前缀）。"""
    file_path = tmp_path / "chinese.txt"
    expected = "你好，世界。这是一段中文测试内容。"
    file_path.write_text(expected, encoding="utf-8")

    tool = FileReadTool()
    result = _run(tool.execute({"path": str(file_path)}))

    assert result.success is True
    assert result.output == "1 | " + expected


def test_file_read_tool_risk_level_is_readonly() -> None:
    """FileReadTool 风险等级应为 READONLY。"""
    assert FileReadTool.risk_level == RiskLevel.READONLY


def test_file_read_tool_schema() -> None:
    """get_schema 应返回正确的 schema。"""
    tool = FileReadTool()
    schema = tool.get_schema()
    assert schema["name"] == "file_read"
    assert "path" in schema["parameters"]["required"]


# ============================================================
# FileWriteTool 测试
# ============================================================


def test_file_write_tool_writes_new_file(tmp_path: Path) -> None:
    """应成功写入新文件。"""
    file_path = tmp_path / "new.txt"

    tool = FileWriteTool()
    result = _run(
        tool.execute({"path": str(file_path), "content": "new content"})
    )

    assert result.success is True
    assert file_path.exists()
    assert file_path.read_text(encoding="utf-8") == "new content"
    assert result.metadata["size"] == len("new content")


def test_file_write_tool_creates_parent_directories(tmp_path: Path) -> None:
    """应自动创建父目录。"""
    file_path = tmp_path / "subdir" / "nested" / "file.txt"

    tool = FileWriteTool()
    result = _run(
        tool.execute({"path": str(file_path), "content": "nested"})
    )

    assert result.success is True
    assert file_path.exists()
    assert file_path.read_text(encoding="utf-8") == "nested"


def test_file_write_tool_overwrites_existing_file(tmp_path: Path) -> None:
    """应覆盖已有文件内容。"""
    file_path = tmp_path / "existing.txt"
    file_path.write_text("old content", encoding="utf-8")

    tool = FileWriteTool()
    result = _run(
        tool.execute({"path": str(file_path), "content": "new content"})
    )

    assert result.success is True
    assert file_path.read_text(encoding="utf-8") == "new content"


def test_file_write_tool_writes_chinese_without_garble(tmp_path: Path) -> None:
    """写入中文内容应无乱码。"""
    file_path = tmp_path / "chinese.txt"
    expected = "你好，世界。这是写入的中文内容。"

    tool = FileWriteTool()
    result = _run(
        tool.execute({"path": str(file_path), "content": expected})
    )

    assert result.success is True
    # 重新读取验证无乱码
    assert file_path.read_text(encoding="utf-8") == expected


def test_file_write_tool_risk_level_is_reversible() -> None:
    """FileWriteTool 风险等级应为 REVERSIBLE。"""
    assert FileWriteTool.risk_level == RiskLevel.REVERSIBLE


def test_file_write_tool_returns_size_metadata(tmp_path: Path) -> None:
    """返回的 metadata 应含 size 字段。"""
    file_path = tmp_path / "size.txt"
    content = "1234567890"  # 10 字符

    tool = FileWriteTool()
    result = _run(
        tool.execute({"path": str(file_path), "content": content})
    )

    assert result.metadata["size"] == 10


# ============================================================
# 集成测试：读 + 写
# ============================================================


def test_write_then_read_roundtrip(tmp_path: Path) -> None:
    """写入后再读取应得到带行号的内容。"""
    file_path = tmp_path / "roundtrip.txt"
    original = "round-trip 测试内容\n第二行"

    write_tool = FileWriteTool()
    read_tool = FileReadTool()

    _run(write_tool.execute({"path": str(file_path), "content": original}))
    result = _run(read_tool.execute({"path": str(file_path)}))

    assert result.success is True
    assert result.output == "1 | round-trip 测试内容\n2 | 第二行"


# ============================================================
# FileReadTool 增强测试：行号 / offset / limit / 大文件提示
# ============================================================


def test_file_read_line_numbers_right_aligned(tmp_path: Path) -> None:
    """行号应根据最大行号右对齐。"""
    file_path = tmp_path / "ten.txt"
    content = "\n".join(f"line{i}" for i in range(1, 11))  # 10 行
    file_path.write_text(content, encoding="utf-8")

    tool = FileReadTool()
    result = _run(tool.execute({"path": str(file_path)}))

    assert result.success is True
    lines = result.output.split("\n")
    assert len(lines) == 10
    # 10 行时宽度为 2：第一行 " 1 | line1"，第 10 行 "10 | line10"
    assert lines[0] == " 1 | line1"
    assert lines[9] == "10 | line10"


def test_file_read_offset_starts_at_specified_line(tmp_path: Path) -> None:
    """offset 参数从指定行开始读取。"""
    file_path = tmp_path / "five.txt"
    content = "\n".join(f"line{i}" for i in range(1, 6))  # 5 行
    file_path.write_text(content, encoding="utf-8")

    tool = FileReadTool()
    result = _run(tool.execute({"path": str(file_path), "offset": 3}))

    assert result.success is True
    lines = result.output.split("\n")
    # 从第 3 行开始，应返回 3 行（line3, line4, line5）
    assert len(lines) == 3
    assert lines[0] == "3 | line3"
    assert lines[2] == "5 | line5"


def test_file_read_limit_restricts_line_count(tmp_path: Path) -> None:
    """limit 参数限制返回行数。"""
    file_path = tmp_path / "five.txt"
    content = "\n".join(f"line{i}" for i in range(1, 6))  # 5 行
    file_path.write_text(content, encoding="utf-8")

    tool = FileReadTool()
    result = _run(tool.execute({"path": str(file_path), "limit": 2}))

    assert result.success is True
    lines = result.output.split("\n")
    assert len(lines) == 2
    assert lines[0] == "1 | line1"
    assert lines[1] == "2 | line2"


def test_file_read_offset_and_limit_together(tmp_path: Path) -> None:
    """offset + limit 组合使用。"""
    file_path = tmp_path / "ten.txt"
    content = "\n".join(f"line{i}" for i in range(1, 11))  # 10 行
    file_path.write_text(content, encoding="utf-8")

    tool = FileReadTool()
    result = _run(
        tool.execute({"path": str(file_path), "offset": 4, "limit": 3})
    )

    assert result.success is True
    lines = result.output.split("\n")
    # 从第 4 行开始取 3 行：line4, line5, line6
    assert len(lines) == 3
    assert lines[0] == " 4 | line4"
    assert lines[2] == " 6 | line6"


def test_file_read_offset_beyond_end_returns_empty(tmp_path: Path) -> None:
    """offset 超过文件行数应返回空内容但成功。"""
    file_path = tmp_path / "three.txt"
    content = "\n".join(f"line{i}" for i in range(1, 4))  # 3 行
    file_path.write_text(content, encoding="utf-8")

    tool = FileReadTool()
    result = _run(tool.execute({"path": str(file_path), "offset": 10}))

    assert result.success is True
    assert result.output == ""


def test_file_read_large_file_truncates_with_hint(tmp_path: Path) -> None:
    """超过阈值的大文件不指定 limit 时自动截断并提示。"""
    file_path = tmp_path / "large.txt"
    # 生成 2001 行（超过默认阈值 2000）
    content = "\n".join(f"line{i}" for i in range(1, 2002))
    file_path.write_text(content, encoding="utf-8")

    tool = FileReadTool()
    result = _run(tool.execute({"path": str(file_path)}))

    assert result.success is True
    output = result.output
    # 应包含截断提示
    assert "截断" in output or "limit" in output.lower()
    # 应只包含前 2000 行的行号
    lines = output.split("\n")
    # 提示行可能多出一行，但不应包含第 2001 行的内容
    assert all("2001" not in line or "截断" in line for line in lines)


def test_file_read_large_file_with_limit_no_truncation_hint(tmp_path: Path) -> None:
    """大文件指定 limit 时不触发截断提示。"""
    file_path = tmp_path / "large.txt"
    content = "\n".join(f"line{i}" for i in range(1, 2002))
    file_path.write_text(content, encoding="utf-8")

    tool = FileReadTool()
    result = _run(
        tool.execute({"path": str(file_path), "limit": 5})
    )

    assert result.success is True
    lines = result.output.split("\n")
    assert len(lines) == 5
    # 不应包含截断提示
    assert "截断" not in result.output


def test_file_read_metadata_includes_raw_content(tmp_path: Path) -> None:
    """metadata 应包含 raw_content（无行号的原始内容）。"""
    file_path = tmp_path / "two.txt"
    content = "first\nsecond"
    file_path.write_text(content, encoding="utf-8")

    tool = FileReadTool()
    result = _run(tool.execute({"path": str(file_path)}))

    assert result.success is True
    assert result.metadata.get("raw_content") == content


def test_file_read_schema_includes_offset_and_limit() -> None:
    """schema 应包含 offset 和 limit 参数。"""
    tool = FileReadTool()
    schema = tool.get_schema()
    params = schema["parameters"]["properties"]
    assert "offset" in params
    assert "limit" in params
