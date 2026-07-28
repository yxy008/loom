"""Loom 版本记录。

对应 spec SubTask 18.3：Loom 版本化（VersionedTrace / VersionedConfig）。

设计依据：
- 跨版本回归：用旧版本的 Trace 在新版本上跑 Eval，对比归因结果
- 版本追溯：每个 Trace 都关联到具体的 Loom 版本
- 配置漂移检测：对比不同版本的配置差异

数据模型：
- LoomVersion:  Loom 系统版本（语义化版本 + commit + 构建时间）
- VersionedTrace:  带 Loom 版本的 Trace
- VersionedConfig: 带 Loom 版本的配置快照
- VersionRecord:   版本记录条目（版本 + 时间 + 变更说明 + 关联 Traces）
- VersionLog:      版本日志（多个 VersionRecord）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from src.observability.trace import Trace


# ============================================================
# LoomVersion：Loom 系统版本
# ============================================================


@dataclass
class LoomVersion:
    """Loom 系统版本。

    属性说明：
    - version: 语义化版本（如 0.1.0）
    - commit: Git commit hash（短）
    - branch: Git 分支名
    - built_at: 构建时间（ISO 8601 UTC）
    - description: 版本描述
    """

    version: str = "0.0.0"
    commit: str = ""
    branch: str = ""
    built_at: str = ""
    description: str = ""

    def __post_init__(self) -> None:
        """填充默认构建时间。"""
        if not self.built_at:
            self.built_at = datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "version": self.version,
            "commit": self.commit,
            "branch": self.branch,
            "built_at": self.built_at,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LoomVersion":
        """从 dict 构造。"""
        return cls(
            version=str(data.get("version", "0.0.0")),
            commit=str(data.get("commit", "")),
            branch=str(data.get("branch", "")),
            built_at=str(data.get("built_at", "")),
            description=str(data.get("description", "")),
        )

    def __str__(self) -> str:
        """返回可读字符串（version+commit 短）。"""
        short_commit = self.commit[:8] if self.commit else "unknown"
        return f"{self.version} ({short_commit})"

    @property
    def version_tuple(self) -> tuple[int, int, int]:
        """返回语义化版本的元组形式。"""
        parts = self.version.split(".")
        try:
            major = int(parts[0]) if len(parts) > 0 else 0
            minor = int(parts[1]) if len(parts) > 1 else 0
            patch = int(parts[2]) if len(parts) > 2 else 0
        except ValueError:
            return (0, 0, 0)
        return (major, minor, patch)

    def is_newer_than(self, other: "LoomVersion") -> bool:
        """判断是否比另一个版本新。"""
        return self.version_tuple > other.version_tuple


# ============================================================
# VersionedTrace：带版本的 Trace
# ============================================================


@dataclass
class VersionedTrace:
    """带 Loom 版本的 Trace。

    把 Trace 与产生它的 Loom 版本绑定，便于跨版本回归。

    属性说明：
    - trace: 关联的 Trace
    - loom_version: 产生此 Trace 的 Loom 版本
    - recorded_at: 记录时间
    - tags: 标签（如 "failure", "regression"）
    """

    trace: Trace
    loom_version: LoomVersion
    recorded_at: str = ""
    tags: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        """填充默认记录时间。"""
        if not self.recorded_at:
            self.recorded_at = datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "trace": self.trace.to_dict(),
            "loom_version": self.loom_version.to_dict(),
            "recorded_at": self.recorded_at,
            "tags": list(self.tags),
        }

    @property
    def run_id(self) -> str:
        """返回 Trace 的 run_id。"""
        return self.trace.run_id

    @property
    def is_failure(self) -> bool:
        """是否为失败 Trace。"""
        from src.observability.trace import TraceStatus

        return self.trace.status is TraceStatus.FAILED


# ============================================================
# VersionedConfig：带版本的配置快照
# ============================================================


@dataclass
class VersionedConfig:
    """带 Loom 版本的配置快照。

    属性说明：
    - config: 配置数据（dict）
    - loom_version: 关联的 Loom 版本
    - captured_at: 捕获时间
    - description: 配置描述
    """

    config: dict[str, Any] = field(default_factory=dict)
    loom_version: LoomVersion | None = None
    captured_at: str = ""
    description: str = ""

    def __post_init__(self) -> None:
        """填充默认捕获时间。"""
        if not self.captured_at:
            self.captured_at = datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "config": dict(self.config),
            "loom_version": (
                self.loom_version.to_dict() if self.loom_version else None
            ),
            "captured_at": self.captured_at,
            "description": self.description,
        }

    def diff(self, other: "VersionedConfig") -> dict[str, Any]:
        """对比另一个配置，返回差异。

        Args:
            other: 另一个版本化配置。

        Returns:
            差异 dict，含 added / removed / changed 三个列表。
        """
        added: dict[str, Any] = {}
        removed: dict[str, Any] = {}
        changed: dict[str, dict[str, Any]] = {}

        self_keys = set(self.config.keys())
        other_keys = set(other.config.keys())

        for key in other_keys - self_keys:
            added[key] = other.config[key]

        for key in self_keys - other_keys:
            removed[key] = self.config[key]

        for key in self_keys & other_keys:
            if self.config[key] != other.config[key]:
                changed[key] = {
                    "from": self.config[key],
                    "to": other.config[key],
                }

        return {"added": added, "removed": removed, "changed": changed}

    @property
    def is_empty_diff(self) -> bool:
        """是否为空配置。"""
        return not self.config


# ============================================================
# VersionRecord：版本记录条目
# ============================================================


@dataclass
class VersionRecord:
    """版本记录条目。

    记录一次 Loom 版本的发布与关联的 Trace。

    属性说明：
    - version: Loom 版本
    - released_at: 发布时间
    - changes: 变更说明列表
    - trace_run_ids: 关联的 Trace run_id 列表
    - is_regression: 是否包含回归（失败 Trace）
    """

    version: LoomVersion
    released_at: str = ""
    changes: list[str] = field(default_factory=list)
    trace_run_ids: list[str] = field(default_factory=list)
    is_regression: bool = False

    def __post_init__(self) -> None:
        """填充默认发布时间。"""
        if not self.released_at:
            self.released_at = datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "version": self.version.to_dict(),
            "released_at": self.released_at,
            "changes": list(self.changes),
            "trace_run_ids": list(self.trace_run_ids),
            "is_regression": self.is_regression,
        }

    def add_change(self, change: str) -> "VersionRecord":
        """添加变更说明。"""
        self.changes.append(change)
        return self

    def add_trace(self, run_id: str) -> "VersionRecord":
        """关联一个 Trace run_id。"""
        if run_id not in self.trace_run_ids:
            self.trace_run_ids.append(run_id)
        return self


# ============================================================
# VersionLog：版本日志
# ============================================================


class VersionLog:
    """版本日志：管理多个 VersionRecord。

    按时间顺序记录 Loom 的版本演进，支持按版本查询。
    """

    def __init__(self) -> None:
        """初始化版本日志。"""
        self._records: list[VersionRecord] = []

    def add_record(self, record: VersionRecord) -> "VersionLog":
        """添加版本记录。"""
        self._records.append(record)
        return self

    def get_record(self, version: str) -> VersionRecord | None:
        """按版本号获取记录。"""
        for record in self._records:
            if record.version.version == version:
                return record
        return None

    @property
    def records(self) -> list[VersionRecord]:
        """返回所有记录（按添加顺序）。"""
        return list(self._records)

    @property
    def latest(self) -> VersionRecord | None:
        """返回最新的版本记录。"""
        if not self._records:
            return None
        return self._records[-1]

    @property
    def count(self) -> int:
        """返回记录数。"""
        return len(self._records)

    def list_versions(self) -> list[str]:
        """返回所有版本号列表。"""
        return [r.version.version for r in self._records]

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "records": [r.to_dict() for r in self._records],
            "count": self.count,
        }

    def clear(self) -> None:
        """清空日志。"""
        self._records.clear()
