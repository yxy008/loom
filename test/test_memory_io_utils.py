"""记忆层 IO 工具与路径管理测试用例。

覆盖 src/memory/io_utils.py 的主要功能：
- read_jsonl / write_jsonl 读写与格式
- read_json / write_json 读写
- MemoryPaths 路径管理与属性
- UTF-8 编码与中文无乱码
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.memory.io_utils import (
    MemoryPaths,
    read_json,
    read_jsonl,
    write_json,
    write_jsonl,
)


# ============================================================
# JSONL 读写测试
# ============================================================


def test_write_jsonl_creates_parent_dir(tmp_path: Path) -> None:
    """write_jsonl 应自动创建父目录。"""
    path = tmp_path / "sub" / "data.jsonl"
    write_jsonl(path, [{"a": 1}])
    assert path.is_file()


def test_write_jsonl_utf8_chinese(tmp_path: Path) -> None:
    """write_jsonl 应保留中文（ensure_ascii=False）。"""
    path = tmp_path / "data.jsonl"
    write_jsonl(path, [{"text": "你好世界"}])
    content = path.read_text(encoding="utf-8")
    assert "你好世界" in content


def test_write_jsonl_trailing_newline(tmp_path: Path) -> None:
    """write_jsonl 应在末尾换行。"""
    path = tmp_path / "data.jsonl"
    write_jsonl(path, [{"a": 1}, {"b": 2}])
    content = path.read_text(encoding="utf-8")
    assert content.endswith("\n")


def test_read_jsonl_skips_empty_lines(tmp_path: Path) -> None:
    """read_jsonl 应跳过空行。"""
    path = tmp_path / "data.jsonl"
    path.write_text('{"a": 1}\n\n{"b": 2}\n', encoding="utf-8")
    rows = read_jsonl(path)
    assert len(rows) == 2
    assert rows[0]["a"] == 1
    assert rows[1]["b"] == 2


def test_read_jsonl_empty_file(tmp_path: Path) -> None:
    """read_jsonl 读空文件应返回空列表。"""
    path = tmp_path / "empty.jsonl"
    path.write_text("", encoding="utf-8")
    rows = read_jsonl(path)
    assert rows == []


def test_jsonl_roundtrip(tmp_path: Path) -> None:
    """JSONL 应支持往返。"""
    path = tmp_path / "data.jsonl"
    original = [
        {"event_id": "e-001", "text": "你好"},
        {"event_id": "e-002", "text": "世界"},
    ]
    write_jsonl(path, original)
    restored = read_jsonl(path)
    assert restored == original


# ============================================================
# JSON 读写测试
# ============================================================


def test_write_json_creates_parent_dir(tmp_path: Path) -> None:
    """write_json 应自动创建父目录。"""
    path = tmp_path / "sub" / "data.json"
    write_json(path, {"a": 1})
    assert path.is_file()


def test_write_json_utf8_chinese(tmp_path: Path) -> None:
    """write_json 应保留中文。"""
    path = tmp_path / "data.json"
    write_json(path, {"text": "你好"})
    content = path.read_text(encoding="utf-8")
    assert "你好" in content


def test_read_json(tmp_path: Path) -> None:
    """read_json 应正确读取 JSON。"""
    path = tmp_path / "data.json"
    write_json(path, {"a": 1, "b": "你好"})
    data = read_json(path)
    assert data["a"] == 1
    assert data["b"] == "你好"


def test_json_roundtrip(tmp_path: Path) -> None:
    """JSON 应支持往返。"""
    path = tmp_path / "data.json"
    original = {"task": "测试", "items": [1, 2, 3]}
    write_json(path, original)
    restored = read_json(path)
    assert restored == original


# ============================================================
# MemoryPaths 测试
# ============================================================


def test_memory_paths_default_state_dir(tmp_path: Path) -> None:
    """state_dir 默认应为 memory_dir 父目录。"""
    memory_dir = tmp_path / "memory"
    paths = MemoryPaths(memory_dir=memory_dir)
    assert paths.state_dir == tmp_path


def test_memory_paths_custom_state_dir(tmp_path: Path) -> None:
    """state_dir 应支持自定义。"""
    memory_dir = tmp_path / "memory"
    state_dir = tmp_path / "state"
    paths = MemoryPaths(memory_dir=memory_dir, state_dir=state_dir)
    assert paths.state_dir == state_dir


def test_memory_paths_raw_events_path(tmp_path: Path) -> None:
    """raw_events_path 应在 memory_dir 下。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    assert paths.raw_events_path == tmp_path / "memory" / "raw_events.jsonl"


def test_memory_paths_all_paths(tmp_path: Path) -> None:
    """all_paths 应返回 8 个产物路径。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    all_paths = paths.all_paths()
    assert len(all_paths) == 8
    # 应包含所有产物文件名
    names = {p.name for p in all_paths}
    assert "raw_events.jsonl" in names
    assert "consolidated_sessions.jsonl" in names
    assert "candidate_memories.jsonl" in names
    assert "event_index.jsonl" in names
    assert "semantic_rules.jsonl" in names
    assert "kept_candidates.jsonl" in names
    assert "promotion_report.json" in names
    assert "task_brief.json" in names


def test_memory_paths_heartbeat_state_path(tmp_path: Path) -> None:
    """heartbeat_state_path 应在 state_dir 下。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    assert paths.heartbeat_state_path == tmp_path / "heartbeat_state.json"


def test_memory_paths_ensure_dirs(tmp_path: Path) -> None:
    """ensure_dirs 应创建所有目录。"""
    memory_dir = tmp_path / "memory"
    paths = MemoryPaths(memory_dir=memory_dir)
    paths.ensure_dirs()
    assert memory_dir.is_dir()
    assert paths.state_dir is not None
    assert paths.state_dir.is_dir()


def test_memory_paths_path_properties(tmp_path: Path) -> None:
    """所有路径属性应正确。"""
    paths = MemoryPaths(memory_dir=tmp_path / "memory")
    assert paths.event_index_path.name == "event_index.jsonl"
    assert paths.consolidated_sessions_path.name == "consolidated_sessions.jsonl"
    assert paths.candidate_memories_path.name == "candidate_memories.jsonl"
    assert paths.semantic_rules_path.name == "semantic_rules.jsonl"
    assert paths.kept_candidates_path.name == "kept_candidates.jsonl"
    assert paths.promotion_report_path.name == "promotion_report.json"
    assert paths.task_brief_path.name == "task_brief.json"
