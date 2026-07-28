"""工具注册与调用回路层。

对应 spec 的"工具调用回路" Requirement 与概念导论 T2（环境行动接口）：
- 工具不只返回知识，还允许写文件、运行命令、操作代码仓库
- 统一工具接口保证所有工具共享 name/schema/execute/error_format
- 参数校验由代码执行（T4），不依赖模型自觉
- 风险等级与权限控制为 Task 8 预留接口

设计依据：
- 抽取靠模型，治理靠代码：工具选择由模型决策，参数校验与风险分级由代码执行
- 能用确定性机制表达的约束不写成自然语言：参数 schema、风险等级均为代码约束
- 工具层不直接依赖 agent 层，转换逻辑放在 registry 适配层
"""

from src.tools.base import (
    ParameterValidationError,
    RiskLevel,
    ToolBase,
    ToolError,
    ToolNotFoundError,
    ToolResult,
)
from src.tools.registry import ToolRegistry

__all__ = [
    "ParameterValidationError",
    "RiskLevel",
    "ToolBase",
    "ToolError",
    "ToolNotFoundError",
    "ToolRegistry",
    "ToolResult",
]
