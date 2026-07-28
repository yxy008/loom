"""Shell 执行工具。

对应 spec SubTask 7.1：命令执行、超时、stdout/stderr/exit_code 回传。

设计依据：
- T2 环境行动接口：工具不只返回知识，还允许执行命令改变环境
- 风险等级为 IRREVERSIBLE：命令执行可能有不可逆副作用
- 超时由代码强制执行（T4），不依赖模型自觉遵守时间
- 输出使用 UTF-8 解码，避免中文乱码
"""

from __future__ import annotations

import asyncio
from typing import Any

from src.tools.base import RiskLevel, ToolBase, ToolResult


class ShellTool(ToolBase):
    """Shell 命令执行工具。

    使用 asyncio.create_subprocess_shell 执行命令，
    捕获 stdout / stderr / exit_code，支持超时。

    风险等级：IRREVERSIBLE（命令执行可能有不可逆副作用）。
    实际权限控制由 Task 8 策略门执行，本工具只负责执行。
    """

    name = "shell"
    description = "执行 shell 命令，返回 stdout / stderr / exit_code"
    parameters_schema = {
        "command": {
            "type": "string",
            "description": "要执行的命令",
            "required": True,
        },
        "timeout": {
            "type": "number",
            "description": "超时时间（秒），默认 60 秒",
            "required": False,
        },
        "cwd": {
            "type": "string",
            "description": "工作目录，默认当前目录",
            "required": False,
        },
    }
    risk_level = RiskLevel.IRREVERSIBLE

    # 默认超时时间（秒）
    DEFAULT_TIMEOUT: float = 60.0

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """执行 shell 命令。

        Args:
            args: 含 command / timeout / cwd 的参数 dict。

        Returns:
            ToolResult，含 stdout / stderr / exit_code。
            命令执行完成（即使 exit_code 非 0）返回 success=True，
            超时或子进程异常返回 success=False。
        """
        command: str = args["command"]
        timeout: float = float(args.get("timeout") or self.DEFAULT_TIMEOUT)
        cwd: str | None = args.get("cwd")

        try:
            process = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
            )
        except OSError as error:
            return ToolResult.failure_result(
                f"无法启动子进程: {error}",
                exit_code=-1,
                command=command,
                retry_kind="deterministic",
            )

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(), timeout=timeout
            )
        except asyncio.TimeoutError:
            # 超时强制终止进程
            try:
                process.kill()
                await process.wait()
            except ProcessLookupError:
                pass
            return ToolResult.failure_result(
                f"命令执行超时（{timeout}秒）: {command}",
                exit_code=-1,
                command=command,
                timeout=timeout,
                retry_kind="deterministic",
            )

        # UTF-8 解码，避免中文乱码
        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        exit_code = process.returncode if process.returncode is not None else -1

        # 命令执行完成，即使 exit_code 非 0 也算成功执行（区别于超时/启动失败）
        # AgentLoop 可根据 exit_code 判断命令是否成功
        return ToolResult(
            success=True,
            output=stdout,
            error=stderr if stderr else None,
            exit_code=exit_code,
            metadata={"command": command, "cwd": cwd},
        )
