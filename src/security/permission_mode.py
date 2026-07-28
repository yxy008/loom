"""权限模式扩展：多模式权限管理。

对应 Claude Code 的 7 种权限模式。当前项目已有 PolicyGate
（permission -> rule -> approval 三级检查），本模块在此基础上
提供更高层的"模式"抽象，便于用户快速切换整体权限策略。

模式语义：
- ALLOW_ALL:        全部允许（最高权限，仅信任场景）
- ASK_FOR_WRITES:   仅写入操作询问用户（默认模式）
- ASK_FOR_BASH:     仅 Bash/Shell 询问用户
- ASK_FOR_ALL:      全部询问用户
- DENY_ALL:         全部拒绝（锁定场景）
- CUSTOM_RULES:     按自定义规则（per-tool 配置）
- PLAN_MODE:        Plan 模式（只读，禁止任何写操作）

设计依据：
- 与 PolicyGate 解耦：PermissionModeManager 可独立使用，
  也可作为 PolicyGate 前置的快速过滤层
- 默认安全：默认 ASK_FOR_WRITES，写操作需用户确认
- 模式可热切换：用户可随时通过 /permission set 切换模式
"""

from __future__ import annotations

from enum import Enum


class PermissionMode(Enum):
    """权限模式。"""

    ALLOW_ALL = "allow_all"              # 全部允许
    ASK_FOR_WRITES = "ask_for_writes"    # 仅写入操作询问
    ASK_FOR_BASH = "ask_for_bash"        # 仅 Bash 询问
    ASK_FOR_ALL = "ask_for_all"          # 全部询问
    DENY_ALL = "deny_all"                # 全部拒绝
    CUSTOM_RULES = "custom_rules"        # 自定义规则
    PLAN_MODE = "plan_mode"              # Plan 模式（只读，不执行任何写操作）


