"""独立验收机制。

对应 spec SubTask 17.1：实现独立验收机制（运行测试、状态断言，不依赖模型自述）。

设计依据：
- T4 独立控制：验收由代码执行，不依赖模型自觉
- 不依赖模型自述：模型说"完成"不算数，必须运行测试/断言核对
- 验收器可组合：每种 verifier 类型对应一个验收器，按契约描述分发
- 错误不抛上层：验收失败转为未通过状态，不抛异常

验收器类型（与 AcceptanceCriteria.verifier 对应）：
- test:     运行测试命令（如 pytest）
- lint:     运行静态检查（如 pyright）
- assertion: 运行状态断言（如文件存在、内容匹配）
- manual:   手动验收（默认未通过，需人工确认）

AcceptanceVerifierImpl 实现 agent/loop.py 的 AcceptanceVerifier 接口，
通过 VerifierRegistry 按 verifier 类型分发到具体验收器。
"""

from __future__ import annotations

import asyncio
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

from src.agent.loop import AcceptanceVerifier
from src.contract.types import AcceptanceCriteria, TaskContract


# ============================================================
# 验收结果数据结构
# ============================================================


@dataclass
class VerificationResult:
    """单条验收标准的核对结果。

    属性说明：
    - criteria_description: 验收标准描述
    - verifier: 验收方式（test/lint/assertion/manual）
    - passed: 是否通过
    - evidence: 证据（如测试输出摘要、断言结果）
    - failure_reason: 失败原因（未通过时填写）
    - duration_seconds: 验收耗时
    """

    criteria_description: str
    verifier: str
    passed: bool = False
    evidence: str = ""
    failure_reason: str | None = None
    duration_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "criteria_description": self.criteria_description,
            "verifier": self.verifier,
            "passed": self.passed,
            "evidence": self.evidence,
            "failure_reason": self.failure_reason,
            "duration_seconds": self.duration_seconds,
        }


# ============================================================
# 验收器协议
# ============================================================


@runtime_checkable
class CriteriaVerifier(Protocol):
    """单条验收标准的验收器协议。

    所有具体验收器（TestRunner / LintRunner / AssertionChecker）实现此协议。
    输入 AcceptanceCriteria，输出 VerificationResult。
    """

    async def verify(self, criteria: AcceptanceCriteria) -> VerificationResult:
        """核对单条验收标准。

        Args:
            criteria: 待核对的验收标准。

        Returns:
            VerificationResult 核对结果。
        """
        ...


# ============================================================
# 命令运行器：基础工具
# ============================================================


class CommandRunner:
    """命令运行器：执行 shell 命令并捕获结果。

    TestRunner 和 LintRunner 的基础工具。
    使用 asyncio.create_subprocess_exec 执行命令，支持超时。

    属性说明：
    - default_timeout: 默认超时（秒）
    - default_cwd: 默认工作目录
    """

    def __init__(
        self,
        *,
        default_timeout: float = 120.0,
        default_cwd: str | Path | None = None,
    ) -> None:
        """初始化命令运行器。

        Args:
            default_timeout: 默认超时时间（秒）。
            default_cwd: 默认工作目录。
        """
        self._default_timeout = default_timeout
        self._default_cwd = str(default_cwd) if default_cwd else None

    async def run(
        self,
        command: list[str],
        *,
        timeout: float | None = None,
        cwd: str | None = None,
    ) -> tuple[int, str, str, float]:
        """执行命令并返回结果。

        Args:
            command: 命令与参数列表（如 ["pytest", "-v"]）。
            timeout: 超时时间，None 时用默认值。
            cwd: 工作目录，None 时用默认值。

        Returns:
            (exit_code, stdout, stderr, duration_seconds) 元组。
            命令异常或超时返回非零 exit_code。
        """
        actual_timeout = timeout if timeout is not None else self._default_timeout
        actual_cwd = cwd or self._default_cwd

        import time

        start = time.monotonic()
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=actual_cwd,
            )
            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    process.communicate(), timeout=actual_timeout
                )
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
                duration = time.monotonic() - start
                return -1, "", f"命令超时（{actual_timeout}s）", duration

            duration = time.monotonic() - start
            stdout = stdout_bytes.decode("utf-8", errors="replace")
            stderr = stderr_bytes.decode("utf-8", errors="replace")
            return process.returncode or 0, stdout, stderr, duration
        except FileNotFoundError as error:
            duration = time.monotonic() - start
            return -1, "", f"命令不存在：{error}", duration
        except Exception as error:
            duration = time.monotonic() - start
            return -1, "", f"命令执行异常：{error}", duration


# ============================================================
# TestRunner：运行测试命令
# ============================================================


