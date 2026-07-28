"""记忆层 IO 工具与路径管理。

对应 spec SubTask 10.1：记忆管线的文件 IO 层。

设计依据：
- 保持与 scripts/ 原有产物格式完全一致（JSONL 行格式、ensure_ascii=False）
- 路径参数化：MemoryPaths 封装所有产物路径，不硬编码
- 纯 IO 层无 Agently 依赖，便于单元测试

产物文件清单（与 scripts/ 一致）：
- raw_events.jsonl
- consolidated_sessions.jsonl
- candidate_memories.jsonl
- event_index.jsonl
- semantic_rules.jsonl
- kept_candidates.jsonl
- promotion_report.json
- task_brief.json
- heartbeat_state.json（在 memory_dir 父目录）
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


# ============================================================
# JSONL 读写工具
# ============================================================


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """读取 JSONL 文件并解析为 dict 列表。

    与 scripts/ 的 read_jsonl 实现一致：
    - UTF-8 编码
    - 跳过空行
    - 每行一个 JSON 对象

    Args:
        path: JSONL 文件路径。

    Returns:
        dict 列表。

    Raises:
        FileNotFoundError: 文件不存在时。
    """
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    """写入 JSONL 文件。

    与 scripts/ 的 write_jsonl 实现一致：
    - UTF-8 编码
    - ensure_ascii=False（保留中文）
    - 每行一个 JSON 对象，末尾换行
    - 自动创建父目录

    Args:
        path: JSONL 文件路径。
        rows: dict 列表。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def read_json(path: Path) -> dict[str, Any]:
    """读取 JSON 文件。

    Args:
        path: JSON 文件路径。

    Returns:
        dict 对象。

    Raises:
        FileNotFoundError: 文件不存在时。
    """
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict[str, Any], *, indent: int = 2) -> None:
    """写入 JSON 文件。

    与 scripts/ 的 JSON 写入一致：
    - UTF-8 编码
    - ensure_ascii=False
    - indent=2 便于人工查看
    - 自动创建父目录

    Args:
        path: JSON 文件路径。
        data: dict 对象。
        indent: 缩进空格数。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=indent),
        encoding="utf-8",
    )


# ============================================================
# 记忆路径管理
# ============================================================


@dataclass
class MemoryPaths:
    """记忆文件路径管理。

    封装所有产物文件路径，避免硬编码。
    与 scripts/ 的产物布局一致：

    memory_dir/
    ├── raw_events.jsonl
    ├── consolidated_sessions.jsonl
    ├── candidate_memories.jsonl
    ├── event_index.jsonl
    ├── semantic_rules.jsonl
    ├── kept_candidates.jsonl
    ├── promotion_report.json
    └── task_brief.json

    heartbeat_state.json 放在 memory_dir 父目录（与 scripts/ 一致）。

    属性说明：
    - memory_dir: 记忆文件存放目录
    - state_dir: 心跳状态文件存放目录（默认为 memory_dir 父目录）
    """

    memory_dir: Path
    state_dir: Path | None = None

    def __post_init__(self) -> None:
        """初始化 state_dir 默认值。"""
        if self.state_dir is None:
            self.state_dir = self.memory_dir.parent

    # ------------------------------------------------------------
    # Raw Episodic 层路径
    # ------------------------------------------------------------

    @property
    def raw_events_path(self) -> Path:
        """raw_events.jsonl 路径。"""
        return self.memory_dir / "raw_events.jsonl"

    @property
    def event_index_path(self) -> Path:
        """event_index.jsonl 路径。"""
        return self.memory_dir / "event_index.jsonl"

    # ------------------------------------------------------------
    # Consolidated Episodic 层路径
    # ------------------------------------------------------------

    @property
    def consolidated_sessions_path(self) -> Path:
        """consolidated_sessions.jsonl 路径。"""
        return self.memory_dir / "consolidated_sessions.jsonl"

    @property
    def candidate_memories_path(self) -> Path:
        """candidate_memories.jsonl 路径。"""
        return self.memory_dir / "candidate_memories.jsonl"

    # ------------------------------------------------------------
    # Semantic-Policy 层路径
    # ------------------------------------------------------------

    @property
    def semantic_rules_path(self) -> Path:
        """semantic_rules.jsonl 路径。"""
        return self.memory_dir / "semantic_rules.jsonl"

    @property
    def kept_candidates_path(self) -> Path:
        """kept_candidates.jsonl 路径。"""
        return self.memory_dir / "kept_candidates.jsonl"

    @property
    def promotion_report_path(self) -> Path:
        """promotion_report.json 路径。"""
        return self.memory_dir / "promotion_report.json"

    # ------------------------------------------------------------
    # Working Memory 层路径
    # ------------------------------------------------------------

    @property
    def task_brief_path(self) -> Path:
        """task_brief.json 路径。"""
        return self.memory_dir / "task_brief.json"

    # ------------------------------------------------------------
    # 心跳状态路径
    # ------------------------------------------------------------

    @property
    def heartbeat_state_path(self) -> Path:
        """heartbeat_state.json 路径。"""
        assert self.state_dir is not None
        return self.state_dir / "heartbeat_state.json"

    # ------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------

    def ensure_dirs(self) -> None:
        """确保所有目录存在。"""
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        assert self.state_dir is not None
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def all_paths(self) -> list[Path]:
        """返回所有产物文件路径（不含 state）。"""
        return [
            self.raw_events_path,
            self.event_index_path,
            self.consolidated_sessions_path,
            self.candidate_memories_path,
            self.semantic_rules_path,
            self.kept_candidates_path,
            self.promotion_report_path,
            self.task_brief_path,
        ]
