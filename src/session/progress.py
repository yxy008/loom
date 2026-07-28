"""Progress 工件。

对应 spec SubTask 11.2：实现 Progress 工件（记录做过什么、剩下什么）。

Progress 工件是跨会话状态的核心载体之一：
- 记录任务分解后的功能清单
- 跟踪每项的完成状态与证据
- 支持序列化持久化与跨会话恢复

设计依据：
- 上下文窗口不等于任务状态：Progress 独立持久化，不依赖聊天历史
- 完成由证据决定：每个 ProgressItem 携带 evidence（如测试通过、文件路径）
- 跨会话恢复：新会话从 Progress 恢复，知道做过什么、剩下什么
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any


class ProgressStatus(Enum):
    """进度项状态枚举。

    状态流转：
    PENDING → IN_PROGRESS（开始执行）
    IN_PROGRESS → COMPLETED（完成）
    IN_PROGRESS → FAILED（失败）
    FAILED → IN_PROGRESS（重试）
    """

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class ProgressItem:
    """进度项。

    记录单个功能点或子任务的进度。

    属性说明：
    - item_id: 项唯一标识
    - description: 项描述（功能点或子任务）
    - status: 当前状态
    - evidence: 完成证据（如测试通过、文件路径、检查结果）
    - started_at: 开始时间（ISO 格式）
    - completed_at: 完成时间（ISO 格式）
    - metadata: 附加上下文
    """

    item_id: str
    description: str
    status: ProgressStatus = ProgressStatus.PENDING
    evidence: str = ""
    started_at: str = ""
    completed_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def is_done(self) -> bool:
        """判断是否已完成。"""
        return self.status is ProgressStatus.COMPLETED

    def is_pending(self) -> bool:
        """判断是否待处理。"""
        return self.status is ProgressStatus.PENDING

    def is_failed(self) -> bool:
        """判断是否失败。"""
        return self.status is ProgressStatus.FAILED

    def mark_in_progress(self) -> None:
        """标记为进行中。"""
        self.status = ProgressStatus.IN_PROGRESS
        if not self.started_at:
            self.started_at = datetime.now().isoformat()

    def mark_completed(self, evidence: str = "") -> None:
        """标记为已完成。

        Args:
            evidence: 完成证据。
        """
        self.status = ProgressStatus.COMPLETED
        self.evidence = evidence
        self.completed_at = datetime.now().isoformat()

    def mark_failed(self, evidence: str = "") -> None:
        """标记为失败。

        Args:
            evidence: 失败原因。
        """
        self.status = ProgressStatus.FAILED
        self.evidence = evidence
        self.completed_at = datetime.now().isoformat()

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "item_id": self.item_id,
            "description": self.description,
            "status": self.status.value,
            "evidence": self.evidence,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProgressItem":
        """从 dict 构造。"""
        return cls(
            item_id=str(data["item_id"]),
            description=str(data["description"]),
            status=ProgressStatus(data.get("status", "pending")),
            evidence=str(data.get("evidence", "")),
            started_at=str(data.get("started_at", "")),
            completed_at=str(data.get("completed_at", "")),
            metadata=dict(data.get("metadata") or {}),
        )


class Progress:
    """进度工件。

    管理任务分解后的功能清单与完成状态。
    跨会话恢复时，从 Progress 知道做过什么、剩下什么。

    设计原则：
    - 完成由证据决定：每项需提供 evidence
    - 顺序无关：项可并行执行，按 item_id 索引
    - 持久化：支持 save / load 到 JSON 文件

    使用示例：
        progress = Progress(session_id="s-001")
        progress.add_item("impl-api", "实现 REST API")
        progress.add_item("write-tests", "编写测试用例")
        progress.mark_in_progress("impl-api")
        progress.mark_completed("impl-api", evidence="api 端点已实现")
        progress.save(Path("/data/progress/s-001.json"))
    """

    def __init__(self, session_id: str) -> None:
        """初始化进度工件。

        Args:
            session_id: 关联的会话 ID。
        """
        self._session_id = session_id
        self._items: dict[str, ProgressItem] = {}

    @property
    def session_id(self) -> str:
        """返回关联的会话 ID。"""
        return self._session_id

    # ------------------------------------------------------------
    # 项管理
    # ------------------------------------------------------------

    def add_item(
        self,
        item_id: str,
        description: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> ProgressItem:
        """添加进度项。

        Args:
            item_id: 项唯一标识。
            description: 项描述。
            metadata: 附加上下文。

        Returns:
            添加的 ProgressItem。

        Raises:
            ValueError: item_id 已存在时。
        """
        if item_id in self._items:
            raise ValueError(f"进度项已存在: {item_id}")
        item = ProgressItem(
            item_id=item_id,
            description=description,
            metadata=metadata or {},
        )
        self._items[item_id] = item
        return item

    def get_item(self, item_id: str) -> ProgressItem | None:
        """获取进度项。

        Args:
            item_id: 项唯一标识。

        Returns:
            ProgressItem 对象，不存在时返回 None。
        """
        return self._items.get(item_id)

    def update_item(
        self,
        item_id: str,
        status: ProgressStatus,
        evidence: str = "",
    ) -> None:
        """更新进度项状态。

        Args:
            item_id: 项唯一标识。
            status: 新状态。
            evidence: 完成证据或失败原因。

        Raises:
            KeyError: item_id 不存在时。
        """
        item = self._items.get(item_id)
        if item is None:
            raise KeyError(f"进度项不存在: {item_id}")

        if status is ProgressStatus.IN_PROGRESS:
            item.mark_in_progress()
        elif status is ProgressStatus.COMPLETED:
            item.mark_completed(evidence)
        elif status is ProgressStatus.FAILED:
            item.mark_failed(evidence)
        elif status is ProgressStatus.PENDING:
            item.status = ProgressStatus.PENDING
            item.evidence = evidence

    def mark_in_progress(self, item_id: str) -> None:
        """标记项为进行中。"""
        item = self._items.get(item_id)
        if item is None:
            raise KeyError(f"进度项不存在: {item_id}")
        item.mark_in_progress()

    def mark_completed(self, item_id: str, evidence: str = "") -> None:
        """标记项为已完成。"""
        item = self._items.get(item_id)
        if item is None:
            raise KeyError(f"进度项不存在: {item_id}")
        item.mark_completed(evidence)

    def mark_failed(self, item_id: str, evidence: str = "") -> None:
        """标记项为失败。"""
        item = self._items.get(item_id)
        if item is None:
            raise KeyError(f"进度项不存在: {item_id}")
        item.mark_failed(evidence)

    # ------------------------------------------------------------
    # 查询方法
    # ------------------------------------------------------------

    def get_done(self) -> list[ProgressItem]:
        """返回已完成的项。"""
        return [item for item in self._items.values() if item.is_done()]

    def get_remaining(self) -> list[ProgressItem]:
        """返回未完成的项（含待处理、进行中、失败）。"""
        return [item for item in self._items.values() if not item.is_done()]

    def get_pending(self) -> list[ProgressItem]:
        """返回待处理的项。"""
        return [item for item in self._items.values() if item.is_pending()]

    def get_failed(self) -> list[ProgressItem]:
        """返回失败的项。"""
        return [item for item in self._items.values() if item.is_failed()]

    def get_in_progress(self) -> list[ProgressItem]:
        """返回进行中的项。"""
        return [
            item
            for item in self._items.values()
            if item.status is ProgressStatus.IN_PROGRESS
        ]

    def all_items(self) -> list[ProgressItem]:
        """返回所有项。"""
        return list(self._items.values())

    def completion_ratio(self) -> float:
        """返回完成比例（0.0 ~ 1.0）。"""
        if not self._items:
            return 0.0
        done = len(self.get_done())
        return done / len(self._items)

    def is_all_done(self) -> bool:
        """判断是否全部完成。"""
        return bool(self._items) and all(item.is_done() for item in self._items.values())

    def __len__(self) -> int:
        """返回项总数。"""
        return len(self._items)

    def __contains__(self, item_id: object) -> bool:
        """判断项是否存在。"""
        return item_id in self._items

    # ------------------------------------------------------------
    # 序列化与持久化
    # ------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "session_id": self._session_id,
            "items": [item.to_dict() for item in self._items.values()],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Progress":
        """从 dict 构造。"""
        progress = cls(session_id=str(data["session_id"]))
        for item_data in data.get("items") or []:
            item = ProgressItem.from_dict(item_data)
            progress._items[item.item_id] = item  # noqa: SLF001
        return progress

    def save(self, path: Path) -> None:
        """保存到 JSON 文件。

        Args:
            path: 文件路径。
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: Path) -> "Progress":
        """从 JSON 文件加载。

        Args:
            path: 文件路径。

        Returns:
            Progress 对象。

        Raises:
            FileNotFoundError: 文件不存在时。
        """
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(data)