class TestRunner:
    """测试验收器：运行测试命令核对验收标准。

    根据验收标准描述中的关键词选择测试命令：
    - 含"pytest" → pytest
    - 含"unittest" → python -m unittest
    - 默认 → pytest

    验收通过条件：exit_code == 0。

    使用示例：
        runner = TestRunner(cwd="/path/to/project")
        result = await runner.verify(criteria)
    """

    def __init__(
        self,
        *,
        cwd: str | Path | None = None,
        timeout: float = 120.0,
        command_provider: Callable[[str], list[str]] | None = None,
    ) -> None:
        """初始化测试验收器。

        Args:
            cwd: 测试工作目录。
            timeout: 超时时间。
            command_provider: 命令选择器，根据验收描述返回命令。
                None 时使用默认 _default_command_provider。
        """
        self._runner = CommandRunner(default_timeout=timeout, default_cwd=cwd)
        self._command_provider = command_provider or self._default_command_provider

    async def verify(self, criteria: AcceptanceCriteria) -> VerificationResult:
        """运行测试命令核对验收标准。"""
        import time

        command = self._command_provider(criteria.description)
        start = time.monotonic()

        exit_code, stdout, stderr, cmd_duration = await self._runner.run(command)

        # 截断过长输出
        evidence = self._truncate(stdout, max_chars=500)
        if stderr and not stdout:
            evidence = self._truncate(stderr, max_chars=500)

        passed = exit_code == 0
        failure_reason = None if passed else f"exit_code={exit_code}: {self._truncate(stderr, 200)}"

        return VerificationResult(
            criteria_description=criteria.description,
            verifier="test",
            passed=passed,
            evidence=evidence,
            failure_reason=failure_reason,
            duration_seconds=cmd_duration,
        )

    @staticmethod
    def _default_command_provider(description: str) -> list[str]:
        """默认命令选择器：根据描述关键词选择测试命令。"""
        text = description.lower()
        if "unittest" in text:
            return ["python", "-m", "unittest", "discover", "-s", "test"]
        # 默认使用 pytest
        return ["python", "-m", "pytest", "test", "-v"]

    @staticmethod
    def _truncate(text: str, max_chars: int = 200) -> str:
        """截断过长文本。"""
        if len(text) <= max_chars:
            return text
        return text[:max_chars] + "..."


# ============================================================
# LintRunner：静态检查
# ============================================================


class LintRunner:
    """静态检查验收器：运行 lint 工具核对验收标准。

    根据验收标准描述中的关键词选择 lint 工具：
    - 含"pyright" → pyright
    - 含"flake8" → flake8
    - 含"mypy" → mypy
    - 默认 → pyright

    验收通过条件：exit_code == 0。

    使用示例：
        runner = LintRunner(cwd="/path/to/project")
        result = await runner.verify(criteria)
    """

    def __init__(
        self,
        *,
        cwd: str | Path | None = None,
        timeout: float = 60.0,
        command_provider: Callable[[str], list[str]] | None = None,
    ) -> None:
        """初始化静态检查验收器。

        Args:
            cwd: 检查工作目录。
            timeout: 超时时间。
            command_provider: 命令选择器。
        """
        self._runner = CommandRunner(default_timeout=timeout, default_cwd=cwd)
        self._command_provider = command_provider or self._default_command_provider

    async def verify(self, criteria: AcceptanceCriteria) -> VerificationResult:
        """运行 lint 命令核对验收标准。"""
        command = self._command_provider(criteria.description)
        exit_code, stdout, stderr, duration = await self._runner.run(command)

        evidence = TestRunner._truncate(stdout, max_chars=500)
        if stderr and not stdout:
            evidence = TestRunner._truncate(stderr, max_chars=500)

        passed = exit_code == 0
        failure_reason = None if passed else f"exit_code={exit_code}: {TestRunner._truncate(stderr, 200)}"

        return VerificationResult(
            criteria_description=criteria.description,
            verifier="lint",
            passed=passed,
            evidence=evidence,
            failure_reason=failure_reason,
            duration_seconds=duration,
        )

    @staticmethod
    def _default_command_provider(description: str) -> list[str]:
        """默认命令选择器。"""
        text = description.lower()
        if "flake8" in text:
            return ["python", "-m", "flake8", "src"]
        if "mypy" in text:
            return ["python", "-m", "mypy", "src"]
        # 默认使用 pyright
        return ["python", "-m", "pyright", "src"]


# ============================================================
# AssertionChecker：状态断言
# ============================================================


@dataclass
class AssertionSpec:
    """断言规格：描述一个状态断言。

    属性说明：
    - kind: 断言类型（file_exists / file_contains / file_not_empty /
      file_has_real_logic / custom）
    - path: 文件路径（file_* 类型用）
    - pattern: 内容模式（file_contains 类型用，子串匹配）
    - custom_checker: 自定义检查器（custom 类型用）
    """

    kind: str = "custom"
    path: str = ""
    pattern: str = ""
    custom_checker: Callable[[], bool] | None = None


# 桩代码检测关键词：文件内容仅含这些模式时视为桩代码
_STUB_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    ".js": [
        re.compile(r'^\s*console\.(log|error|warn|info|debug)\s*\('),
        re.compile(r'^\s*\}\s*\)?\s*;?\s*$'),
    ],
    ".ts": [
        re.compile(r'^\s*console\.(log|error|warn|info|debug)\s*\('),
    ],
    ".py": [
        re.compile(r'^\s*print\s*\('),
        re.compile(r'^\s*pass\s*$'),
    ],
}

