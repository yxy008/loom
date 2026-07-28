"""上下文入口管理层。

对应概念导论 T3（任务感知的上下文与状态管理）：
- 把"进入模型窗口的内容"从全量历史改为按任务主动组装
- 系统提示由角色、工具、记忆简报、行为指令拼装，不依赖模型自觉
- 历史裁剪保留关键信息（pinned）和最近若干步，避免上下文被噪声淹没

设计依据：
- 上下文窗口不等于任务状态：计划、进度、决策、证据独立持久化
- 抽取靠模型，治理靠代码：哪些消息被裁剪、哪些被保留由代码决定
"""

from src.context.compactor import ContextCompactor
from src.context.project_context import ProjectContext
from src.context.prompt import PromptBuilder
from src.context.repo_map import RepoMapGenerator
from src.context.window import ContextWindow, Message

__all__ = [
    "ContextCompactor",
    "ProjectContext",
    "PromptBuilder",
    "RepoMapGenerator",
    "ContextWindow",
    "Message",
]
