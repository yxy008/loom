"""Loom 版本记录测试用例。

覆盖 src/observability/versioning.py 的主要功能：
- LoomVersion 数据结构与版本比较
- VersionedTrace 带版本的 Trace
- VersionedConfig 配置快照与差异对比
- VersionRecord 版本记录条目
- VersionLog 版本日志管理
"""

from __future__ import annotations

from datetime import datetime, timezone

from src.observability.trace import Trace, TraceStatus
from src.observability.versioning import (
    LoomVersion,
    VersionedConfig,
    VersionedTrace,
    VersionLog,
    VersionRecord,
)


# ============================================================
# 测试辅助
# ============================================================


def _make_version(
    version: str = "0.1.0",
    *,
    commit: str = "abc12345",
    branch: str = "main",
) -> LoomVersion:
    """构造测试用 LoomVersion。"""
    return LoomVersion(
        version=version,
        commit=commit,
        branch=branch,
        description=f"版本 {version}",
    )


def _make_trace(run_id: str = "r-001") -> Trace:
    """构造测试用 Trace。"""
    return Trace(run_id=run_id, session_id="s-001")


# ============================================================
# LoomVersion
# ============================================================


def test_version_defaults() -> None:
    """默认值应为 0.0.0，自动填充 built_at。"""
    version = LoomVersion()
    assert version.version == "0.0.0"
    assert version.commit == ""
    assert version.branch == ""
    assert version.built_at != ""
    assert version.description == ""


def test_version_to_dict() -> None:
    """to_dict 应包含所有字段。"""
    version = _make_version("1.2.3")
    data = version.to_dict()
    assert data["version"] == "1.2.3"
    assert data["commit"] == "abc12345"
    assert data["branch"] == "main"
    assert data["description"] == "版本 1.2.3"
    assert data["built_at"] != ""


def test_version_from_dict() -> None:
    """from_dict 应正确构造。"""
    data = {
        "version": "2.0.0",
        "commit": "deadbeef",
        "branch": "release",
        "built_at": "2026-01-01T00:00:00+00:00",
        "description": "重大更新",
    }
    version = LoomVersion.from_dict(data)
    assert version.version == "2.0.0"
    assert version.commit == "deadbeef"
    assert version.branch == "release"
    assert version.built_at == "2026-01-01T00:00:00+00:00"
    assert version.description == "重大更新"


def test_version_str() -> None:
    """__str__ 应返回 version + 短 commit。"""
    version = _make_version("1.0.0", commit="abcdef123456")
    assert str(version) == "1.0.0 (abcdef12)"

    no_commit = LoomVersion(version="1.0.0")
    assert str(no_commit) == "1.0.0 (unknown)"


def test_version_tuple() -> None:
    """version_tuple 应返回 (major, minor, patch)。"""
    assert _make_version("1.2.3").version_tuple == (1, 2, 3)
    assert _make_version("0.10.0").version_tuple == (0, 10, 0)
    assert _make_version("2.0").version_tuple == (2, 0, 0)
    assert _make_version("invalid").version_tuple == (0, 0, 0)


def test_version_is_newer_than() -> None:
    """is_newer_than 应按语义化版本比较。"""
    v1 = _make_version("1.0.0")
    v2 = _make_version("1.0.1")
    v3 = _make_version("1.1.0")
    v4 = _make_version("2.0.0")

    assert v2.is_newer_than(v1) is True
    assert v1.is_newer_than(v2) is False
    assert v3.is_newer_than(v2) is True
    assert v4.is_newer_than(v3) is True
    assert v1.is_newer_than(v1) is False


# ============================================================
# VersionedTrace
# ============================================================


def test_versioned_trace_defaults() -> None:
    """默认值应自动填充 recorded_at。"""
    trace = _make_trace()
    version = _make_version()
    vtrace = VersionedTrace(trace=trace, loom_version=version)
    assert vtrace.trace is trace
    assert vtrace.loom_version is version
    assert vtrace.recorded_at != ""
    assert vtrace.tags == []


def test_versioned_trace_run_id() -> None:
    """run_id 应返回关联 Trace 的 run_id。"""
    trace = _make_trace("r-custom")
    vtrace = VersionedTrace(trace=trace, loom_version=_make_version())
    assert vtrace.run_id == "r-custom"


def test_versioned_trace_is_failure() -> None:
    """is_failure 应反映 Trace 状态。"""
    failed_trace = _make_trace()
    failed_trace.status = TraceStatus.FAILED
    vtrace_failed = VersionedTrace(trace=failed_trace, loom_version=_make_version())
    assert vtrace_failed.is_failure is True

    completed_trace = _make_trace()
    completed_trace.status = TraceStatus.COMPLETED
    vtrace_completed = VersionedTrace(
        trace=completed_trace, loom_version=_make_version()
    )
    assert vtrace_completed.is_failure is False