# 实际实现模式：文件含任一这些模式时视为有实际实现
_REAL_IMPL_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    ".js": [
        re.compile(r'\bdocument\.'),
        re.compile(r'\bwindow\.'),
        re.compile(r'addEventListener'),
        re.compile(r'getElementById'),
        re.compile(r'createElement'),
        re.compile(r'querySelector'),
        re.compile(r'setInterval'),
        re.compile(r'setTimeout'),
        re.compile(r'requestAnimationFrame'),
        re.compile(r'innerHTML'),
        re.compile(r'textContent'),
        re.compile(r'appendChild'),
        re.compile(r'classList\.'),
        re.compile(r'style\.'),
        re.compile(r'\bnew\s+'),
        re.compile(r'\breturn\s+'),
        re.compile(r'\bif\s+'),
        re.compile(r'\belse\b'),
        re.compile(r'\bfor\s+'),
        re.compile(r'\bwhile\s+'),
        re.compile(r'\bswitch\s+'),
        re.compile(r'\btry\s+'),
        re.compile(r'Math\.'),
        re.compile(r'JSON\.'),
        re.compile(r'Array\.'),
        re.compile(r'Object\.'),
        re.compile(r'\bthis\.'),
        re.compile(r'\w+\s*=\s*[' + "'" + r'"]'),
        re.compile(r'\w+\s*\+\s*=\s*'),
        re.compile(r'\w+\s*\-\s*=\s*'),
        re.compile(r'\.push\s*\('),
        re.compile(r'\.pop\s*\('),
        re.compile(r'\.splice\s*\('),
        re.compile(r'\.filter\s*\('),
        re.compile(r'\.map\s*\('),
        re.compile(r'\.reduce\s*\('),
    ],
    ".ts": [
        re.compile(r'\bdocument\.'),
        re.compile(r'\bwindow\.'),
        re.compile(r'addEventListener'),
        re.compile(r'getElementById'),
        re.compile(r'createElement'),
        re.compile(r'querySelector'),
        re.compile(r'setInterval'),
        re.compile(r'setTimeout'),
        re.compile(r'requestAnimationFrame'),
        re.compile(r'\breturn\s+'),
        re.compile(r'\bif\s+'),
        re.compile(r'\bfor\s+'),
        re.compile(r'\bwhile\s+'),
        re.compile(r'\bthis\.'),
        re.compile(r'\.push\s*\('),
    ],
    ".py": [
        re.compile(r'\bif\s+'),
        re.compile(r'\belse\b'),
        re.compile(r'\bfor\s+'),
        re.compile(r'\bwhile\s+'),
        re.compile(r'\btry\b'),
        re.compile(r'\bexcept\b'),
        re.compile(r'\breturn\s+'),
        re.compile(r'\byield\s+'),
        re.compile(r'\braise\s+'),
        re.compile(r'\bwith\s+'),
        re.compile(r'\bself\.'),
        re.compile(r'\w+\s*=\s*[' + "'" + r'"0-9(\[]'),
        re.compile(r'\w+\s*\+=\s*'),
        re.compile(r'\.append\s*\('),
        re.compile(r'\.insert\s*\('),
        re.compile(r'\bas\s+'),
    ],
    ".html": [
        re.compile(r'<div\b'),
        re.compile(r'<script\b'),
        re.compile(r'<style\b'),
        re.compile(r'<canvas\b'),
        re.compile(r'<button\b'),
        re.compile(r'<input\b'),
        re.compile(r'<img\b'),
        re.compile(r'<ul\b'),
        re.compile(r'<ol\b'),
        re.compile(r'<li\b'),
        re.compile(r'<p\b'),
        re.compile(r'<h[1-6]\b'),
        re.compile(r'<table\b'),
        re.compile(r'<form\b'),
        re.compile(r'<a\b'),
        re.compile(r'onclick\s*='),
        re.compile(r'onload\s*='),
        re.compile(r'id\s*='),
        re.compile(r'class\s*='),
    ],
}


def _is_stub_code(content: str, ext: str) -> bool:
    """检测文件内容是否仅为桩代码（仅 console.log/print 等占位符）。

    桩代码的特征：
    - 函数体只有 console.log/print 语句或注释
    - 没有实际的逻辑操作（如变量赋值、DOM 操作、循环、条件判断等）
    - 代码结构完整但缺乏实际功能实现
    - 空函数体（函数声明后只有注释或空行）

    改进检测：
    1. 统计有效逻辑语句数（非声明/非注释/非空行/非纯括号）
    2. 检测空函数体模式（函数声明后只有注释/空行/{}）
    3. 即使有个别 real_impl 模式（如 push），如果大部分函数体是空的，
       仍判定为桩代码

    Args:
        content: 文件内容字符串。
        ext: 文件扩展名（如 .js, .py, .html）。

    Returns:
        True 表示文件仅含桩代码，False 表示有实际实现。
    """
    if not content.strip():
        return True

    lines = content.split("\n")
    # 去除注释、空行、纯括号/分号行
    stripped_lines: list[str] = []
    for line in lines:
        s = line.strip()
        # 跳过注释
        if s.startswith("//") or s.startswith("#") or s.startswith("/*") or s.startswith("*") or s.startswith("<!--"):
            continue
        # 跳过空行
        if not s:
            continue
        # 跳过纯括号和分号
        if re.match(r'^[\{\}\(\)\]\[;]+$', s):
            continue
        stripped_lines.append(s)

    if not stripped_lines:
        return True

    # 获取该扩展名的模式列表
    stub_patterns = _STUB_PATTERNS.get(ext, [])
    real_patterns = _REAL_IMPL_PATTERNS.get(ext, [])

    # 统计非桩代码行
    non_stub_count = 0
    has_real_impl = False

    for line in stripped_lines:
        # 跳过桩代码行
        is_stub = False
        for pat in stub_patterns:
            if pat.match(line):
                is_stub = True
                break
        if is_stub:
            continue

        # 跳过纯函数/类声明行（不含实际逻辑）
        if ext in (".js", ".ts", ".tsx", ".jsx"):
            if re.match(r'^(function|const|let|var)\s+\w+\s*=\s*(function|\(.*\)\s*=>)\s*\{?\s*$', line):
                continue
            if re.match(r'^(export\s+)?(default\s+)?(function|class)\s+\w+', line):
                continue
            if line.startswith("import ") or line.startswith("from "):
                continue
            if line in ('"use strict";', "'use strict';"):
                continue
        elif ext == ".py":
            if re.match(r'^(async\s+)?(def|class)\s+\w+', line):
                continue
            if line.startswith("import ") or line.startswith("from "):
                continue
            if line == "pass":
                continue
        elif ext == ".html":
            # 跳过 HTML 骨架标签（非实际内容）
            if re.match(r'^<!DOCTYPE', line, re.IGNORECASE):
                continue
            if re.match(r'^</?(html|head|body|title|meta|link|base)\b', line, re.IGNORECASE):
                continue

        non_stub_count += 1

        # 检测实际实现模式
        for pat in real_patterns:
            if pat.search(line):
                has_real_impl = True
                break

    # 改进1：检测空函数体模式
    # 对于 JS/TS 文件，统计函数数量和空函数体数量
    empty_body_ratio = _compute_empty_body_ratio(content, ext)

    # 改进3：检测占位符注释（"将在此处添加"、"后续实现"等）
    # 这类注释表明文件包含未实现的占位逻辑
    placeholder_patterns = [
        re.compile(r'将在此处|后续.*实现|待实现|其他.*逻辑'),
        re.compile(r'will be|to be implemented|placeholder|TODO|FIXME', re.IGNORECASE),
    ]
    placeholder_count = 0
    for line in lines:
        for pat in placeholder_patterns:
            if pat.search(line):
                placeholder_count += 1
                break

    # 改进2：如果有实际实现模式，但空函数体比例很高（>50%），
    # 且有效逻辑行数很少，仍判定为桩代码
    # 增强检测：阈值从8提高到15，并增加占位符与总行数检测，
    # 识别"个别函数有一行 push，但大部分函数是空的"这种伪实现
    if has_real_impl:
        # 条件1：空函数体比例高 + 有效逻辑行数少 -> 桩代码
        if empty_body_ratio > 0.5 and non_stub_count <= 15:
            return True
        # 条件2：有效逻辑行数少 + 含占位符注释 -> 桩代码
        if non_stub_count <= 20 and placeholder_count > 0:
            return True
        # 条件3：文件总有效行数极少（<15）且有空函数体 -> 桩代码
        if len(stripped_lines) < 15 and empty_body_ratio > 0.3:
            return True
        return False

    # 非桩代码行太少（<=3 行），视为桩代码
    return non_stub_count <= 3


