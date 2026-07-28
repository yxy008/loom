"""Session 数据结构。

对应 spec SubTask 11.1：定义 Session 对象（会话身份、历史、状态）。

设计依据：
- 上下文窗口不等于任务状态：Session 状态独立持久化
- 跨会话恢复：从 Session 状态恢复，不依赖聊天历史
- 会话身份：每个 Session 有唯一 session_id 与 run_id

Session 对象包含：
- 元数据（SessionMeta）：会话身份、项目、创建时间、父会话
- 状态（SessionStatus）：ACTIVE / PAUSED / COMPLETED / TERMINATED
- 历史（SessionHistory）：消息历史（轻量，仅记录关键事件）
- 契约 ID：关联的任务契约
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class SessionStatus(Enum):
    """会话状态枚举。

    状态流转：
    ACTIVE → PAUSED（用户暂停）
    ACTIVE → COMPLETED（任务完成）
    ACTIVE → TERMINATED（异常终止）
    PAUSED → ACTIVE（恢复）
    """

    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    TERMINATED = "terminated"


@dataclass
class SessionMeta:
    """会话元数据。

    记录会话的身份信息，用于跨会话追踪与交接。

    属性说明：
    - session_id: 会话唯一标识
    - run_id: 运行实例标识（同一会话可多次运行）
    - project_id: 项目标识
    - created_at: 创建时间（ISO 格式字符串）
    - parent_session_id: 父会话标识（子 Agent 协作时用）
    - contract_id: 关联的任务契约 ID
    """

    session_id: str
    run_id: str = ""
    project_id: str = ""
    created_at: str = ""
    parent_session_id: str | None = None
    contract_id: str | None = None

    def __post_init__(self) -> None:
        """初始化默认值。"""
        if not self.run_id:
            self.run_id = self.session_id
        if not self.created_at:
            self.created_at = datetime.now().isoformat()

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "session_id": self.session_id,
            "run_id": self.run_id,
            "project_id": self.project_id,
            "created_at": self.created_at,
            "parent_session_id": self.parent_session_id,
            "contract_id": self.contract_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionMeta":
        """从 dict 构造。"""
        return cls(
            session_id=str(data["session_id"]),
            run_id=str(data.get("run_id", "")),
            project_id=str(data.get("project_id", "")),
            created_at=str(data.get("created_at", "")),
            parent_session_id=data.get("parent_session_id"),
            contract_id=data.get("contract_id"),
        )


@dataclass
class HistoryEntry:
    """历史条目。

    轻量记录会话中的关键事件（不记录完整消息内容）。

    属性说明：
    - timestamp: 时间戳（ISO 格式）
    - event_type: 事件类型（如 step / decision / error）
    - description: 事件描述
    - metadata: 附加上下文
    """

    timestamp: str
    event_type: str
    description: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "timestamp": self.timestamp,
            "event_type": self.event_type,
            "description": self.description,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HistoryEntry":
        """从 dict 构造。"""
        return cls(
            timestamp=str(data["timestamp"]),
            event_type=str(data["event_type"]),
            description=str(data["description"]),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class SessionHistory:
    """会话历史。

    轻量记录会话中的关键事件，不记录完整消息内容。
    跨会话恢复时不依赖聊天历史，而是依赖 Progress 与 Checkpoint。

    属性说明：
    - entries: 历史条目列表
    """

    entries: list[HistoryEntry] = field(default_factory=list)

    def add_entry(
        self,
        event_type: str,
        description: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> HistoryEntry:
        """添加历史条目。

        Args:
            event_type: 事件类型。
            description: 事件描述。
            metadata: 附加上下文。

        Returns:
            添加的历史条目。
        """
        entry = HistoryEntry(
            timestamp=datetime.now().isoformat(),
            event_type=event_type,
            description=description,
            metadata=metadata or {},
        )
        self.entries.append(entry)
        return entry

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {"entries": [entry.to_dict() for entry in self.entries]}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionHistory":
        """从 dict 构造。"""
        return cls(
            entries=[
                HistoryEntry.from_dict(entry)
                for entry in (data.get("entries") or [])
            ]
        )

    def __len__(self) -> int:
        """返回历史条目数量。"""
        return len(self.entries)


@dataclass
class Session:
    """会话对象。

    对应 spec SubTask 11.1：会话身份、历史、状态。

    Session 是跨会话状态的核心载体：
    - 元数据标识会话身份
    - 状态记录当前生命周期阶段
    - 历史记录关键事件
    - 进度由 Progress 工件单独管理（见 progress.py）

    属性说明：
    - meta: 会话元数据
    - status: 会话状态
    - history: 会话历史
    - task_intent: 任务意图（用户提交的任务描述）
    - workspace_path: 工作空间路径
    """

    meta: SessionMeta
    status: SessionStatus = SessionStatus.ACTIVE
    history: SessionHistory = field(default_factory=SessionHistory)
    task_intent: str = ""
    workspace_path: str = ""

    def __post_init__(self) -> None:
        """初始化默认值。"""
        if not self.meta.created_at:
            self.meta.created_at = datetime.now().isoformat()

    @property
    def session_id(self) -> str:
        """返回会话 ID。"""
        return self.meta.session_id

    @property
    def run_id(self) -> str:
        """返回运行 ID。"""
        return self.meta.run_id

    @property
    def project_id(self) -> str:
        """返回项目 ID。"""
        return self.meta.project_id

    def is_active(self) -> bool:
        """判断会话是否活跃。"""
        return self.status is SessionStatus.ACTIVE

    def is_terminated(self) -> bool:
        """判断会话是否已终止（完成或异常）。"""
        return self.status in (SessionStatus.COMPLETED, SessionStatus.TERMINATED)

    def record_event(
        self,
        event_type: str,
        description: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """记录会话事件。

        Args:
            event_type: 事件类型。
            description: 事件描述。
            metadata: 附加上下文。
        """
        self.history.add_entry(event_type, description, metadata=metadata)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "meta": self.meta.to_dict(),
            "status": self.status.value,
            "history": self.history.to_dict(),
            "task_intent": self.task_intent,
            "workspace_path": self.workspace_path,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Session":
        """从 dict 构造。"""
        return cls(
            meta=SessionMeta.from_dict(data["meta"]),
            status=SessionStatus(data.get("status", "active")),
            history=SessionHistory.from_dict(data.get("history") or {}),
            task_intent=str(data.get("task_intent", "")),
            workspace_path=str(data.get("workspace_path", "")),
        )

    @classmethod
    def create(
        cls,
        session_id: str,
        *,
        project_id: str = "",
        task_intent: str = "",
        workspace_path: str = "",
        contract_id: str | None = None,
        parent_session_id: str | None = None,
    ) -> "Session":
        """工厂方法：创建新会话。

        Args:
            session_id: 会话唯一标识。
            project_id: 项目标识。
            task_intent: 任务意图。
            workspace_path: 工作空间路径。
            contract_id: 关联的任务契约 ID。
            parent_session_id: 父会话标识。

        Returns:
            新建的 Session 对象。
        """
        return cls(
            meta=SessionMeta(
                session_id=session_id,
                project_id=project_id,
                contract_id=contract_id,
                parent_session_id=parent_session_id,
            ),
            task_intent=task_intent,
            workspace_path=workspace_path,
        )
