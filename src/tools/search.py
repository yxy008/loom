"""代码搜索工具：Grep 与 Glob 封装。

对应 spec SubTask 7.3：Grep、Glob 封装。

设计依据：
- 风险等级 READONLY：搜索操作无副作用
- 用 Python re 与 pathlib 实现，不依赖外部 ripgrep，保证跨平台
- UTF-8 读取文件，避免中文乱码
- 结果数量受限，避免超大仓库返回过多内容
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from src.tools.base import RiskLevel, ToolBase, ToolResult


class GrepTool(ToolBase):
    """内容搜索工具。

    用正则表达式搜索文件内容，返回匹配的文件名、行号与匹配行。
    支持 -A/-B/-C 上下文行参数，让模型看到匹配位置的上下文。
    自动跳过二进制文件（magic bytes 检测 + 扩展名黑名单）。
    风险等级：READONLY。

    参数：
    - pattern: 正则表达式（必填）
    - path: 搜索根目录，默认当前目录
    - glob_pattern: 文件名过滤 glob，默认搜索所有文件
    - max_results: 最大匹配数，默认 100
    - before_context: 匹配行前显示的上下文行数（-B），默认 0
    - after_context: 匹配行后显示的上下文行数（-A），默认 0
    - context: 匹配行前后均显示的上下文行数（-C），优先级高于
        before/after_context，大于 0 时覆盖两者
    """

    name = "grep"
    description = "用正则表达式搜索文件内容，返回匹配的文件名、行号与匹配行"
    parameters_schema = {
        "pattern": {
            "type": "string",
            "description": "正则表达式",
            "required": True,
        },
        "path": {
            "type": "string",
            "description": "搜索根目录，默认当前目录",
            "required": False,
        },
        "glob_pattern": {
            "type": "string",
            "description": "文件名过滤 glob（如 *.py），默认搜索所有文件",
            "required": False,
        },
        "max_results": {
            "type": "integer",
            "description": "最大匹配数，默认 100",
            "required": False,
        },
        "before_context": {
            "type": "integer",
            "description": "匹配行前显示的上下文行数（-B），默认 0",
            "required": False,
        },
        "after_context": {
            "type": "integer",
            "description": "匹配行后显示的上下文行数（-A），默认 0",
            "required": False,
        },
        "context": {
            "type": "integer",
            "description": "匹配行前后均显示的上下文行数（-C），大于 0 时覆盖 before/after",
            "required": False,
        },
    }
    risk_level = RiskLevel.READONLY

    # 默认最大结果数
    DEFAULT_MAX_RESULTS: int = 100

    # 跳过的目录名（避免搜索 .git / __pycache__ 等）
    SKIP_DIRS: frozenset[str] = frozenset(
        {".git", "__pycache__", ".venv", "node_modules", ".demo_runs"}
    )

    # 二进制文件扩展名黑名单（跳过非文本文件）
    BINARY_EXTENSIONS: frozenset[str] = frozenset(
        {
            ".pyc", ".pyo", ".so", ".dll", ".exe", ".bin", ".dat",
            ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp",
            ".pdf", ".zip", ".gz", ".tar", ".tgz", ".7z", ".rar",
            ".class", ".wasm", ".mp3", ".mp4", ".avi", ".mov", ".mkv",
            ".woff", ".woff2", ".ttf", ".otf", ".eot", ".jar", ".war",
        }
    )

    # 二进制检测读取的头部字节数
    _BINARY_CHECK_BYTES: int = 1024

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """搜索文件内容。

        支持 -A/-B/-C 上下文行参数：匹配行前后返回 N 行上下文，
        上下文行用 - 分隔（区别于匹配行的 :），与 ripgrep 格式一致。
        自动跳过二进制文件（扩展名黑名单 + magic bytes 检测）。

        Args:
            args: 含 pattern / path / glob_pattern / max_results /
                before_context / after_context / context 的参数 dict。

        Returns:
            ToolResult，output 为格式化的匹配结果文本。
        """
        root_path = Path(args.get("path") or ".")

        if not root_path.exists():
            return ToolResult.failure_result(
                f"搜索路径不存在: {root_path}",
                exit_code=1,
                path=str(root_path),
                retry_kind="deterministic",
            )

        pattern_str: str = args["pattern"]
        glob_pattern: str | None = args.get("glob_pattern")
        max_results = int(
            args.get("max_results") or self.DEFAULT_MAX_RESULTS
        )

        # 上下文行参数：context > 0 时覆盖 before/after
        context = int(args.get("context") or 0)
        if context > 0:
            before_ctx = context
            after_ctx = context
        else:
            before_ctx = int(args.get("before_context") or 0)
            after_ctx = int(args.get("after_context") or 0)

        try:
            regex = re.compile(pattern_str)
        except re.error as error:
            return ToolResult.failure_result(
                f"正则表达式无效: {error}",
                exit_code=1,
                pattern=pattern_str,
                retry_kind="deterministic",
            )

        matches: list[str] = []
        match_count = 0

        for file_path in self._iter_files(root_path, glob_pattern):
            if match_count >= max_results:
                break
            # 二进制文件检测：跳过非文本文件
            if self._is_binary(file_path):
                continue
            try:
                content = file_path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                # 跳过无法解码或无权限的文件
                continue

            lines = content.splitlines()
            total = len(lines)
            for line_no, line in enumerate(lines, start=1):
                if regex.search(line):
                    # 输出 before 上下文行（用 - 分隔）
                    if before_ctx > 0:
                        start_idx = max(0, line_no - 1 - before_ctx)
                        for i in range(start_idx, line_no - 1):
                            matches.append(
                                f"{file_path}-{i + 1}- {lines[i]}"
                            )
                    # 输出匹配行（用 : 分隔）
                    matches.append(f"{file_path}:{line_no}: {line}")
                    match_count += 1
                    # 输出 after 上下文行（用 - 分隔）
                    if after_ctx > 0:
                        end_idx = min(total, line_no + after_ctx)
                        for i in range(line_no, end_idx):
                            matches.append(
                                f"{file_path}-{i + 1}- {lines[i]}"
                            )
                    if match_count >= max_results:
                        break

        if not matches:
            return ToolResult.success_result(
                "无匹配结果",
                pattern=pattern_str,
                path=str(root_path),
                match_count=0,
            )

        output = "\n".join(matches)
        return ToolResult.success_result(
            output,
            pattern=pattern_str,
            path=str(root_path),
            match_count=match_count,
            truncated=match_count >= max_results,
        )

    @classmethod
    def _is_binary(cls, file_path: Path) -> bool:
        """检测文件是否为二进制（应跳过）。

        两层检测：
        1. 扩展名黑名单（.pyc/.png/.pdf 等）直接判定为二进制
        2. 读取头部 1024 字节，含 \\x00 视为二进制（magic bytes 检测）

        Args:
            file_path: 待检测的文件路径。

        Returns:
            True 表示是二进制文件应跳过，False 表示是文本文件。
        """
        # 扩展名黑名单
        if file_path.suffix.lower() in cls.BINARY_EXTENSIONS:
            return True
        # magic bytes 检测：读取头部，含 \x00 视为二进制
        try:
            with file_path.open("rb") as f:
                chunk = f.read(cls._BINARY_CHECK_BYTES)
        except OSError:
            # 无法读取的文件视为二进制跳过
            return True
        return b"\x00" in chunk

    def _iter_files(self, root: Path, glob_pattern: str | None):
        """遍历目录下的文件，跳过 SKIP_DIRS。

        Args:
            root: 根目录。
            glob_pattern: 可选的文件名过滤 glob。

        Yields:
            匹配的文件路径。
        """
        for path in root.rglob("*"):
            # 跳过指定目录
            if any(part in self.SKIP_DIRS for part in path.parts):
                continue
            if not path.is_file():
                continue
            if glob_pattern and not path.match(glob_pattern):
                continue
            yield path


class GlobTool(ToolBase):
    """文件名匹配工具。

    用 glob 模式匹配文件路径，返回匹配的文件列表。
    风险等级：READONLY。

    参数：
    - pattern: glob 模式（必填，如 **/*.py）
    - path: 搜索根目录，默认当前目录
    """

    name = "glob"
    description = "用 glob 模式匹配文件路径，返回匹配的文件列表"
    parameters_schema = {
        "pattern": {
            "type": "string",
            "description": "glob 模式（如 **/*.py）",
            "required": True,
        },
        "path": {
            "type": "string",
            "description": "搜索根目录，默认当前目录",
            "required": False,
        },
        "max_results": {
            "type": "integer",
            "description": "最大返回数，默认 100",
            "required": False,
        },
    }
    risk_level = RiskLevel.READONLY

    DEFAULT_MAX_RESULTS: int = 100
    SKIP_DIRS: frozenset[str] = frozenset(
        {".git", "__pycache__", ".venv", "node_modules", ".demo_runs"}
    )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """匹配文件路径。

        Args:
            args: 含 pattern / path / max_results 的参数 dict。

        Returns:
            ToolResult，output 为匹配的文件路径列表（每行一个）。
        """
        root_path = Path(args.get("path") or ".")

        if not root_path.exists():
            return ToolResult.failure_result(
                f"搜索路径不存在: {root_path}",
                exit_code=1,
                path=str(root_path),
                retry_kind="deterministic",
            )

        pattern: str = args["pattern"]
        max_results = int(
            args.get("max_results") or self.DEFAULT_MAX_RESULTS
        )

        matched: list[str] = []
        for path in root_path.glob(pattern):
            # 跳过指定目录下的文件
            if any(part in self.SKIP_DIRS for part in path.parts):
                continue
            if not path.is_file():
                continue
            matched.append(str(path))
            if len(matched) >= max_results:
                break

        if not matched:
            return ToolResult.success_result(
                "无匹配文件",
                pattern=pattern,
                path=str(root_path),
                match_count=0,
            )

        output = "\n".join(matched)
        return ToolResult.success_result(
            output,
            pattern=pattern,
            path=str(root_path),
            match_count=len(matched),
            truncated=len(matched) >= max_results,
        )