def _compute_empty_body_ratio(content: str, ext: str) -> float:
    """计算空函数体比例，用于识别伪实现。

    空函数体定义：函数声明后只有注释、空行、或单行 {} ，
    没有实际的逻辑语句。

    Args:
        content: 文件内容字符串。
        ext: 文件扩展名。

    Returns:
        空函数体比例（0.0-1.0）。无函数时返回 0.0。
    """
    if ext not in (".js", ".ts", ".tsx", ".jsx"):
        return 0.0

    lines = content.split("\n")
    function_count = 0
    empty_body_count = 0

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        # 检测函数声明（function foo() { 或 const foo = () => {）
        is_func_decl = (
            re.match(r'^(export\s+)?(default\s+)?(async\s+)?function\s+\w+\s*\(', line)
            or re.match(r'^(export\s+)?(const|let|var)\s+\w+\s*=\s*(async\s+)?\(.*\)\s*=>\s*\{?', line)
            or re.match(r'^(export\s+)?(const|let|var)\s+\w+\s*=\s*(async\s+)?function\s*\(', line)
        )

        if is_func_decl:
            # 找到函数声明，检查函数体
            function_count += 1
            # 找到函数体的开始 {
            brace_found = False
            if "{" in line:
                brace_found = True

            # 收集函数体内容（直到匹配的 }）
            body_lines: list[str] = []
            brace_depth = line.count("{") - line.count("}") if brace_found else 0
            j = i + 1
            while j < len(lines) and brace_depth > 0:
                body_line = lines[j]
                brace_depth += body_line.count("{") - body_line.count("}")
                if brace_depth <= 0:
                    break
                body_lines.append(body_line)
                j += 1

            # 分析函数体是否为空
            has_logic = False
            for bl in body_lines:
                bs = bl.strip()
                # 跳过注释、空行、纯括号
                if not bs:
                    continue
                if bs.startswith("//") or bs.startswith("/*") or bs.startswith("*"):
                    continue
                if re.match(r'^[\{\}\(\)\]\[;]+$', bs):
                    continue
                # 有实际逻辑语句
                has_logic = True
                break

            if not has_logic:
                empty_body_count += 1

            i = j + 1
            continue

        i += 1

    if function_count == 0:
        return 0.0
    return empty_body_count / function_count


