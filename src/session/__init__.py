"""Session 与跨会话状态模块。

对应 spec Task 11：实现 Session 与跨会话状态。

模块结构：
- types: Session / SessionStatus / SessionMeta / SessionHistory 数据结构
- progress: Progress 工件（记录做过什么、剩下什么）
- checkpoint: Checkpoint 与 Handoff（状态快照与交接工件）
- baseline: 可恢复工作基线（会话结束前提交、记录进度）

设计依据：
- 上下文窗口不等于任务状态：Session 状态独立持久化，不依赖聊天历史
- 跨会话恢复：从 Progress 和 Checkpoint 恢复，不回灌聊天摘要
- 可恢复工作基线：会话结束前提交代码、记录进度、保持可继续工作的基线
"""

from src.session.baseline import BaselineManager, WorkBaseline
from src.session.checkpoint import Checkpoint, CheckpointManager, Handoff
from src.session.progress import Progress, ProgressItem, ProgressStatus
from src.session.types import (
    Session,
    SessionHistory,
    SessionMeta,
    SessionStatus,
)

__all__ = [
    "BaselineManager",
    "Checkpoint",
    "CheckpointManager",
    "Handoff",
    "Progress",
    "ProgressItem",
    "ProgressStatus",
    "Session",
    "SessionHistory",
    "SessionMeta",
    "SessionStatus",
    "WorkBaseline",
]