def test_versioned_trace_to_dict() -> None:
    """to_dict 应包含所有字段。"""
    trace = _make_trace("r-001")
    version = _make_version("1.0.0")
    vtrace = VersionedTrace(
        trace=trace,
        loom_version=version,
        tags=["regression"],
    )
    data = vtrace.to_dict()
    assert data["trace"]["run_id"] == "r-001"
    assert data["loom_version"]["version"] == "1.0.0"
    assert data["tags"] == ["regression"]
    assert data["recorded_at"] != ""


# ============================================================
# VersionedConfig
# ============================================================


def test_versioned_config_defaults() -> None:
    """默认值应为空配置，自动填充 captured_at。"""
    config = VersionedConfig()
    assert config.config == {}
    assert config.loom_version is None
    assert config.captured_at != ""
    assert config.description == ""


def test_versioned_config_to_dict() -> None:
    """to_dict 应包含所有字段。"""
    version = _make_version("1.0.0")
    config = VersionedConfig(
        config={"max_steps": 10, "model": "gpt-4"},
        loom_version=version,
        description="测试配置",
    )
    data = config.to_dict()
    assert data["config"] == {"max_steps": 10, "model": "gpt-4"}
    assert data["loom_version"]["version"] == "1.0.0"
    assert data["description"] == "测试配置"


def test_versioned_config_to_dict_no_version() -> None:
    """loom_version=None 时 to_dict 应返回 null。"""
    config = VersionedConfig(config={"a": 1})
    data = config.to_dict()
    assert data["loom_version"] is None


def test_versioned_config_diff_added() -> None:
    """diff 应识别新增的配置项。"""
    old = VersionedConfig(config={"a": 1, "b": 2})
    new = VersionedConfig(config={"a": 1, "b": 2, "c": 3})
    diff = old.diff(new)
    assert diff["added"] == {"c": 3}
    assert diff["removed"] == {}
    assert diff["changed"] == {}


def test_versioned_config_diff_removed() -> None:
    """diff 应识别删除的配置项。"""
    old = VersionedConfig(config={"a": 1, "b": 2, "c": 3})
    new = VersionedConfig(config={"a": 1, "b": 2})
    diff = old.diff(new)
    assert diff["added"] == {}
    assert diff["removed"] == {"c": 3}
    assert diff["changed"] == {}


def test_versioned_config_diff_changed() -> None:
    """diff 应识别修改的配置项。"""
    old = VersionedConfig(config={"a": 1, "b": 2})
    new = VersionedConfig(config={"a": 1, "b": 99})
    diff = old.diff(new)
    assert diff["added"] == {}
    assert diff["removed"] == {}
    assert diff["changed"] == {"b": {"from": 2, "to": 99}}


def test_versioned_config_diff_no_changes() -> None:
    """配置相同时 diff 应为空。"""
    old = VersionedConfig(config={"a": 1, "b": 2})
    new = VersionedConfig(config={"a": 1, "b": 2})
    diff = old.diff(new)
    assert diff == {"added": {}, "removed": {}, "changed": {}}


def test_versioned_config_diff_mixed() -> None:
    """diff 应同时识别新增/删除/修改。"""
    old = VersionedConfig(config={"a": 1, "b": 2, "c": 3})
    new = VersionedConfig(config={"a": 1, "b": 99, "d": 4})
    diff = old.diff(new)
    assert diff["added"] == {"d": 4}
    assert diff["removed"] == {"c": 3}
    assert diff["changed"] == {"b": {"from": 2, "to": 99}}


def test_versioned_config_is_empty_diff() -> None:
    """is_empty_diff 应反映配置是否为空。"""
    assert VersionedConfig().is_empty_diff is True
    assert VersionedConfig(config={"a": 1}).is_empty_diff is False


# ============================================================
# VersionRecord
# ============================================================


def test_version_record_defaults() -> None:
    """默认值应为空列表，自动填充 released_at。"""
    record = VersionRecord(version=_make_version())
    assert record.changes == []
    assert record.trace_run_ids == []
    assert record.is_regression is False
    assert record.released_at != ""


def test_version_record_to_dict() -> None:
    """to_dict 应包含所有字段。"""
    record = VersionRecord(
        version=_make_version("1.0.0"),
        changes=["新增归因", "修复 Bug"],
        trace_run_ids=["r-001", "r-002"],
        is_regression=True,
    )
    data = record.to_dict()
    assert data["version"]["version"] == "1.0.0"
    assert data["changes"] == ["新增归因", "修复 Bug"]
    assert data["trace_run_ids"] == ["r-001", "r-002"]
    assert data["is_regression"] is True


def test_version_record_add_change() -> None:
    """add_change 应添加变更说明并返回 self。"""
    record = VersionRecord(version=_make_version())
    result = record.add_change("第一条变更")
    assert result is record
    assert record.changes == ["第一条变更"]


def test_version_record_add_trace() -> None:
    """add_trace 应关联 run_id，去重。"""
    record = VersionRecord(version=_make_version())
    record.add_trace("r-001")
    record.add_trace("r-002")
    record.add_trace("r-001")  # 重复

    assert record.trace_run_ids == ["r-001", "r-002"]


# ============================================================
# VersionLog
# ============================================================


