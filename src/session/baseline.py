"""可恢复工作基线。

对应 spec SubTask 11.4：实现可恢复工作基线（会话结束前提交、记录进度）。

工作基线是会话结束前提交的可恢复状态：
- commit_hash: Git commit hash（代码快照）
- progress_snapshot: 进度快照（做过什么、剩下什么）
- workspace_path: 工作空间路径
- notes: 基线备注（如"已完成 API 实现，待补充测试"）

跨会话恢复时，从基线恢复：
1. git checkout 到 commit_hash（恢复代码状态）
2. 加载 progress_snapshot（恢复任务进度）
3. 读取 notes（了解上次结束时的状态）

设计依据：
- 可恢复工作基线在会话结束前生效：会话结束前调用 save_baseline
- 跨会话恢复不依赖聊天历史：从基线的 commit_hash 与 progress 恢复
- 基线是不可变快照：保存后不修改，按时间戳追溯
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from src.session.progress import Progress
from src.session.types import Session


# ============================================================
# 工作基线
# ============================================================


@dataclass
class WorkBaseline:
    """可恢复工作基线。

    会话结束前提交的可恢复状态，包含代码快照与进度快照。

    属性说明：
    - baseline_id: 基线唯一标识
    - session_id: 关联的会话 ID
    - timestamp: 基线创建时间（ISO 格式）
    - commit_hash: Git commit hash（代码快照）
    - progress_state: Progress 的序列化 dict
    - workspace_path: 工作空间路径
    - task_intent: 任务意图（便于恢复时了解目标）
    - notes: 基线备注（如"已完成 API 实现，待补充测试"）
    - metadata: 附加元数据
    """

    baseline_id: str
    session_id: str
    timestamp: str
    commit_hash: str
    progress_state: dict[str, Any] = field(default_factory=dict)
    workspace_path: str = ""
    task_intent: str = ""
    notes: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "baseline_id": self.baseline_id,
            "session_id": self.session_id,
            "timestamp": self.timestamp,
            "commit_hash": self.commit_hash,
            "progress_state": dict(self.progress_state),
            "workspace_path": self.workspace_path,
            "task_intent": self.task_intent,
            "notes": self.notes,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorkBaseline":
        """从 dict 构造。"""
        return cls(
            baseline_id=str(data["baseline_id"]),
            session_id=str(data["session_id"]),
            timestamp=str(data["timestamp"]),
            commit_hash=str(data["commit_hash"]),
            progress_state=dict(data.get("progress_state") or {}),
            workspace_path=str(data.get("workspace_path", "")),
            task_intent=str(data.get("task_intent", "")),
            notes=str(data.get("notes", "")),
            metadata=dict(data.get("metadata") or {}),
        )

    def restore_progress(self) -> Progress | None:
        """从基线恢复 Progress。

        Returns:
            Progress 对象，无进度快照时返回 None。
        """
        if not self.progress_state:
            return None
        return Progress.from_dict(self.progress_state)


# ============================================================
# 基线管理器
# ============================================================


class BaselineManager:
    """可恢复工作基线管理器。

    管理工作基线的创建、保存、加载。
    所有基线持久化到文件系统，便于跨会话恢复。

    文件布局：
    base_dir/
    └── baselines/
        ├── {baseline_id}.json
        └── ...

    使用示例：
        manager = BaselineManager(base_dir=Path("/data/state"))
        baseline = manager.save_baseline(
            session, progress, commit_hash="abc123",
            notes="已完成 API 实现"
        )
        latest = manager.load_baseline(session_id="s-001")
        info = manager.restore_info(session_id="s-001")
    """

    def __init__(self, base_dir: Path) -> None:
        """初始化基线管理器。

        Args:
            base_dir: 基础目录（baselines 子目录的父目录）。
        """
        self._base_dir = base_dir
        self._baselines_dir = base_dir / "baselines"

    # ------------------------------------------------------------
    # 保存与加载
    # ------------------------------------------------------------

    def save_baseline(
        self,
        session: Session,
        progress: Progress,
        *,
        commit_hash: str,
        notes: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> WorkBaseline:
        """保存工作基线。

        在会话结束前调用，提交可恢复的工作状态。

        Args:
            session: 会话对象。
            progress: 进度工件。
            commit_hash: Git commit hash（代码快照）。
            notes: 基线备注。
            metadata: 附加元数据。

        Returns:
            保存的 WorkBaseline 对象。
        """
        baseline = WorkBaseline(
            baseline_id=self._generate_id("bl"),
            session_id=session.session_id,
            timestamp=datetime.now().isoformat(),
            commit_hash=commit_hash,
            progress_state=progress.to_dict(),
            workspace_path=session.workspace_path,
            task_intent=session.task_intent,
            notes=notes,
            metadata=metadata or {},
        )
        self._write_json(
            self._baselines_dir / f"{baseline.baseline_id}.json",
            baseline.to_dict(),
        )
        return baseline

    def load_baseline(self, baseline_id: str) -> WorkBaseline | None:
        """按 ID 加载基线。

        Args:
            baseline_id: 基线 ID。

        Returns:
            WorkBaseline 对象，不存在时返回 None。
        """
        path = self._baselines_dir / f"{baseline_id}.json"
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return WorkBaseline.from_dict(data)

    def load_latest_baseline(self, session_id: str) -> WorkBaseline | None:
        """加载会话的最近基线。

        Args:
            session_id: 会话 ID。

        Returns:
            最近的 WorkBaseline 对象，无基线时返回 None。
        """
        baselines = self.list_baselines(session_id)
        return baselines[0] if baselines else None

    def list_baselines(self, session_id: str | None = None) -> list[WorkBaseline]:
        """列出基线。

        Args:
            session_id: 可选会话 ID 过滤，None 表示列出所有。

        Returns:
            WorkBaseline 列表（按时间戳降序）。
        """
        if not self._baselines_dir.is_dir():
            return []
        baselines: list[WorkBaseline] = []
        for path in self._baselines_dir.glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            bl = WorkBaseline.from_dict(data)
            if session_id is None or bl.session_id == session_id:
                baselines.append(bl)
        baselines.sort(key=lambda b: b.timestamp, reverse=True)
        return baselines

    # ------------------------------------------------------------
    # 恢复信息
    # ------------------------------------------------------------

    def restore_info(
        self, session_id: str
    ) -> dict[str, Any] | None:
        """获取会话的恢复信息。

        跨会话恢复时调用，返回最近基线的恢复信息：
        - commit_hash: 代码快照
        - progress: 恢复的 Progress 对象
        - task_intent: 任务意图
        - notes: 上次结束时的备注
        - workspace_path: 工作空间路径

        Args:
            session_id: 会话 ID。

        Returns:
            恢复信息 dict，无基线时返回 None。
        """
        baseline = self.load_latest_baseline(session_id)
        if baseline is None:
            return None

        progress = baseline.restore_progress()
        return {
            "baseline_id": baseline.baseline_id,
            "commit_hash": baseline.commit_hash,
            "progress": progress,
            "task_intent": baseline.task_intent,
            "notes": baseline.notes,
            "workspace_path": baseline.workspace_path,
            "timestamp": baseline.timestamp,
        }

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    @staticmethod
    def _generate_id(prefix: str) -> str:
        """生成唯一 ID。

        Args:
            prefix: ID 前缀。

        Returns:
            唯一 ID。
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
