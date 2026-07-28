"""Hooks 系统模块。

提供工具调用前后等事件的钩子机制：
- HookEvent: 事件类型枚举
- HookConfig: 单个 Hook 配置
- HookManager: Hook 管理器，加载配置并在事件触发时执行命令

设计依据：
- 治理靠代码：hook 执行由代码控制，失败不影响主流程
- pre_tool_use hook 可拦截工具调用，实现安全策略
- 配置文件路径默认为 .loom/hooks.json
"""

from src.hooks.manager import HookManager
from src.hooks.types import HookConfig, HookEvent

__all__ = [
    "HookConfig",
    "HookEvent",
    "HookManager",
]