class AssertionChecker:
    """状态断言验收器：核对文件状态或自定义断言。

    根据验收标准描述推断断言类型：
    - 含"文件 X 存在" / "X 已创建" → file_exists
    - 含"X 包含 Y" / "X 含有 Y" → file_contains
    - 含"X 非空" → file_not_empty
    - 含"能够"/"可以"/"加载"/"显示"等功能描述 → file_has_real_logic（检测实际实现）
    - 其他 → custom（默认 False，需注入 custom_checker）

    也可通过 assertion_provider 显式提供断言规格。

    使用示例：
        checker = AssertionChecker(
            workspace="/path/to/project",
            assertion_provider=lambda desc: AssertionSpec(
                kind="file_exists",
                path="/path/to/file.py",
            ),
        )
        result = await checker.verify(criteria)
    """

    # 常见代码文件扩展名，按优先级排序
    _CODE_EXTENSIONS: list[str] = [
        ".js", ".html", ".py", ".ts", ".tsx", ".jsx", ".css",
    ]

    def __init__(
        self,
        *,
        assertion_provider: Callable[[str], AssertionSpec | None] | None = None,
        workspace: str | Path | None = None,
    ) -> None:
        """初始化状态断言验收器。

        Args:
            assertion_provider: 断言规格提供者，根据验收描述返回 AssertionSpec。
                None 时使用启发式推断。
            workspace: 工作目录路径。用于 file_has_real_logic 扫描代码文件。
                None 时使用当前工作目录。
        """
        self._provider = assertion_provider
        self._workspace = str(workspace) if workspace else str(Path.cwd())

    async def verify(self, criteria: AcceptanceCriteria) -> VerificationResult:
        """核对状态断言。"""
        spec = self._resolve_spec(criteria.description)
        passed, evidence = self._check(spec)

        return VerificationResult(
            criteria_description=criteria.description,
            verifier="assertion",
            passed=passed,
            evidence=evidence,
            failure_reason=None if passed else f"断言未通过：{spec.kind}",
            duration_seconds=0.0,
        )

    def _resolve_spec(self, description: str) -> AssertionSpec:
        """解析验收描述为断言规格。"""
        if self._provider is not None:
            spec = self._provider(description)
            if spec is not None:
                return spec
        # 启发式推断
        return self._infer_from_description(description)

    def _infer_from_description(self, description: str) -> AssertionSpec:
        """从验收描述启发式推断断言规格。

        支持以下推断规则：
        1. 文件存在性：描述含"文件 X 存在"/"X 已创建"/"生成了 X"等
        2. 文件内容包含：描述含"X 包含 Y"/"X 含有 Y"/"X 包含关键词"等
        3. 文件非空：描述含"X 非空"/"X 不为空"等
        4. 功能实现检测：描述含"能够"/"可以"/"加载"/"显示"/"选择"/"放置"
           "移动"/"攻击"/"互动"/"记录"/"胜利"/"失败"等 → file_has_real_logic
        5. 默认：custom（未通过，需显式注入）
        """
        text = description.lower()

        # 提取文件路径模式（如 xxx.js, xxx.py, index.html 等）
        file_match = re.search(r'(?:[\w\-]+\.(?:js|py|html|css|ts|tsx|jsx|json|yaml|yml|md))', description)
        file_path = file_match.group(0) if file_match else ""

        # 1. 文件存在性检测
        # 匹配模式：文件 X 存在、X 已创建、生成了 X、X 文件已生成
        exists_patterns = [
            r'文件\s*\S+\s*存在',
            r'已创建\s*\S*',
            r'生成了?\s*\S+',
            r'\S+\s*已创建',
            r'\S+\s*已生成',
            r'file\s+\S+\s+exist',
            r'\S+\s+created',
        ]
        if any(re.search(p, text) for p in exists_patterns):
            if file_path:
                return AssertionSpec(kind="file_exists", path=file_path)

        # 2. 文件内容包含检测
        contains_patterns = [
            r'包含\s*\S+',
            r'含有\s*\S+',
            r'包括\s*\S+',
            r'contains\s+\S+',
        ]
        if any(re.search(p, text) for p in contains_patterns):
            if file_path:
                # 尝试提取"包含 XXX" 中的 XXX
                pattern_match = re.search(r'包含[了]?\s*["\']?([^"\'，。,.\s]+)', description)
                pattern = pattern_match.group(1) if pattern_match else ""
                return AssertionSpec(kind="file_contains", path=file_path, pattern=pattern)

        # 3. 文件非空检测
        not_empty_keywords = ["非空", "not empty", "不为空", "有内容"]
        if any(kw in text for kw in not_empty_keywords):
            if file_path:
                return AssertionSpec(kind="file_not_empty", path=file_path)

        # 4. 功能实现类描述：检测是否包含实际逻辑而非桩代码
        # 这类描述通常涉及功能行为，无法直接映射到文件路径，
        # 需要扫描工作目录中的代码文件，检查是否有实际实现
        impl_keywords = [
            "能够", "可以", "显示", "加载", "选择", "放置",
            "移动", "攻击", "互动", "记录", "胜利", "失败",
            "结束", "开始", "点击", "拖拽", "操作", "交互",
            "implement", "function", "feature", "support",
            "运行", "执行", "处理", "响应", "更新",
        ]
        if any(kw in text for kw in impl_keywords):
            return AssertionSpec(kind="file_has_real_logic", path="")

        # 5. 默认：无法推断，返回 custom（未通过）
        return AssertionSpec(kind="custom", custom_checker=None)

    def _check(self, spec: AssertionSpec) -> tuple[bool, str]:
        """执行断言检查。"""
        if spec.kind == "file_exists":
            path = Path(spec.path)
            exists = path.exists()
            return exists, f"file_exists({spec.path})={exists}"

        if spec.kind == "file_contains":
            path = Path(spec.path)
            if not path.exists():
                return False, f"文件不存在：{spec.path}"
            content = path.read_text(encoding="utf-8", errors="replace")
            contains = spec.pattern in content
            return contains, f"file_contains({spec.path}, {spec.pattern!r})={contains}"

        if spec.kind == "file_not_empty":
            path = Path(spec.path)
            if not path.exists():
                return False, f"文件不存在：{spec.path}"
            size = path.stat().st_size
            return size > 0, f"file_size({spec.path})={size}"

        if spec.kind == "file_has_real_logic":
            return self._check_file_has_real_logic()

        if spec.kind == "custom":
            if spec.custom_checker is None:
                return False, "无自定义检查器"
            try:
                result = bool(spec.custom_checker())
                return result, f"custom_checker={result}"
            except Exception as error:
                return False, f"custom_checker 异常：{error}"

        return False, f"未知断言类型：{spec.kind}"

    def _check_file_has_real_logic(self) -> tuple[bool, str]:
        """检查工作目录中是否有包含实际实现逻辑的代码文件。

        扫描工作目录中的常见代码文件（.js, .html, .py, .ts 等），
        对每个文件使用 _is_stub_code 检测是否为桩代码。

        改进判定逻辑：
        - 旧逻辑：只要有一个文件含实际实现就通过（过于宽松）
        - 新逻辑：要求含实际实现的文件比例 >= 60%，
          且至少有 2 个文件含实际实现（单文件项目除外）
        - 这能避免"只有一个文件有实现，其余全是空函数"的伪实现通过验收

        Returns:
            (passed, evidence) 元组。
        """
        workspace = Path(self._workspace)
        if not workspace.exists():
            return False, f"工作目录不存在：{self._workspace}"

        # 扫描工作目录中的代码文件
        code_files: list[Path] = []
        for ext in self._CODE_EXTENSIONS:
            code_files.extend(workspace.rglob(f"*{ext}"))

        # 过滤掉 node_modules, .venv, __pycache__ 等目录，
        # 以及 loom 自身代码目录（src/, test/, spec/, doc/, .git/ 等），
        # 只关注用户任务生成的代码文件
        _EXCLUDE_DIRS = {
            "node_modules", "__pycache__", ".venv", "venv",
            ".git", ".pytest_cache", ".mypy_cache", ".pyright",
            # loom 自身代码目录，非用户任务产物
            "src", "test", "tests", "spec", "docs", "doc",
            ".trae-cn", "memory",
        }
        code_files = [
            f for f in code_files
            if not any(
                part.startswith(".")
                or part in _EXCLUDE_DIRS
                for part in f.relative_to(workspace).parts[:-1]
            )
        ]

        if not code_files:
            return False, "未找到任何代码文件"

        # 检查每个文件，跳过空文件
        stub_files: list[str] = []
        real_impl_files: list[str] = []
        skipped_files: list[str] = []

        for f in code_files:
            if f.stat().st_size == 0:
                skipped_files.append(f"{f.name}(空)")
                continue

            try:
                content = f.read_text(encoding="utf-8", errors="replace")
            except Exception:
                skipped_files.append(f"{f.name}(读取失败)")
                continue

            ext = f.suffix.lower()
            if _is_stub_code(content, ext):
                stub_files.append(f.name)
            else:
                real_impl_files.append(f.name)

        # 构建证据
        evidence_parts: list[str] = []
        if real_impl_files:
            evidence_parts.append(f"含实际实现的文件：{', '.join(real_impl_files[:5])}")
            if len(real_impl_files) > 5:
                evidence_parts.append(f"...共 {len(real_impl_files)} 个")
        if stub_files:
            evidence_parts.append(f"仅桩代码的文件：{', '.join(stub_files[:5])}")
        if skipped_files:
            evidence_parts.append(f"跳过的文件：{', '.join(skipped_files)}")

        evidence = "；".join(evidence_parts) if evidence_parts else "未找到任何代码文件"

        total_files = len(real_impl_files) + len(stub_files)
        if total_files == 0:
            return False, "未找到包含有效代码的文件"

        # 改进判定：要求含实际实现的文件比例 >= 60%
        real_ratio = len(real_impl_files) / total_files if total_files > 0 else 0.0

        if real_ratio >= 0.6:
            # Web 项目完整性检测：如果有 JS/CSS 文件但没有 HTML 文件，
            # 说明缺少入口文件，无法构成可运行的 Web 应用
            all_files = real_impl_files + stub_files
            has_js = any(f.endswith(".js") for f in all_files)
            has_css = any(f.endswith(".css") for f in all_files)
            has_html = any(f.endswith(".html") for f in all_files)
            if (has_js or has_css) and not has_html:
                return False, (
                    f"Web项目缺少HTML入口文件：检测到JS/CSS文件但无HTML文件。"
                    f"已生成文件：{', '.join(all_files[:5])}。"
                    f"请生成HTML入口文件并在其中引用JS/CSS文件。"
                )
            # HTML引用检测：HTML文件应通过 <script src=> 引用外部JS文件，
            # 或包含内联 <script> 块（含实际代码，非空）。
            # 单文件HTML（内联JS）同样是可运行的Web实现，不应误判。
            if has_html and has_js:
                html_has_script_ref = False
                for f in code_files:
                    if f.suffix.lower() == ".html":
                        try:
                            html_content = f.read_text(
                                encoding="utf-8", errors="replace"
                            )
                            # 外部引用：<script src="xxx.js">
                            if re.search(r'<script\s+src=', html_content):
                                html_has_script_ref = True
                                break
                            # 内联脚本：<script>...</script> 含实际代码（非空块）
                            inline_blocks = re.findall(
                                r'<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>',
                                html_content,
                                re.DOTALL,
                            )
                            for block in inline_blocks:
                                # 去除注释和空白后检查是否有实际代码
                                cleaned = re.sub(
                                    r'//.*?$|/\*.*?\*/', '', block, flags=re.DOTALL
                                ).strip()
                                if len(cleaned) > 20:
                                    html_has_script_ref = True
                                    break
                            if html_has_script_ref:
                                break
                        except Exception:
                            continue
                if not html_has_script_ref:
                    return False, (
                        f"HTML文件未引用JS文件：检测到HTML和JS文件，"
                        f"但HTML中未找到<script src=>外部引用或含实际代码的内联<script>块。"
                        f"请在HTML中添加<script src=\"文件名.js\"></script>引用，"
                        f"或在内联<script>中写入实际JS代码。"
                    )
            return True, evidence
        # 单文件项目：只要有实际实现就通过
        if total_files == 1 and real_impl_files:
            return True, evidence
        return False, (
            f"含实际实现的文件比例不足：{len(real_impl_files)}/{total_files}"
            f"（{real_ratio:.0%}），需 >= 60%。"
            f"桩代码文件：{', '.join(stub_files[:5])}"
        )


