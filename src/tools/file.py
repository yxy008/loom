"""文件读写工具。

对应 spec SubTask 7.2：读、写，带 UTF-8 编码处理。

设计依据：
- T2 环境行动接口：工具允许读写文件，改变外部环境
- 读工具风险等级 READONLY，写工具风险等级 REVERSIBLE
- UTF-8 编码由代码强制（T4），避免中文乱码
- 文件不存在等错误转为 ToolResult.failure_result，不抛异常
- FileReadTool 支持行号显示、offset/limit 部分读取、大文件自动截断提示
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.tools.base import RiskLevel, ToolBase, ToolResult


# 大文件阈值：超过此行数且未指定 limit 时自动截断并提示
_LARGE_FILE_THRESHOLD = 2000


class FileReadTool(ToolBase):
    """文件读取工具。

    使用 UTF-8 编码读取文件内容，输出自动添加行号前缀。
    支持 offset（起始行，1-based）和 limit（行数）参数部分读取。
    超过 _LARGE_FILE_THRESHOLD 行的大文件未指定 limit 时自动截断并提示。
    风险等级：READONLY。
    """

    name = "file_read"
    description = "读取文件内容（UTF-8 编码，带行号，支持 offset/limit 部分读取）"
    parameters_schema = {
        "path": {
            "type": "string",
            "description": "文件路径（绝对或相对）",
            "required": True,
        },
        "encoding": {
            "type": "string",
            "description": "文件编码，默认 utf-8",
            "required": False,
        },
        "offset": {
            "type": "integer",
            "description": "起始行号（1-based，默认 1）",
            "required": False,
        },
        "limit": {
            "type": "integer",
            "description": "返回的最大行数（默认全部，超过阈值时自动截断）",
            "required": False,
        },
    }
    risk_level = RiskLevel.READONLY

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """读取文件内容。

        Args:
            args: 含 path / encoding / offset / limit 的参数 dict。

        Returns:
            ToolResult，成功时 output 为带行号前缀的文件内容。
            metadata 包含 raw_content（无行号的显示部分内容）、
            size（全文字符数）、total_lines（全文行数）、truncated（是否截断）。
            文件不存在或读取失败返回 failure_result。
        """
        path = Path(args["path"])
        encoding = args.get("encoding") or "utf-8"
        offset = args.get("offset")
        limit = args.get("limit")

        if not path.exists():
            return ToolResult.failure_result(
                f"文件不存在: {path}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )
        if not path.is_file():
            return ToolResult.failure_result(
                f"路径不是文件: {path}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        try:
            content = path.read_text(encoding=encoding)
        except UnicodeDecodeError as error:
            return ToolResult.failure_result(
                f"文件编码解析失败（尝试用 {encoding} 解码）: {error}",
                exit_code=1,
                path=str(path),
                encoding=encoding,
                retry_kind="deterministic",
            )
        except OSError as error:
            return ToolResult.failure_result(
                f"读取文件失败: {error}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        # 按行切分（splitlines 丢掉末尾空行，符合"行"的语义）
        all_lines = content.splitlines()
        total_lines = len(all_lines)
        size = len(content)

        # 规范化 offset：1-based，默认 1，小于 1 视为 1
        start = 1 if offset is None else int(offset)
        if start < 1:
            start = 1
        slice_start = start - 1

        # 计算实际取出的行切片
        if slice_start >= total_lines:
            # offset 超过文件行数：返回空内容但成功
            displayed_lines: list[str] = []
            truncated = False
        elif limit is not None:
            # 指定 limit：按 limit 截取，不触发大文件截断提示
            end = slice_start + int(limit)
            displayed_lines = all_lines[slice_start:end]
            truncated = False
        elif total_lines > _LARGE_FILE_THRESHOLD:
            # 未指定 limit 且大文件：截断到前 _LARGE_FILE_THRESHOLD 行
            available_from_offset = total_lines - slice_start
            if available_from_offset > _LARGE_FILE_THRESHOLD:
                displayed_lines = all_lines[
                    slice_start : slice_start + _LARGE_FILE_THRESHOLD
                ]
                truncated = True
            else:
                displayed_lines = all_lines[slice_start:]
                truncated = False
        else:
            displayed_lines = all_lines[slice_start:]
            truncated = False

        # 行号宽度基于文件总行数（保证全文行号对齐）
        width = len(str(total_lines)) if total_lines > 0 else 1

        # 构建带行号的输出
        numbered_lines: list[str] = []
        for idx, line in enumerate(displayed_lines):
            line_no = slice_start + idx + 1
            numbered_lines.append(f"{line_no:>{width}} | {line}")

        raw_content = "\n".join(displayed_lines)
        output = "\n".join(numbered_lines)

        if truncated:
            hint = (
                f"\n[文件较大（共 {total_lines} 行），已截断显示前 "
                f"{_LARGE_FILE_THRESHOLD} 行，使用 offset/limit 参数读取剩余部分]"
            )
            output = output + hint

        return ToolResult.success_result(
            output,
            path=str(path),
            encoding=encoding,
            size=size,
            total_lines=total_lines,
            raw_content=raw_content,
            truncated=truncated,
        )


class FileWriteTool(ToolBase):
    """文件写入工具。

    使用 UTF-8 编码写入文件内容，自动创建父目录。
    风险等级：REVERSIBLE（可通过版本控制恢复）。
    """

    name = "file_write"
    description = (
        "创建新文件并写入完整内容（UTF-8 编码，自动创建父目录）。"
        "如需修改已有文件，请改用 file_edit。"
        "写入大文件时请确保内容完整，不要生成截断或占位代码。"
    )
    parameters_schema = {
        "path": {
            "type": "string",
            "description": "文件路径（绝对或相对）",
            "required": True,
        },
        "content": {
            "type": "string",
            "description": "要写入的内容",
            "required": True,
        },
        "encoding": {
            "type": "string",
            "description": "文件编码，默认 utf-8",
            "required": False,
        },
    }
    risk_level = RiskLevel.REVERSIBLE

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """写入文件内容。

        Args:
            args: 含 path / content / encoding 的参数 dict。

        Returns:
            ToolResult，成功时 output 为写入的字符数。
        """
        path = Path(args["path"])
        content: str = args["content"]
        encoding = args.get("encoding") or "utf-8"

        # 自动创建父目录
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            return ToolResult.failure_result(
                f"创建父目录失败: {error}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        try:
            path.write_text(content, encoding=encoding)
        except OSError as error:
            return ToolResult.failure_result(
                f"写入文件失败: {error}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        return ToolResult.success_result(
            f"已写入 {len(content)} 字符到 {path}",
            path=str(path),
            encoding=encoding,
            size=len(content),
        )