def test_version_log_initial_empty() -> None:
    """初始 VersionLog 应为空。"""
    log = VersionLog()
    assert log.count == 0
    assert log.records == []
    assert log.latest is None
    assert log.list_versions() == []


def test_version_log_add_record() -> None:
    """add_record 应添加记录并返回 self。"""
    log = VersionLog()
    record = VersionRecord(version=_make_version("1.0.0"))
    result = log.add_record(record)
    assert result is log
    assert log.count == 1


def test_version_log_get_record() -> None:
    """get_record 应按版本号查找。"""
    log = VersionLog()
    record1 = VersionRecord(version=_make_version("1.0.0"))
    record2 = VersionRecord(version=_make_version("2.0.0"))
    log.add_record(record1)
    log.add_record(record2)

    assert log.get_record("1.0.0") is record1
    assert log.get_record("2.0.0") is record2
    assert log.get_record("3.0.0") is None


def test_version_log_latest() -> None:
    """latest 应返回最后添加的记录。"""
    log = VersionLog()
    log.add_record(VersionRecord(version=_make_version("1.0.0")))
    log.add_record(VersionRecord(version=_make_version("2.0.0")))

    latest = log.latest
    assert latest is not None
    assert latest.version.version == "2.0.0"


def test_version_log_list_versions() -> None:
    """list_versions 应按添加顺序返回版本号列表。"""
    log = VersionLog()
    log.add_record(VersionRecord(version=_make_version("1.0.0")))
    log.add_record(VersionRecord(version=_make_version("1.1.0")))
    log.add_record(VersionRecord(version=_make_version("2.0.0")))

    assert log.list_versions() == ["1.0.0", "1.1.0", "2.0.0"]


def test_version_log_to_dict() -> None:
    """to_dict 应包含所有记录与计数。"""
    log = VersionLog()
    log.add_record(VersionRecord(version=_make_version("1.0.0")))
    log.add_record(VersionRecord(version=_make_version("2.0.0")))

    data = log.to_dict()
    assert data["count"] == 2
    assert len(data["records"]) == 2
    assert data["records"][0]["version"]["version"] == "1.0.0"


def test_version_log_clear() -> None:
    """clear 应清空所有记录。"""
    log = VersionLog()
    log.add_record(VersionRecord(version=_make_version("1.0.0")))
    log.clear()
    assert log.count == 0
    assert log.records == []


def test_version_log_records_property_returns_copy() -> None:
    """records 属性应返回副本，修改不影响内部状态。"""
    log = VersionLog()
    log.add_record(VersionRecord(version=_make_version("1.0.0")))

    records = log.records
    records.clear()  # 修改副本
    # 内部状态应不受影响
    assert log.count == 1


# ============================================================
# 端到端：版本演进场景
# ============================================================


def test_e2e_version_evolution() -> None:
    """端到端：模拟版本演进场景。"""
    log = VersionLog()

    # v0.1.0：初版
    v1 = _make_version("0.1.0", commit="aaa11111")
    record1 = VersionRecord(version=v1)
    record1.add_change("初版发布")
    record1.add_trace("r-001")
    log.add_record(record1)

    # v0.2.0：修复工具失败归因
    v2 = _make_version("0.2.0", commit="bbb22222")
    record2 = VersionRecord(version=v2)
    record2.add_change("修复工具归因 Bug")
    record2.add_change("新增 VERIFIER 层")
    record2.add_trace("r-002")
    record2.is_regression = True  # 修复了回归
    log.add_record(record2)

    # 验证
    assert log.count == 2
    assert log.list_versions() == ["0.1.0", "0.2.0"]
    assert log.latest is record2

    # v0.2.0 应比 v0.1.0 新
    v02 = log.get_record("0.2.0")
    v01 = log.get_record("0.1.0")
    assert v02 is not None
    assert v01 is not None
    assert v02.version.is_newer_than(v01.version) is True


def test_e2e_versioned_trace_with_config() -> None:
    """端到端：VersionedTrace 与 VersionedConfig 协作。"""
    # 旧版本的配置
    old_config = VersionedConfig(
        config={"max_steps": 10, "model": "gpt-3.5"},
        loom_version=_make_version("0.1.0"),
    )

    # 新版本的配置
    new_config = VersionedConfig(
        config={"max_steps": 20, "model": "gpt-4"},
        loom_version=_make_version("0.2.0"),
    )

    # 对比配置差异
    diff = old_config.diff(new_config)
    assert diff["changed"]["max_steps"] == {"from": 10, "to": 20}
    assert diff["changed"]["model"] == {"from": "gpt-3.5", "to": "gpt-4"}

    # 旧版本产生的失败 Trace
    failed_trace = _make_trace("r-failed")
    failed_trace.status = TraceStatus.FAILED
    vtrace = VersionedTrace(
        trace=failed_trace,
        loom_version=_make_version("0.1.0"),
        tags=["regression"],
    )

    assert vtrace.is_failure is True
    assert vtrace.loom_version.version == "0.1.0"
    assert "regression" in vtrace.tags
