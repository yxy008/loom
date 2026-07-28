"""GrepTool 上下文行与二进制文件检测测试用例。

覆盖 3.3 优化项：
- -A/-B/-C 上下文行参数：匹配行前后返回 N 行上下文
- 二进制文件检测：magic bytes（\x00）与扩展名黑名单，跳过非文本文件

设计依据：
- 上下文行用 - 分隔（区别于匹配行的 :），与 ripgrep 格式一致
- 二进制检测不抛异常，静默跳过
- 默认无上下文，保持向后兼容
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from src.tools.search import GrepTool


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ============================================================
# 测试夹具
# ============================================================


@pytest.fixture
def context_root(tmp_path: Path) -> Path:
    """构造含多行内容的测试目录。"""
    # 文本文件：含两个匹配行
    (tmp_path / "target.py").write_text(
        "line1\nline2\nMATCH_HERE\nline4\nline5\nMATCH_AGAIN\nline7\n",
        encoding="utf-8",
    )
    # 二进制文件：含 \x00 magic bytes
    (tmp_path / "binary.bin").write_bytes(
        b"\x00\x01\x02MATCH_HERE\x00\x00"
    )
    # 图片文件：扩展名黑名单
    (tmp_path / "image.png").write_bytes(
        b"\x89PNG\r\n\x1a\nMATCH_HERE"
    )
    return tmp_path


# ============================================================
# 上下文行参数测试
# ============================================================


class TestGrepContextLines:
    """GrepTool -A/-B/-C 上下文行参数。"""

    def test_after_context(self, context_root: Path) -> None:
        """after_context 应返回匹配行后的 N 行上下文。"""
        tool = GrepTool()
        result = _run(
            tool.execute(
                {
                    "pattern": "MATCH_HERE",
                    "path": str(context_root),
                    "after_context": 1,
                }
            )
        )
        assert result.success is True
        # 应含匹配行和下一行（line4）
        assert "MATCH_HERE" in result.output
        assert "line4" in result.output

    def test_before_context(self, context_root: Path) -> None:
        """before_context 应返回匹配行前的 N 行上下文。"""
        tool = GrepTool()
        result = _run(
            tool.execute(
                {
                    "pattern": "MATCH_HERE",
                    "path": str(context_root),
                    "before_context": 1,
                }
            )
        )
        assert result.success is True
        assert "MATCH_HERE" in result.output
        # 前一行是 line2
        assert "line2" in result.output

    def test_context_both_directions(self, context_root: Path) -> None:
        """context 应同时返回前后 N 行上下文。"""
        tool = GrepTool()
        result = _run(
            tool.execute(
                {
                    "pattern": "MATCH_HERE",
                    "path": str(context_root),
                    "context": 1,
                }
            )
        )
        assert result.success is True
        # 前后各 1 行
        assert "line2" in result.output  # before
        assert "MATCH_HERE" in result.output
        assert "line4" in result.output  # after

    def test_context_line_uses_dash_separator(
        self, context_root: Path
    ) -> None:
        """上下文行应用 - 分隔（区别于匹配行的 :）。"""
        tool = GrepTool()
        result = _run(
            tool.execute(
                {
                    "pattern": "MATCH_HERE",
                    "path": str(context_root),
                    "after_context": 1,
                }
            )
        )
        assert result.success is True
        lines = result.output.splitlines()
        # 匹配行含 : 分隔符
        match_lines = [
            l for l in lines if "MATCH_HERE" in l and ":" in l
        ]
        assert len(match_lines) >= 1
        # 上下文行（line4）含 - 分隔符
        ctx_lines = [l for l in lines if "line4" in l and "-" in l]
        assert len(ctx_lines) >= 1

    def test_no_context_by_default(self, context_root: Path) -> None:
        """无上下文参数时只返回匹配行（向后兼容）。"""
        tool = GrepTool()
        result = _run(
            tool.execute(
                {"pattern": "MATCH_HERE", "path": str(context_root)}
            )
        )
        assert result.success is True
        assert "MATCH_HERE" in result.output
        # 不应含上下文行
        assert "line2" not in result.output
        assert "line4" not in result.output

    def test_context_overrides_before_after(self, context_root: Path) -> None:
        """context > 0 时覆盖 before/after_context。"""
        tool = GrepTool()
        result = _run(
            tool.execute(
                {
                    "pattern": "MATCH_HERE",
                    "path": str(context_root),
                    "before_context": 0,
                    "after_context": 0,
                    "context": 2,
                }
            )
        )
        assert result.success is True
        # context=2 应返回前后各 2 行
        assert "line1" in result.output  # before 2 行
        assert "line2" in result.output
        assert "MATCH_HERE" in result.output
        assert "line4" in result.output  # after 2 行
        assert "line5" in result.output

    def test_context_at_file_boundary(self, tmp_path: Path) -> None:
        """匹配在文件首行时，before_context 不越界。"""
        (tmp_path / "first.py").write_text(
            "MATCH_AT_TOP\nline2\nline3\n", encoding="utf-8"
        )
        tool = GrepTool()
        result = _run(
            tool.execute(
                {
                    "pattern": "MATCH_AT_TOP",
                    "path": str(tmp_path),
                    "before_context": 3,
                }
            )
        )
        assert result.success is True
        assert "MATCH_AT_TOP" in result.output
        # 不应崩溃，且不含负行号或空行


# ============================================================
# 二进制文件检测测试
# ============================================================


class TestGrepBinaryDetection:
    """GrepTool 二进制文件检测。"""

    def test_skip_binary_by_magic_bytes(
        self, context_root: Path
    ) -> None:
        """含 \\x00 magic bytes 的文件应被跳过。"""
        tool = GrepTool()
        result = _run(
            tool.execute(
                {"pattern": "MATCH_HERE", "path": str(context_root)}
            )
        )
        assert result.success is True
        # binary.bin 含 MATCH_HERE 但应被跳过
        assert "binary.bin" not in result.output
        # 只在 target.py 中匹配
        assert "target.py" in result.output

    def test_skip_binary_by_extension(
        self, context_root: Path
    ) -> None:
        """扩展名在黑名单中的文件应被跳过。"""
        tool = GrepTool()
        result = _run(
            tool.execute(
                {"pattern": "MATCH_HERE", "path": str(context_root)}
            )
        )
        assert result.success is True
        assert "image.png" not in result.output

    def test_binary_detection_is_silent(
        self, context_root: Path
    ) -> None:
        """跳过二进制文件不应导致失败。"""
        tool = GrepTool()
        result = _run(
            tool.execute(
                {"pattern": "MATCH_HERE", "path": str(context_root)}
            )
        )
        # 整体搜索应成功（不因二进制文件失败）
        assert result.success is True
        assert result.metadata["match_count"] >= 1

    def test_pyc_file_skipped(self, tmp_path: Path) -> None:
        """pyc 文件应被扩展名黑名单跳过。"""
        (tmp_path / "module.pyc").write_bytes(
            b"\x00\x00\x00\x00MATCH_HERE\x00"
        )
        (tmp_path / "real.py").write_text(
            "MATCH_HERE\n", encoding="utf-8"
        )
        tool = GrepTool()
        result = _run(
            tool.execute(
                {"pattern": "MATCH_HERE", "path": str(tmp_path)}
            )
        )
        assert result.success is True
        assert "module.pyc" not in result.output
        assert "real.py" in result.output
