"""代码编辑工具：精确替换与多行编辑。

对应 spec SubTask 7.4：精确替换、多行编辑。

设计依据：
- T2 环境行动接口：工具允许编辑代码，改变外部环境
- 风险等级 REVERSIBLE：可通过版本控制恢复
- old_string 必须唯一存在，否则失败（T4 代码层校验，避免误改多处）
- UTF-8 编码强制，避免中文乱码
- 编辑前自动读取，编辑后自动写回，保证原子性
"""

from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any

from src.tools.base import RiskLevel, ToolBase, ToolResult


class FileEditTool(ToolBase):
    """文件编辑工具（三层容错）。

    通过 old_string -> new_string 的替换编辑文件，或用行号定位编辑区域。
    三层容错逐级降级，提升编辑成功率：
    1. 精确匹配：old_string 在文件中唯一存在时直接替换（默认路径）
    2. 模糊匹配：精确匹配失败时，忽略行尾空格与换行符差异重新查找
    3. 最近匹配提示：模糊匹配仍失败时，用 difflib 找到最相似段并提示

    另支持行号编辑模式：传入 start_line/end_line 时按行号定位修改区域，
    模型可用行号替代精确内容定位（适合大块替换）。
    风险等级：REVERSIBLE。

    参数：
    - path: 文件路径（必填）
    - new_string: 替换后的内容（必填）
    - old_string: 要替换的原文（match 模式必填，必须在文件中唯一存在）
    - start_line: 起始行号（1 索引，含，line-range 模式必填）
    - end_line: 结束行号（1 索引，含，line-range 模式必填）
    - encoding: 文件编码，默认 utf-8

    模式选择：
    - 提供 start_line 与 end_line → line-range 模式
    - 提供 old_string → match 模式（精确 → 模糊 → 最近匹配提示）
    - 两者都未提供 → 失败
    """

    name = "file_edit"
    description = (
        "编辑文件内容（三层容错：精确匹配 → 模糊匹配 → 行号编辑）。"
        "match 模式：old_string 必须在文件中唯一存在，精确匹配失败时自动尝试模糊匹配。"
        "line-range 模式：用 start_line/end_line 按行号定位修改区域。"
        "适用场景：修改已有文件。文件不存在时请改用 file_write 创建。"
    )
    parameters_schema = {
        "path": {
            "type": "string",
            "description": "文件路径（绝对或相对）",
            "required": True,
        },
        "new_string": {
            "type": "string",
            "description": "替换后的内容",
            "required": True,
        },
        "old_string": {
            "type": "string",
            "description": "要替换的原文（match 模式必填，必须在文件中唯一存在）",
            "required": False,
        },
        "start_line": {
            "type": "integer",
            "description": "起始行号（1 索引，含，line-range 模式必填）",
            "required": False,
        },
        "end_line": {
            "type": "integer",
            "description": "结束行号（1 索引，含，line-range 模式必填）",
            "required": False,
        },
        "encoding": {
            "type": "string",
            "description": "文件编码，默认 utf-8",
            "required": False,
        },
    }
    risk_level = RiskLevel.REVERSIBLE

    # 模糊匹配 / 最近匹配的最小相似度阈值
    FUZZY_MATCH_THRESHOLD: float = 0.6

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """执行文件编辑（三层容错）。

        Args:
            args: 含 path / new_string / old_string 或 start_line+end_line /
                encoding 的参数 dict。

        Returns:
            ToolResult，成功时 output 为替换摘要。
            失败时返回 failure_result，含 hint 与 suggestion 引导重试。
        """
        path = Path(args["path"])
        new_string: str = args["new_string"]
        old_string: str | None = args.get("old_string")
        start_line: int | None = args.get("start_line")
        end_line: int | None = args.get("end_line")
        encoding = args.get("encoding") or "utf-8"

        if not path.exists():
            return ToolResult.failure_result(
                f"文件不存在: {path}。如需创建新文件，请使用 file_write 工具。",
                exit_code=1,
                path=str(path),
                hint="use_file_write_to_create",
                retry_kind="deterministic",
            )
        if not path.is_file():
            return ToolResult.failure_result(
                f"路径不是文件: {path}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        # 读取文件内容
        try:
            content = path.read_text(encoding=encoding)
        except UnicodeDecodeError as error:
            return ToolResult.failure_result(
                f"文件编码解析失败: {error}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )
        except OSError as error:
            return ToolResult.failure_result(
                f"读取文件失败: {error}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        # 模式选择：line-range 优先于 match
        if start_line is not None and end_line is not None:
            return self._execute_line_range(
                path, content, new_string, start_line, end_line, encoding
            )
        if old_string is not None:
            return self._execute_match(
                path, content, old_string, new_string, encoding
            )
        return ToolResult.failure_result(
            "必须提供 old_string（match 模式）或 start_line+end_line（line-range 模式）",
            exit_code=1,
            path=str(path),
            retry_kind="deterministic",
        )

    # ------------------------------------------------------------
    # match 模式：精确 → 模糊 → 最近匹配提示
    # ------------------------------------------------------------

    def _execute_match(
        self,
        path: Path,
        content: str,
        old_string: str,
        new_string: str,
        encoding: str,
    ) -> ToolResult:
        """match 模式：精确匹配 → 模糊匹配 → 最近匹配提示。"""
        if not old_string:
            return ToolResult.failure_result(
                "old_string 不能为空",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        # Layer 0：精确匹配
        occurrence_count = content.count(old_string)
        if occurrence_count == 1:
            return self._apply_replace(
                path, content, old_string, new_string, encoding, "exact"
            )
        if occurrence_count > 1:
            return ToolResult.failure_result(
                f"old_string 在文件中出现 {occurrence_count} 次，必须唯一: {path}",
                exit_code=1,
                path=str(path),
                occurrence_count=occurrence_count,
                hint="expand_context_to_be_unique",
                retry_kind="deterministic",
            )

        # Layer 1：模糊匹配（忽略行尾空格与换行符差异）
        fuzzy_actual = self._fuzzy_match(content, old_string)
        if fuzzy_actual is not None:
            return self._apply_replace(
                path, content, fuzzy_actual, new_string, encoding, "fuzzy"
            )

        # Layer 2：最近匹配提示（difflib 找最相似段）
        suggestion = self._find_closest_segment(content, old_string)
        return ToolResult.failure_result(
            f"old_string 在文件中不存在: {path}。"
            f"精确与模糊匹配均失败。"
            f"请先用 file_read 读取文件当前内容，再基于实际内容指定 old_string。",
            exit_code=1,
            path=str(path),
            old_string_preview=old_string[:100],
            hint="read_file_first",
            suggestion=suggestion,
            match_mode="closest_match_hint",
            retry_kind="deterministic",
        )

    def _fuzzy_match(self, content: str, old_string: str) -> str | None:
        """模糊匹配：忽略行尾空格、换行符与缩进差异。

        按行比较 content 与 old_string，分两层匹配：
        1. rstrip 比较（忽略行尾空格与换行符差异）
        2. strip 比较（额外忽略行首缩进差异，如 Tab vs 空格、空格数量不同）

        第一层唯一匹配时直接返回；否则尝试第二层。
        唯一匹配时返回 content 中对应原文段（保留原始格式），否则返回 None。

        Args:
            content: 文件原文。
            old_string: 模型提供的待替换文本。

        Returns:
            content 中应被替换的原文段；未唯一匹配返回 None。
        """
        content_lines = content.splitlines(keepends=True)
        old_lines = old_string.splitlines(keepends=True)
        n = len(content_lines)
        m = len(old_lines)
        if m == 0 or m > n:
            return None

        # 第一层：行尾空白归一化比较（rstrip 同时去掉行尾换行符与空格）
        matches: list[int] = []
        for i in range(n - m + 1):
            if all(
                content_lines[i + j].rstrip() == old_lines[j].rstrip()
                for j in range(m)
            ):
                matches.append(i)

        if len(matches) == 1:
            start_idx = matches[0]
            return "".join(content_lines[start_idx : start_idx + m])

        if len(matches) > 1:
            return None

        # 第二层：整行 strip 比较（额外忽略行首缩进差异）
        # 模型凭记忆写 old_string 时，缩进（Tab vs 空格、空格数量）容易不一致，
        # strip 比较能容忍这类差异，提高编辑成功率
        strip_matches: list[int] = []
        for i in range(n - m + 1):
            if all(
                content_lines[i + j].strip() == old_lines[j].strip()
                for j in range(m)
            ):
                strip_matches.append(i)

        if len(strip_matches) == 1:
            start_idx = strip_matches[0]
            return "".join(content_lines[start_idx : start_idx + m])

        return None

    def _find_closest_segment(self, content: str, old_string: str) -> str:
        """用 difflib 找到与 old_string 最相似的文件内容段（作为提示）。

        以 old_string 首行（去空白）为锚点，在 content 行中找相似度最高的位置，
        返回该位置起、与 old_string 等行数的窗口内容，供模型参考。

        Args:
            content: 文件原文。
            old_string: 模型提供的待替换文本。

        Returns:
            最相似段的文本；相似度过低时返回空字符串。
        """
        content_lines = content.splitlines()
        old_lines = old_string.splitlines()
        if not old_lines or not content_lines:
            return ""

        first_old = old_lines[0].strip()
        best_idx = -1
        best_ratio = 0.0
        for i, line in enumerate(content_lines):
            ratio = difflib.SequenceMatcher(
                None, line.strip(), first_old
            ).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_idx = i

        if best_idx < 0 or best_ratio < self.FUZZY_MATCH_THRESHOLD:
            return ""

        window_size = len(old_lines)
        end_idx = min(len(content_lines), best_idx + window_size)
        return "\n".join(content_lines[best_idx:end_idx])

    def _apply_replace(
        self,
        path: Path,
        content: str,
        actual_old: str,
        new_string: str,
        encoding: str,
        match_mode: str,
    ) -> ToolResult:
        """执行替换并写回文件。

        Args:
            path: 文件路径。
            content: 原文件内容。
            actual_old: 实际应被替换的原文段（精确或模糊匹配结果）。
            new_string: 替换后的内容。
            encoding: 文件编码。
            match_mode: 匹配模式标识（exact / fuzzy）。
        """
        new_content = content.replace(actual_old, new_string, 1)
        try:
            path.write_text(new_content, encoding=encoding)
        except OSError as error:
            return ToolResult.failure_result(
                f"写入文件失败: {error}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        return ToolResult.success_result(
            f"已替换 1 处（{len(actual_old)} 字符 -> {len(new_string)} 字符，{match_mode}）: {path}",
            path=str(path),
            encoding=encoding,
            old_length=len(actual_old),
            new_length=len(new_string),
            match_mode=match_mode,
        )

    # ------------------------------------------------------------
    # line-range 模式：按行号定位修改区域
    # ------------------------------------------------------------

    def _execute_line_range(
        self,
        path: Path,
        content: str,
        new_string: str,
        start_line: int,
        end_line: int,
        encoding: str,
    ) -> ToolResult:
        """line-range 模式：按行号替换 [start_line, end_line] 为 new_string。

        行号 1 索引、含两端。new_string 原样插入该位置（不自动补换行符）。
        """
        if start_line < 1:
            return ToolResult.failure_result(
                f"start_line 必须 >= 1，收到 {start_line}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )
        if end_line < start_line:
            return ToolResult.failure_result(
                f"end_line({end_line}) 不能小于 start_line({start_line})",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        lines = content.splitlines(keepends=True)
        total = len(lines)
        # 1 索引转 0 索引切片：[start_line-1, end_line)
        start_idx = start_line - 1
        end_idx = end_line
        if start_idx >= total:
            return ToolResult.failure_result(
                f"start_line({start_line}) 超出文件总行数({total})",
                exit_code=1,
                path=str(path),
                total_lines=total,
                retry_kind="deterministic",
            )
        if end_idx > total:
            return ToolResult.failure_result(
                f"end_line({end_line}) 超出文件总行数({total})",
                exit_code=1,
                path=str(path),
                total_lines=total,
                retry_kind="deterministic",
            )

        replaced_lines = end_line - start_line + 1
        new_content = (
            "".join(lines[:start_idx]) + new_string + "".join(lines[end_idx:])
        )
        try:
            path.write_text(new_content, encoding=encoding)
        except OSError as error:
            return ToolResult.failure_result(
                f"写入文件失败: {error}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        return ToolResult.success_result(
            f"已替换第 {start_line}-{end_line} 行（{replaced_lines} 行 -> {len(new_string)} 字符）: {path}",
            path=str(path),
            encoding=encoding,
            start_line=start_line,
            end_line=end_line,
            replaced_lines=replaced_lines,
            new_length=len(new_string),
            match_mode="line_range",
        )


class FileMultiEditTool(ToolBase):
    """文件批量编辑工具。

    在一次调用中对同一文件执行多处精确替换。
    每处替换的 old_string 必须在当前内容中唯一存在。
    替换按顺序执行，前一处替换会影响后一处的匹配范围。
    风险等级：REVERSIBLE。

    参数：
    - path: 文件路径（必填）
    - edits: 替换列表，每项含 old_string 与 new_string（必填）
    - encoding: 文件编码，默认 utf-8
    """

    name = "file_multi_edit"
    description = "对同一文件执行多处精确替换（每处 old_string 必须唯一）"
    parameters_schema = {
        "path": {
            "type": "string",
            "description": "文件路径（绝对或相对）",
            "required": True,
        },
        "edits": {
            "type": "array",
            "description": "替换列表，每项含 old_string 与 new_string",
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
        """执行多处精确替换。

        Args:
            args: 含 path / edits / encoding 的参数 dict。

        Returns:
            ToolResult，成功时 output 为替换摘要。
            任一处替换失败则全部回滚（不写文件）。
        """
        path = Path(args["path"])
        edits_raw: list = args["edits"]
        encoding = args.get("encoding") or "utf-8"

        if not path.exists():
            return ToolResult.failure_result(
                f"文件不存在: {path}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )
        if not edits_raw:
            return ToolResult.failure_result(
                "edits 列表不能为空",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        # 读取文件内容
        try:
            content = path.read_text(encoding=encoding)
        except UnicodeDecodeError as error:
            return ToolResult.failure_result(
                f"文件编码解析失败: {error}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )
        except OSError as error:
            return ToolResult.failure_result(
                f"读取文件失败: {error}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        # 逐个校验并执行替换（先全部校验，再写文件，保证原子性）
        new_content = content
        applied_count = 0
        for index, edit in enumerate(edits_raw):
            if not isinstance(edit, dict):
                return ToolResult.failure_result(
                    f"第 {index + 1} 处编辑不是 dict",
                    exit_code=1,
                    path=str(path),
                    retry_kind="deterministic",
                )
            old_string = edit.get("old_string")
            new_string = edit.get("new_string")
            if not old_string:
                return ToolResult.failure_result(
                    f"第 {index + 1} 处编辑的 old_string 为空",
                    exit_code=1,
                    path=str(path),
                    retry_kind="deterministic",
                )
            if new_string is None:
                return ToolResult.failure_result(
                    f"第 {index + 1} 处编辑缺少 new_string",
                    exit_code=1,
                    path=str(path),
                    retry_kind="deterministic",
                )

            occurrence_count = new_content.count(old_string)
            if occurrence_count == 0:
                return ToolResult.failure_result(
                    f"第 {index + 1} 处编辑的 old_string 不存在",
                    exit_code=1,
                    path=str(path),
                    edit_index=index,
                    retry_kind="deterministic",
                )
            if occurrence_count > 1:
                return ToolResult.failure_result(
                    f"第 {index + 1} 处编辑的 old_string 出现 {occurrence_count} 次，必须唯一",
                    exit_code=1,
                    path=str(path),
                    edit_index=index,
                    occurrence_count=occurrence_count,
                    hint="expand_context_to_be_unique",
                    retry_kind="deterministic",
                )

            new_content = new_content.replace(old_string, new_string, 1)
            applied_count += 1

        # 全部校验通过后写回文件
        try:
            path.write_text(new_content, encoding=encoding)
        except OSError as error:
            return ToolResult.failure_result(
                f"写入文件失败: {error}",
                exit_code=1,
                path=str(path),
                retry_kind="deterministic",
            )

        return ToolResult.success_result(
            f"已替换 {applied_count} 处: {path}",
            path=str(path),
            encoding=encoding,
            applied_count=applied_count,
        )