# ============================================================
# ManualVerifier：手动验收
# ============================================================


class ManualVerifier:
    """手动验收器：默认未通过，需人工确认。

    manual 类型的验收标准无法自动核对，默认返回未通过。
    可通过 manual_results 注入人工确认结果。

    使用示例：
        verifier = ManualVerifier()
        verifier.mark_passed("所有单元测试通过")  # 人工确认
        result = await verifier.verify(criteria)
    """

    def __init__(self) -> None:
        """初始化手动验收器。"""
        # 已人工确认通过的描述集合
        self._confirmed: set[str] = set()

    def mark_passed(self, description: str) -> None:
        """标记某条验收标准已人工确认通过。

        Args:
            description: 验收标准描述。
        """
        self._confirmed.add(description)

    def mark_failed(self, description: str) -> None:
        """取消某条验收标准的人工确认。"""
        self._confirmed.discard(description)

    def is_confirmed(self, description: str) -> bool:
        """判断是否已人工确认。"""
        return description in self._confirmed

    async def verify(self, criteria: AcceptanceCriteria) -> VerificationResult:
        """核对手动验收标准。

        通过条件（满足任一）：
        1. 该描述已被 mark_passed 加入 _confirmed 集合；
        2. criteria.passed 已被外部标记为 True（如人工预确认）。

        manual 类型无法自动核对，criteria.passed=True 本身即代表
        "人工已确认通过"，应予以尊重，避免覆盖外部预设的通过状态。
        """
        confirmed = criteria.description in self._confirmed
        # 若 criteria 已被外部标记为通过（如人工预确认），视为通过
        if not confirmed and criteria.passed:
            confirmed = True
        return VerificationResult(
            criteria_description=criteria.description,
            verifier="manual",
            passed=confirmed,
            evidence="人工确认" if confirmed else "待人工确认",
            failure_reason=None if confirmed else "未人工确认",
            duration_seconds=0.0,
        )


