"""Hook 管理器：加载配置、触发钩子。

HookManager 从 JSON 配置文件加载 hooks，并在指定事件触发时执行匹配的 shell 命令。

配置文件格式（JSON）：
{
  "hooks": [
    {
      "event": "pre_tool_use",
      "matcher": "file_write",
      "command": "echo writing...",
      "blocking": true
    }
  ]
}

设计依据：
- 治理靠代码：hook 执行失败不影响主流程，仅记录日志
- pre hook 可拦截：blocking=True 且命令返回非 0 时，返回拦截 dict，跳过工具执行
- post hook 不拦截：仅执行命令，结果不影响主流程
- 异步执行：用 asyncio.create_subprocess_shell 执行命令，避免阻塞事件循环
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from src.hooks.types import HookConfig, HookEvent


# 默认配置文件路径（相对当前工作目录）
DEFAULT_CONFIG_PATH = os.path.join(".loom", "hooks.json")


class HookManager:
    """Hook 管理器：加载配置、触发钩子。

    属性说明：
    - _hooks: 按事件分组的 HookConfig 列表
    - _config_path: 已加载的配置文件路径（用于错误信息）

    使用示例：
        manager = HookManager()  # 自动加载 .loom/hooks.json（若存在）
        result = await manager.run_hooks(
            HookEvent.PRE_TOOL_USE,
            {"tool_name": "file_write", "args": {...}},
        )
        if result is not None:
            # 被 hook 拦截，跳过工具执行
            ...
    """

    def __init__(self, config_path: str | None = None) -> None:
        """初始化，从配置文件加载 hooks。

        Args:
            config_path: 配置文件路径。None 时使用默认路径 .loom/hooks.json。
                默认路径文件不存在时视为无 hook 配置，不抛异常。
        """
        self._hooks: dict[HookEvent, list[HookConfig]] = {
            event: [] for event in HookEvent
        }
        self._config_path: str | None = None

        path = config_path or DEFAULT_CONFIG_PATH
        if os.path.isfile(path):
            self.load_hooks(path)

    def load_hooks(self, config_path: str) -> None:
        """从 JSON 文件加载 hooks 配置。

        配置文件格式见模块文档字符串。
        解析失败的条目跳过（不抛异常，便于容错）。

        Args:
            config_path: 配置文件路径。
        """
        self._config_path = config_path
        # 重置已有 hooks
        self._hooks = {event: [] for event in HookEvent}

        try:
            with open(config_path, "r", encoding="utf-8") as file:
                data = json.load(file)
        except (OSError, json.JSONDecodeError):
            # 配置文件读取或解析失败：保持空 hooks，不抛异常
            return

        if not isinstance(data, dict):
            return

        hooks_list = data.get("hooks")
        if not isinstance(hooks_list, list):
            return

        for item in hooks_list:
            if not isinstance(item, dict):
                continue
            config = self._parse_hook_config(item)
            if config is not None:
                self._hooks[config.event].append(config)

    @staticmethod
    def _parse_hook_config(item: dict[str, Any]) -> HookConfig | None:
        """解析单个 hook 配置 dict。

        Args:
            item: 含 event / matcher / command / blocking 的 dict。

        Returns:
            HookConfig 实例。非法字段返回 None。
        """
        event_str = str(item.get("event", "")).strip()
        try:
            event = HookEvent(event_str)
        except ValueError:
            # 未知事件类型，跳过
            return None

        matcher = str(item.get("matcher", "")).strip()
        command = str(item.get("command", "")).strip()
        if not matcher or not command:
            # 必填字段缺失
            return None

        blocking = bool(item.get("blocking", True))

        return HookConfig(
            event=event,
            matcher=matcher,
            command=command,
            blocking=blocking,
        )

    def has_hooks(self, event: HookEvent) -> bool:
        """是否有指定事件的 hooks。

        Args:
            event: 事件类型。

        Returns:
            True 表示存在该事件的至少一个 hook。
        """
        return len(self._hooks.get(event, [])) > 0

    async def run_hooks(
        self, event: HookEvent, context: dict[str, Any]
    ) -> dict[str, Any] | None:
        """触发指定事件的所有匹配 hooks。

        匹配规则：
        - context 中的 tool_name 与 hook.matcher 匹配（matcher="*" 表示通配）
        - 非工具类事件（SESSION_START 等）不依赖 tool_name，所有该事件的 hook 都触发

        执行规则：
        - 顺序执行所有匹配的 hook 命令
        - pre_tool_use 事件且 hook.blocking=True 时，命令返回非 0 视为拦截
        - 拦截时返回 {"reason": ..., "command": ..., "exit_code": ...}
        - 其他情况返回 None 表示继续

        Args:
            event: 事件类型。
            context: 上下文 dict，含 tool_name / args / result 等。

        Returns:
            None 表示继续执行；dict 表示被拦截（含 reason）。
        """
        hooks = self._hooks.get(event, [])
        if not hooks:
            return None

        tool_name = str(context.get("tool_name", ""))
        is_tool_event = event in (
            HookEvent.PRE_TOOL_USE,
            HookEvent.POST_TOOL_USE,
        )

        for hook in hooks:
            # 工具类事件需匹配工具名；非工具类事件直接触发
            if is_tool_event and not hook.matches(tool_name):
                continue

            exit_code = await self._run_command(hook.command, context)

            # 仅 pre_tool_use 且 blocking 时考虑拦截
            if (
                event == HookEvent.PRE_TOOL_USE
                and hook.blocking
                and exit_code != 0
            ):
                return {
                    "reason": (
                        f"pre_tool_use hook 拦截工具调用："
                        f"matcher={hook.matcher}, command={hook.command}, "
                        f"exit_code={exit_code}"
                    ),
                    "command": hook.command,
                    "exit_code": exit_code,
                    "matcher": hook.matcher,
                }

        return None

    @staticmethod
    async def _run_command(command: str, context: dict[str, Any]) -> int:
        """异步执行 shell 命令。

        命令执行失败时不抛异常，返回非 0 退出码。
        上下文以环境变量 HOOK_CONTEXT 的形式传入（JSON 字符串）。

        Args:
            command: 要执行的 shell 命令。
            context: 上下文 dict，序列化为 JSON 后通过环境变量传入。

        Returns:
            退出码。命令执行异常时返回 1。
        """
        env = os.environ.copy()
        try:
            env["HOOK_CONTEXT"] = json.dumps(context, ensure_ascii=False)
        except (TypeError, ValueError):
            # context 含不可序列化对象时跳过
            pass

        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            await proc.wait()
            return proc.returncode if proc.returncode is not None else 0
        except OSError:
            # 命令执行异常：视为非 0 退出码
            return 1
