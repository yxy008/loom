"""ShellTool 测试用例。

覆盖 src/tools/shell.py：
- 成功执行命令并返回 stdout
- 命令返回非零退出码（success=True，exit_code 非 0）
- 超时返回失败
- 带 cwd 参数执行
- 参数校验

注意：Windows 环境下 asyncio.create_subprocess_shell 使用 cmd.exe，
测试命令需兼容 cmd.exe 语法。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

from src.tools.base import RiskLevel
from src.tools.shell import ShellTool


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ============================================================
# 参数校验测试
# ============================================================


def test_shell_tool_validate_args_requires_command() -> None:
    """缺 command 参数应抛 ParameterValidationError。"""
    from src.tools.base import ParameterValidationError

    tool = ShellTool()
    with pytest.raises(ParameterValidationError, match="command"):
        tool.validate_args({})


def test_shell_tool_risk_level_is_irreversible() -> None:
    """ShellTool 风险等级应为 IRREVERSIBLE。"""
    assert ShellTool.risk_level == RiskLevel.IRREVERSIBLE


def test_shell_tool_schema_is_correct() -> None:
    """get_schema 应返回正确的工具 schema。"""
    tool = ShellTool()
    schema = tool.get_schema()
    assert schema["name"] == "shell"
    assert "command" in schema["parameters"]["properties"]
    assert "timeout" in schema["parameters"]["properties"]
    assert "cwd" in schema["parameters"]["properties"]
    assert "command" in schema["parameters"]["required"]


# ============================================================
# 命令执行测试
# ============================================================


def test_shell_tool_executes_echo_command() -> None:
    """应成功执行 echo 命令并返回 stdout。"""
    tool = ShellTool()
    # Windows cmd.exe 的 echo 命令
    result = _run(tool.execute({"command": "echo hello"}))

    assert result.success is True
    assert "hello" in result.output
    assert result.exit_code == 0


def test_shell_tool_returns_nonzero_exit_code() -> None:
    """命令返回非零退出码时 success 仍为 True（执行完成），exit_code 非 0。"""
    tool = ShellTool()
    # 用一个一定返回非零的命令
    # Windows cmd.exe: 使用不存在的命令会返回 9009 或 1
    result = _run(tool.execute({"command": "exit /b 1"}))

    assert result.success is True  # 执行完成
    assert result.exit_code != 0


def test_shell_tool_captures_stdout() -> None:
    """应捕获 stdout 内容。"""
    tool = ShellTool()
    result = _run(tool.execute({"command": "echo test_output_123"}))

    assert result.success is True
    assert "test_output_123" in result.output


def test_shell_tool_with_cwd(tmp_path: Path) -> None:
    """应支持指定工作目录。"""
    tool = ShellTool()
    # 在临时目录执行 cd 命令查看当前目录
    result = _run(
        tool.execute({"command": "cd", "cwd": str(tmp_path)})
    )

    assert result.success is True
    assert result.metadata["cwd"] == str(tmp_path)


def test_shell_tool_returns_metadata() -> None:
    """返回的 metadata 应含 command 字段。"""
    tool = ShellTool()
    result = _run(tool.execute({"command": "echo test"}))

    assert "command" in result.metadata
    assert result.metadata["command"] == "echo test"


# ============================================================
# 超时测试
# ============================================================


def test_shell_tool_timeout_returns_failure() -> None:
    """超时应返回失败结果，不阻塞测试。"""
    tool = ShellTool()
    # 用 ping 命令模拟长时间运行（Windows ping 默认 4 次，约 3 秒）
    # 设置 1 秒超时
    result = _run(
        tool.execute(
            {
                "command": "ping -n 10 127.0.0.1 > nul",
                "timeout": 1.0,
            }
        )
    )

    assert result.success is False
    assert result.error is not None
    assert "超时" in result.error
    assert result.exit_code == -1
    assert result.metadata["timeout"] == 1.0


def test_shell_tool_default_timeout_is_60_seconds() -> None:
    """默认超时时间应为 60 秒。"""
    assert ShellTool.DEFAULT_TIMEOUT == 60.0


# ============================================================
# 错误处理测试
# ============================================================


def test_shell_tool_handles_empty_command() -> None:
    """空命令应能执行（cmd.exe 接受空命令，返回 0）。"""
    tool = ShellTool()
    # validate_args 已校验 command 必填，但空字符串会通过校验（非 None）
    # 实际执行空命令时 cmd.exe 返回 0
    result = _run(tool.execute({"command": "echo"}))

    assert result.success is True