# ============================================================
# VerifierRegistry：按 verifier 类型分发
# ============================================================


class VerifierRegistry:
    """验收器注册表：按 verifier 类型分发到具体验收器。

    AcceptanceVerifierImpl 通过此注册表把 AcceptanceCriteria 路由到
    对应的 CriteriaVerifier。

    使用示例：
        registry = VerifierRegistry()
        registry.register("test", TestRunner(cwd="/path"))
        registry.register("lint", LintRunner(cwd="/path"))
        registry.register("assertion", AssertionChecker())
        registry.register("manual", ManualVerifier())

        verifier = AcceptanceVerifierImpl(registry)
        verifier.verify(contract)  # 核对契约的所有验收标准
    """

    def __init__(self) -> None:
        """初始化验收器注册表。"""
        self._verifiers: dict[str, CriteriaVerifier] = {}

    def register(self, verifier_type: str, verifier: CriteriaVerifier) -> None:
        """注册验收器。

        Args:
            verifier_type: 验收类型（test/lint/assertion/manual）。
            verifier: 验收器实例。
        """
        self._verifiers[verifier_type] = verifier

    def unregister(self, verifier_type: str) -> bool:
        """注销验收器。"""
        if verifier_type in self._verifiers:
            del self._verifiers[verifier_type]
            return True
        return False

    def get(self, verifier_type: str) -> CriteriaVerifier | None:
        """获取验收器。"""
        return self._verifiers.get(verifier_type)

    def has(self, verifier_type: str) -> bool:
        """是否注册了指定类型。"""
        return verifier_type in self._verifiers

    @property
    def registered_types(self) -> list[str]:
        """返回已注册的验收类型列表。"""
        return list(self._verifiers.keys())

    def clear(self) -> None:
        """清空所有注册。"""
        self._verifiers.clear()


# ============================================================
# AcceptanceVerifierImpl：实现 AcceptanceVerifier 接口
# ============================================================