class PermissionModeManager:
    """权限模式管理器。

    提供模式级别的权限检查，可作为 PolicyGate 的前置过滤层。
    不同模式下，工具调用的"是否允许"与"是否需要询问"逻辑不同。

    工具分类：
    - WRITE_TOOLS:     写操作工具（file_write/file_edit/shell_run）
    - DANGEROUS_TOOLS: 危险工具（shell_run）
    - READONLY_TOOLS:  只读工具（file_read/glob_find/grep_search 等）

    设计原则：
    - 默认 ASK_FOR_WRITES：写操作需用户确认，读操作直接放行
    - PLAN_MODE 强制只读：所有写操作直接拒绝（不询问）
    - CUSTOM_RULES 灵活：per-tool 配置允许/禁止
    """

    DEFAULT_MODE = PermissionMode.ASK_FOR_WRITES

    # 写操作工具集合
    WRITE_TOOLS: frozenset[str] = frozenset({"file_write", "file_edit", "shell_run"})
    # 危险工具集合（Bash/Shell 类）
    DANGEROUS_TOOLS: frozenset[str] = frozenset({"shell_run"})
    # 只读工具集合
    READONLY_TOOLS: frozenset[str] = frozenset(
        {
            "file_read",
            "glob_find",
            "grep_search",
            "list_dir",
            "web_search",
            "web_fetch",
            "todo_list",
            "skill_list",
        }
    )

    def __init__(self, mode: PermissionMode | None = None) -> None:
        """初始化，默认 ASK_FOR_WRITES。

        Args:
            mode: 初始权限模式，None 时使用 DEFAULT_MODE。
        """
        self._mode: PermissionMode = mode or self.DEFAULT_MODE
        self._custom_rules: dict[str, bool] = {}  # tool_name -> allowed

    def set_mode(self, mode: PermissionMode) -> None:
        """设置权限模式。

        Args:
            mode: 目标模式。
        """
        self._mode = mode

    def get_mode(self) -> PermissionMode:
        """获取当前模式。

        Returns:
            当前权限模式。
        """
        return self._mode

    def set_custom_rule(self, tool_name: str, allowed: bool) -> None:
        """设置自定义规则。

        仅在 CUSTOM_RULES 模式下生效。

        Args:
            tool_name: 工具名。
            allowed: 是否允许。
        """
        self._custom_rules[tool_name] = allowed

    def check(self, tool_name: str, args: dict[str, object]) -> tuple[bool, str]:
        """检查工具调用是否允许。

        返回 (allowed, reason)。allowed=False 时 reason 描述拒绝原因。
        注意：allowed=True 不代表"无需询问"，是否需要询问由 should_ask 判断。

        Args:
            tool_name: 工具名。
            args: 工具参数（当前未使用，预留扩展）。

        Returns:
            (是否允许, 原因) 元组。
        """
        del args  # 预留扩展，当前未使用

        if self._mode is PermissionMode.ALLOW_ALL:
            return True, "ALLOW_ALL 模式：全部允许"

        if self._mode is PermissionMode.DENY_ALL:
            return False, "DENY_ALL 模式：全部拒绝"

        if self._mode is PermissionMode.ASK_FOR_WRITES:
            # 写操作询问，读操作允许
            if tool_name in self.WRITE_TOOLS:
                return True, "ASK_FOR_WRITES 模式：写操作允许但需询问"
            return True, "ASK_FOR_WRITES 模式：读操作允许"

        if self._mode is PermissionMode.ASK_FOR_BASH:
            # Bash 询问，其他允许
            if tool_name in self.DANGEROUS_TOOLS:
                return True, "ASK_FOR_BASH 模式：Bash 操作允许但需询问"
            return True, "ASK_FOR_BASH 模式：非 Bash 操作允许"

        if self._mode is PermissionMode.ASK_FOR_ALL:
            # 全部询问，但都允许（询问由 should_ask 处理）
            return True, "ASK_FOR_ALL 模式：允许但需询问"

        if self._mode is PermissionMode.CUSTOM_RULES:
            if tool_name in self._custom_rules:
                allowed = self._custom_rules[tool_name]
                if allowed:
                    return True, f"CUSTOM_RULES 模式：工具 {tool_name} 已允许"
                return False, f"CUSTOM_RULES 模式：工具 {tool_name} 已禁止"
            # 未配置规则的工具默认拒绝（安全默认）
            return False, f"CUSTOM_RULES 模式：工具 {tool_name} 未配置规则，默认拒绝"

        if self._mode is PermissionMode.PLAN_MODE:
            # Plan 模式：只读工具允许，写操作拒绝
            if tool_name in self.READONLY_TOOLS:
                return True, "PLAN_MODE 模式：只读工具允许"
            return False, "PLAN_MODE 模式：写操作被禁止"

        # 不应到达此处
        return False, f"未知权限模式：{self._mode}"

    def should_ask(self, tool_name: str) -> bool:
        """当前模式下是否需要询问用户。

        Args:
            tool_name: 工具名。

        Returns:
            True 表示需要询问用户确认。
        """
        if self._mode is PermissionMode.ALLOW_ALL:
            return False

        if self._mode is PermissionMode.DENY_ALL:
            return False  # 直接拒绝，无需询问

        if self._mode is PermissionMode.ASK_FOR_WRITES:
            return tool_name in self.WRITE_TOOLS

        if self._mode is PermissionMode.ASK_FOR_BASH:
            return tool_name in self.DANGEROUS_TOOLS

        if self._mode is PermissionMode.ASK_FOR_ALL:
            return True

        if self._mode is PermissionMode.CUSTOM_RULES:
            # 自定义规则下，已显式允许/禁止的不询问
            # 未配置规则的工具在 check 阶段已拒绝
            return False

        if self._mode is PermissionMode.PLAN_MODE:
            return False  # 只读直接放行，写操作直接拒绝

        return False

    def get_description(self) -> str:
        """返回当前模式的描述文本。

        Returns:
            模式描述。
        """
        descriptions: dict[PermissionMode, str] = {
            PermissionMode.ALLOW_ALL: "全部允许（所有工具直接放行，不询问）",
            PermissionMode.ASK_FOR_WRITES: "仅写入操作询问（读操作直接放行）",
            PermissionMode.ASK_FOR_BASH: "仅 Bash 询问（其他操作直接放行）",
            PermissionMode.ASK_FOR_ALL: "全部询问（所有工具都需用户确认）",
            PermissionMode.DENY_ALL: "全部拒绝（锁定模式，禁止所有工具）",
            PermissionMode.CUSTOM_RULES: "自定义规则（按 per-tool 配置决定）",
            PermissionMode.PLAN_MODE: "Plan 模式（只读，禁止任何写操作）",
        }
        return descriptions.get(self._mode, f"未知模式：{self._mode}")

    @staticmethod
    def list_modes() -> list[tuple[str, str]]:
        """列出所有权限模式。

        Returns:
            (模式值, 描述) 元组列表。
        """
        return [
            (PermissionMode.ALLOW_ALL.value, "全部允许"),
            (PermissionMode.ASK_FOR_WRITES.value, "仅写入操作询问"),
            (PermissionMode.ASK_FOR_BASH.value, "仅 Bash 询问"),
            (PermissionMode.ASK_FOR_ALL.value, "全部询问"),
            (PermissionMode.DENY_ALL.value, "全部拒绝"),
            (PermissionMode.CUSTOM_RULES.value, "自定义规则"),
            (PermissionMode.PLAN_MODE.value, "Plan 模式（只读）"),
        ]
