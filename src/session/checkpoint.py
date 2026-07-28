"""Checkpoint 与 Handoff。

对应 spec SubTask 11.3：实现 Checkpoint 与 Handoff（状态快照、交接工件）。

两个核心工件：
- Checkpoint: 会话状态快照（Session + Progress 的序列化）
- Handoff: 交接工件（从一个会话到另一个会话的显式交接）

设计依据：
- 上下文窗口不等于任务状态：状态快照独立持久化
- 跨会话恢复：从 Checkpoint 恢复 Session 与 Progress，不依赖聊天历史
- 显式交接：Handoff 携带上下文与指示，用于子 Agent 间或人工交接
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.session.progress import Progress
from src.session.types import Session

if TYPE_CHECKING:
    # 仅用于类型注解，运行时延迟导入避免循环依赖
    from src.context.window import ContextWindow


# ============================================================
# Checkpoint：状态快照
# ============================================================


@dataclass
class Checkpoint:
    """状态快照。

    在关键节点保存 Session 与 Progress 的完整状态，用于跨会话恢复。
    4.2 扩展：同时保存对话历史（conversation_state），支持 /resume 恢复完整上下文。

    属性说明：
    - checkpoint_id: 快照唯一标识
    - session_id: 关联的会话 ID
    - timestamp: 快照时间（ISO 格式）
    - session_state: Session 的序列化 dict
    - progress_state: Progress 的序列化 dict
    - label: 快照标签（如 "step-5"、"before-refactor"）
    - metadata: 附加元数据
    - conversation_state: 对话历史的序列化 dict（ContextWindow.to_dict()），
        4.2 新增，旧 checkpoint 无此字段时为空 dict（向后兼容）
    """

    checkpoint_id: str
    session_id: str
    timestamp: str
    session_state: dict[str, Any]
    progress_state: dict[str, Any]
    label: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    conversation_state: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "checkpoint_id": self.checkpoint_id,
            "session_id": self.session_id,
            "timestamp": self.timestamp,
            "session_state": dict(self.session_state),
            "progress_state": dict(self.progress_state),
            "label": self.label,
            "metadata": dict(self.metadata),
            "conversation_state": dict(self.conversation_state),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Checkpoint":
        """从 dict 构造。

        向后兼容：旧 checkpoint 无 conversation_state 字段时默认空 dict。
        """
        return cls(
            checkpoint_id=str(data["checkpoint_id"]),
            session_id=str(data["session_id"]),
            timestamp=str(data["timestamp"]),
            session_state=dict(data["session_state"]),
            progress_state=dict(data["progress_state"]),
            label=str(data.get("label", "")),
            metadata=dict(data.get("metadata") or {}),
            conversation_state=dict(data.get("conversation_state") or {}),
        )

    def restore_session(self) -> Session:
        """从快照恢复 Session。

        Returns:
            恢复的 Session 对象。
        """
        return Session.from_dict(self.session_state)

    def restore_progress(self) -> Progress:
        """从快照恢复 Progress。

        Returns:
            恢复的 Progress 对象。
        """
        return Progress.from_dict(self.progress_state)

    def restore_conversation_window(self) -> "ContextWindow | None":
        """从快照恢复对话历史窗口。

        4.2 新增：恢复 ContextWindow 对象，包含完整的多轮对话历史
        （含 category/is_pinned/meta 等元数据）。

        Returns:
            恢复的 ContextWindow 对象；conversation_state 为空时返回 None。
        """
        if not self.conversation_state:
            return None
        # 延迟导入避免循环依赖（src.context 依赖 src.agent.types）
        from src.context.window import ContextWindow

        return ContextWindow.from_dict(self.conversation_state)


# ============================================================
# Handoff：交接工件
# ============================================================


@dataclass
class Handoff:
    """交接工件。

    用于显式交接：从一个会话到另一个会话传递上下文与进度。
    典型场景：
    - 子 Agent 完成子任务后交接给主 Agent
    - 人工交接（如换班、换人）
    - 会话迁移（如从开发环境到测试环境）

    属性说明：
    - handoff_id: 交接唯一标识
    - from_session_id: 源会话 ID
    - to_session_id: 目标会话 ID
    - timestamp: 交接时间
    - context: 交接上下文（任务意图、已完成项摘要、关键决策）
    - progress_state: Progress 的序列化 dict
    - instructions: 给下一个会话的指示
    - metadata: 附加元数据
    """

    handoff_id: str
    from_session_id: str
    to_session_id: str
    timestamp: str
    context: dict[str, Any] = field(default_factory=dict)
    progress_state: dict[str, Any] = field(default_factory=dict)
    instructions: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "handoff_id": self.handoff_id,
            "from_session_id": self.from_session_id,
            "to_session_id": self.to_session_id,
            "timestamp": self.timestamp,
            "context": dict(self.context),
            "progress_state": dict(self.progress_state),
            "instructions": self.instructions,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Handoff":
        """从 dict 构造。"""
        return cls(
            handoff_id=str(data["handoff_id"]),
            from_session_id=str(data["from_session_id"]),
            to_session_id=str(data["to_session_id"]),
            timestamp=str(data["timestamp"]),
            context=dict(data.get("context") or {}),
            progress_state=dict(data.get("progress_state") or {}),
            instructions=str(data.get("instructions", "")),
            metadata=dict(data.get("metadata") or {}),
        )

    def restore_progress(self) -> Progress:
        """从交接恢复 Progress。

        Returns:
            恢复的 Progress 对象。
        """
        if not self.progress_state:
            return Progress(session_id="")
        return Progress.from_dict(self.progress_state)


# ============================================================
# 检查点管理器
# ============================================================


class CheckpointManager:
    """检查点管理器。

    管理 Checkpoint 与 Handoff 的创建、保存、加载。
    所有工件持久化到文件系统，便于跨会话恢复。

    文件布局：
    base_dir/
    ├── checkpoints/
    │   ├── {checkpoint_id}.json
    │   └── ...
    └── handoffs/
        ├── {handoff_id}.json
        └── ...

    使用示例：
        manager = CheckpointManager(base_dir=Path("/data/state"))
        cp = manager.save_checkpoint(session, progress, label="step-5")
        restored = manager.load_checkpoint(cp.checkpoint_id)
        handoff = manager.create_handoff(session, "s-002", progress, ...)
    """

    def __init__(self, base_dir: Path) -> None:
        """初始化检查点管理器。

        Args:
            base_dir: 基础目录（checkpoints 与 handoffs 子目录的父目录）。
        """
        self._base_dir = base_dir
        self._checkpoints_dir = base_dir / "checkpoints"
        self._handoffs_dir = base_dir / "handoffs"

    # ------------------------------------------------------------
    # Checkpoint 操作
    # ------------------------------------------------------------

    def save_checkpoint(
        self,
        session: Session,
        progress: Progress,
        *,
        label: str = "",
        metadata: dict[str, Any] | None = None,
        conversation_window: "ContextWindow | None" = None,
    ) -> Checkpoint:
        """保存检查点。

        4.2 扩展：支持保存对话历史（conversation_window）。

        Args:
            session: 会话对象。
            progress: 进度工件。
            label: 快照标签。
            metadata: 附加元数据。
            conversation_window: 可选的对话历史窗口。非 None 时序列化到
                checkpoint.conversation_state，支持 /resume 恢复完整对话。

        Returns:
            保存的 Checkpoint 对象。
        """
        conversation_state = (
            conversation_window.to_dict() if conversation_window is not None else {}
        )
        checkpoint = Checkpoint(
            checkpoint_id=self._generate_id("cp"),
            session_id=session.session_id,
            timestamp=datetime.now().isoformat(),
            session_state=session.to_dict(),
            progress_state=progress.to_dict(),
            label=label,
            metadata=metadata or {},
            conversation_state=conversation_state,
        )
        self._write_json(
            self._checkpoints_dir / f"{checkpoint.checkpoint_id}.json",
            checkpoint.to_dict(),
        )
        return checkpoint

    def load_checkpoint(self, checkpoint_id: str) -> Checkpoint | None:
        """加载检查点。

        Args:
            checkpoint_id: 检查点 ID。

        Returns:
            Checkpoint 对象，不存在时返回 None。
        """
        path = self._checkpoints_dir / f"{checkpoint_id}.json"
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return Checkpoint.from_dict(data)

    def list_checkpoints(self, session_id: str | None = None) -> list[Checkpoint]:
        """列出检查点。

        Args:
            session_id: 可选会话 ID 过滤，None 表示列出所有。

        Returns:
            Checkpoint 列表（按时间戳降序）。
        """
        if not self._checkpoints_dir.is_dir():
            return []
        checkpoints: list[Checkpoint] = []
        for path in self._checkpoints_dir.glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            cp = Checkpoint.from_dict(data)
            if session_id is None or cp.session_id == session_id:
                checkpoints.append(cp)
        checkpoints.sort(key=lambda c: c.timestamp, reverse=True)
        return checkpoints

    def latest_checkpoint(self, session_id: str) -> Checkpoint | None:
        """获取会话的最近检查点。

        Args:
            session_id: 会话 ID。

        Returns:
            最近的 Checkpoint 对象，无检查点时返回 None。
        """
        checkpoints = self.list_checkpoints(session_id)
        return checkpoints[0] if checkpoints else None

    # ------------------------------------------------------------
    # Handoff 操作
    # ------------------------------------------------------------

    def create_handoff(
        self,
        from_session: Session,
        to_session_id: str,
        progress: Progress,
        *,
        context: dict[str, Any] | None = None,
        instructions: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> Handoff:
        """创建交接工件。

        Args:
            from_session: 源会话对象。
            to_session_id: 目标会话 ID。
            progress: 进度工件。
            context: 交接上下文。
            instructions: 给下一个会话的指示。
            metadata: 附加元数据。

        Returns:
            创建的 Handoff 对象。
        """
        handoff_context = {
            "task_intent": from_session.task_intent,
            "workspace_path": from_session.workspace_path,
            "project_id": from_session.project_id,
            "completed_items": [
                item.description for item in progress.get_done()
            ],
            "remaining_items": [
                item.description for item in progress.get_remaining()
            ],
        }
        if context:
            handoff_context.update(context)

        handoff = Handoff(
            handoff_id=self._generate_id("ho"),
            from_session_id=from_session.session_id,
            to_session_id=to_session_id,
            timestamp=datetime.now().isoformat(),
            context=handoff_context,
            progress_state=progress.to_dict(),
            instructions=instructions,
            metadata=metadata or {},
        )
        self._write_json(
            self._handoffs_dir / f"{handoff.handoff_id}.json",
            handoff.to_dict(),
        )
        return handoff

    def load_handoff(self, handoff_id: str) -> Handoff | None:
        """加载交接工件。

        Args:
            handoff_id: 交接 ID。

        Returns:
            Handoff 对象，不存在时返回 None。
        """
        path = self._handoffs_dir / f"{handoff_id}.json"
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return Handoff.from_dict(data)

    def list_handoffs(self, session_id: str | None = None) -> list[Handoff]:
        """列出交接工件。

        Args:
            session_id: 可选会话 ID 过滤（匹配 from 或 to），None 表示列出所有。

        Returns:
            Handoff 列表（按时间戳降序）。
        """
        if not self._handoffs_dir.is_dir():
            return []
        handoffs: list[Handoff] = []
        for path in self._handoffs_dir.glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            ho = Handoff.from_dict(data)
            if session_id is None or session_id in (ho.from_session_id, ho.to_session_id):
                handoffs.append(ho)
        handoffs.sort(key=lambda h: h.timestamp, reverse=True)
        return handoffs

    def apply_handoff(self, handoff: Handoff) -> tuple[Session, Progress]:
        """应用交接工件。

        根据交接工件恢复目标会话的 Session 与 Progress。
        Session 的元数据来自交接上下文。

        Args:
            handoff: 交接工件。

        Returns:
            (Session, Progress) 元组。
        """
        context = handoff.context
        session = Session.create(
            session_id=handoff.to_session_id,
            project_id=str(context.get("project_id", "")),
            task_intent=str(context.get("task_intent", "")),
            workspace_path=str(context.get("workspace_path", "")),
            parent_session_id=handoff.from_session_id,
        )
        session.record_event(
            "handoff_received",
            f"从会话 {handoff.from_session_id} 接收交接",
            metadata={"handoff_id": handoff.handoff_id},
        )
        progress = handoff.restore_progress()
        return session, progress

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    @staticmethod
    def _generate_id(prefix: str) -> str:
        """生成唯一 ID。

        Args:
            prefix: ID 前缀。

        Returns:
            唯一 ID（格式 "{prefix}-{uuid短码}"）。
        """
        return f"{prefix}-{uuid.uuid4().hex[:8]}"

    @staticmethod
    def _write_json(path: Path, data: dict[str, Any]) -> None:
        """写入 JSON 文件。

        Args:
            path: 文件路径。
            data: dict 对象。
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