class AcceptanceVerifierImpl(AcceptanceVerifier):
    """独立验收器实现：通过 VerifierRegistry 核对契约的所有验收标准。

    实现 src.agent.loop.AcceptanceVerifier 接口。
    AgentLoop 在模型声明 stop 后调用 verify，由代码核对契约验收标准。

    验收流程：
    1. 遍历契约的所有 AcceptanceCriteria
    2. 按 criteria.verifier 路由到对应验收器
    3. 调用验收器核对，得到 VerificationResult
    4. 根据结果更新 criteria.passed 与 criteria.evidence
    5. 全部通过则契约视为完成

    未注册的 verifier 类型视为未通过。
    """

    def __init__(
        self,
        registry: VerifierRegistry,
        *,
        fail_on_unknown_verifier: bool = True,
    ) -> None:
        """初始化独立验收器。

        Args:
            registry: 验收器注册表。
            fail_on_unknown_verifier: 未注册的 verifier 类型是否视为失败。
                True 时未通过（安全默认），False 时跳过（不更新 passed）。
        """
        self._registry = registry
        self._fail_on_unknown = fail_on_unknown_verifier
        # 最近一次核对结果（按验收标准描述索引）
        self._last_results: dict[str, VerificationResult] = {}

    @property
    def registry(self) -> VerifierRegistry:
        """返回验收器注册表。"""
        return self._registry

    @property
    def last_results(self) -> dict[str, VerificationResult]:
        """返回最近一次核对结果。"""
        return dict(self._last_results)

    def verify(self, contract: TaskContract) -> None:
        """核对契约的所有验收标准。

        同步接口：内部用 asyncio.run 包裹异步验收器。
        更新各 AcceptanceCriteria 的 passed 与 evidence 字段。

        Args:
            contract: 待验收的任务契约。
        """
        self._last_results.clear()
        for criteria in contract.acceptance_criteria:
            result = self._verify_criteria(criteria)
            self._last_results[criteria.description] = result

            if result.passed:
                criteria.mark_passed(evidence=result.evidence)
            else:
                criteria.mark_failed(reason=result.failure_reason or "验收未通过")

    async def verify_async(self, contract: TaskContract) -> dict[str, VerificationResult]:
        """异步核对契约的所有验收标准。

        与 verify 的区别：直接 await 异步验收器，避免 asyncio.run 嵌套。

        Args:
            contract: 待验收的任务契约。

        Returns:
            按验收标准描述索引的核对结果。
        """
        self._last_results.clear()
        results: dict[str, VerificationResult] = {}

        for criteria in contract.acceptance_criteria:
            result = await self._verify_criteria_async(criteria)
            results[criteria.description] = result
            self._last_results[criteria.description] = result

            if result.passed:
                criteria.mark_passed(evidence=result.evidence)
            else:
                criteria.mark_failed(reason=result.failure_reason or "验收未通过")

        return results

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _verify_criteria(self, criteria: AcceptanceCriteria) -> VerificationResult:
        """同步核对单条验收标准。"""
        verifier = self._registry.get(criteria.verifier)
        if verifier is None:
            return self._unknown_verifier_result(criteria)

        # 先检测是否已在事件循环中，避免创建被丢弃的协程
        # （asyncio.run 在事件循环中会立即抛 RuntimeError，导致
        #   verifier.verify(criteria) 创建的协程从未被 await）
        try:
            asyncio.get_running_loop()
            in_loop = True
        except RuntimeError:
            in_loop = False

        if in_loop:
            return self._sync_fallback(verifier, criteria)

        try:
            # 用 asyncio.run 包裹异步验收器
            return asyncio.run(verifier.verify(criteria))  # type: ignore[arg-type]
        except RuntimeError as error:
            # 仅当 asyncio.run 因已在事件循环中而失败时走同步回退；
            # 验收器自身抛出的 RuntimeError 应走错误结果路径
            msg = str(error).lower()
            if "event loop" in msg or "asyncio.run" in msg:
                return self._sync_fallback(verifier, criteria)
            return self._error_result(criteria, error)
        except Exception as error:
            return self._error_result(criteria, error)

    async def _verify_criteria_async(
        self, criteria: AcceptanceCriteria
    ) -> VerificationResult:
        """异步核对单条验收标准。"""
        verifier = self._registry.get(criteria.verifier)
        if verifier is None:
            return self._unknown_verifier_result(criteria)

        try:
            return await verifier.verify(criteria)
        except Exception as error:
            return self._error_result(criteria, error)

    def _unknown_verifier_result(
        self, criteria: AcceptanceCriteria
    ) -> VerificationResult:
        """未注册的 verifier 类型结果。"""
        if not self._fail_on_unknown:
            # 跳过：不更新 passed，返回中性结果
            return VerificationResult(
                criteria_description=criteria.description,
                verifier=criteria.verifier,
                passed=criteria.passed,  # 保留原状态
                evidence="未注册验收器，跳过",
                duration_seconds=0.0,
            )

        return VerificationResult(
            criteria_description=criteria.description,
            verifier=criteria.verifier,
            passed=False,
            evidence="",
            failure_reason=f"未注册验收器：{criteria.verifier}",
            duration_seconds=0.0,
        )

    def _sync_fallback(
        self, verifier: CriteriaVerifier, criteria: AcceptanceCriteria
    ) -> VerificationResult:
        """已在事件循环中时的同步回退。

        在独立线程中跑新事件循环执行协程验收器，避免嵌套 asyncio.run。
        同步验收器直接调用。
        """
        import inspect

        if inspect.iscoroutinefunction(verifier.verify):
            # 在独立线程中跑新事件循环，避免与当前循环冲突
            import concurrent.futures

            def _run_in_new_loop() -> VerificationResult:
                return asyncio.run(verifier.verify(criteria))  # type: ignore[arg-type]

            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(_run_in_new_loop)
                    return future.result(timeout=60)
            except Exception as error:
                return self._error_result(criteria, error)  # type: ignore[arg-type]
        # 同步验收器直接调用
        result = verifier.verify(criteria)  # type: ignore
        if asyncio.iscoroutine(result):
            # 不应发生，但防御性处理
            return VerificationResult(
                criteria_description=criteria.description,
                verifier=criteria.verifier,
                passed=False,
                evidence="",
                failure_reason="验收器返回协程但无法 await",
                duration_seconds=0.0,
            )
        return result  # type: ignore

    @staticmethod
    def _error_result(
        criteria: AcceptanceCriteria, error: Exception
    ) -> VerificationResult:
        """验收器异常结果。"""
        return VerificationResult(
            criteria_description=criteria.description,
            verifier=criteria.verifier,
            passed=False,
            evidence="",
            failure_reason=f"验收器异常：{type(error).__name__}: {error}",
            duration_seconds=0.0,
        )
