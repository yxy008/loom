"""Eval 回归集测试用例。

覆盖 src/observability/eval.py 的主要功能：
- EvalCase 数据结构与序列化
- EvalSuite 用例管理（add/remove/get/case_count）
- EvalCaseResult 状态属性
- EvalSuiteResult 统计属性（total/passed/failed/skipped/error/passed_rate/is_all_passed）
- EvalRunner 执行：
  * 通过用例（归因层 == 期望层）
  * 失败用例（归因层 != 期望层）
  * 跳过用例（标签匹配 skip_tags）
  * 错误用例（缺少 Trace）
  * 自定义断言
- 端到端：Attributor + EvalRunner 协作
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from src.events.types import Event, EventType
from src.observability.attribution import (
    AttributionResult,
    FailureAttributor,
    FailureLayer,
)
from src.observability.eval import (
    EvalCase,
    EvalCaseResult,
    EvalRunner,
    EvalSuite,
    EvalSuiteResult,
)
from src.observability.trace import Trace, TraceStatus


# ============================================================
# 测试辅助
# ============================================================


def _make_event(
    event_type: EventType,
    *,
    payload: dict | None = None,
    sequence: int = 1,
) -> Event:
    """构造测试用事件。"""
    return Event(
        event_id=str(uuid4()),
        run_id="r-001",
        session_id="s-001",
        event_type=event_type,
        sequence=sequence,
        timestamp=datetime.now(timezone.utc).isoformat(),
        payload=payload or {},
    )


def _make_failure_trace(
    *,
    failure_layer: str = "tool",
    reason: str = "工具失败",
    run_id: str = "r-001",
) -> Trace:
    """构造失败的 Trace（含显式 failure_layer）。"""
    trace = Trace(run_id=run_id, session_id="s-001")
    event = _make_event(
        EventType.RUN_FAILED,
        payload={"failure_layer": failure_layer, "reason": reason},
    )
    trace.append(event)
    return trace


def _make_eval_case(
    case_id: str = "case-001",
    *,
    name: str = "测试用例",
    expected_layer: FailureLayer = FailureLayer.TOOL,
    trace: Trace | None = None,
    tags: list[str] | None = None,
) -> EvalCase:
    """构造测试用 EvalCase。"""
    return EvalCase(
        case_id=case_id,
        name=name,
        description=f"用例 {case_id}",
        trace=trace or _make_failure_trace(),
        expected_layer=expected_layer,
        tags=tags or [],
    )


# ============================================================
# EvalCase 数据结构
# ============================================================


def test_eval_case_defaults() -> None:
    """默认值应为 UNKNOWN 期望层。"""
    case = EvalCase(case_id="c1", name="测试")
    assert case.case_id == "c1"
    assert case.name == "测试"
    assert case.description == ""
    assert case.trace is None
    assert case.expected_layer is FailureLayer.UNKNOWN
    assert case.tags == []
    assert case.severity == "major"
    assert case.created_at != ""  # 自动填充
    assert case.custom_assertion is None


def test_eval_case_to_dict_includes_trace() -> None:
    """to_dict 应包含完整 Trace。"""
    case = _make_eval_case("c1", expected_layer=FailureLayer.TOOL)
    data = case.to_dict(include_trace=True)
    assert data["case_id"] == "c1"
    assert data["expected_layer"] == "tool"
    assert data["trace"] is not None
    assert "entries" in data["trace"]


def test_eval_case_to_dict_excludes_trace() -> None:
    """to_dict(include_trace=False) 应只包含 run_id。"""
    case = _make_eval_case("c1")
    data = case.to_dict(include_trace=False)
    assert data["trace"] == {"run_id": "r-001"}


def test_eval_case_to_dict_none_trace() -> None:
    """trace=None 时 to_dict 应返回 trace=None。"""
    case = EvalCase(case_id="c1", name="测试")
    data = case.to_dict()
    assert data["trace"] is None


# ============================================================
# EvalSuite 用例管理
# ============================================================


def test_suite_add_case() -> None:
    """add_case 应添加用例并返回 self。"""
    suite = EvalSuite(suite_id="s1", name="测试集")
    case = _make_eval_case("c1")
    result = suite.add_case(case)
    assert result is suite
    assert suite.case_count == 1
    assert suite.cases[0] is case


def test_suite_remove_case() -> None:
    """remove_case 应移除用例。"""
    suite = EvalSuite(suite_id="s1", name="测试集")
    suite.add_case(_make_eval_case("c1"))
    suite.add_case(_make_eval_case("c2"))
    assert suite.case_count == 2

    assert suite.remove_case("c1") is True
    assert suite.case_count == 1
    assert suite.cases[0].case_id == "c2"

    # 移除不存在的用例返回 False
    assert suite.remove_case("not-exist") is False


def test_suite_get_case() -> None:
    """get_case 应按 ID 查找用例。"""
    suite = EvalSuite(suite_id="s1", name="测试集")
    case = _make_eval_case("c1")
    suite.add_case(case)

    assert suite.get_case("c1") is case
    assert suite.get_case("not-exist") is None


def test_suite_case_count() -> None:
    """case_count 应反映用例数。"""
    suite = EvalSuite(suite_id="s1", name="测试集")
    assert suite.case_count == 0
    suite.add_case(_make_eval_case("c1"))
    assert suite.case_count == 1
    suite.add_case(_make_eval_case("c2"))
    assert suite.case_count == 2


def test_suite_to_dict() -> None:
    """to_dict 应包含所有字段。"""
    suite = EvalSuite(
        suite_id="s1",
        name="测试集",
        description="测试用",
        version="1.0.0",
    )
    suite.add_case(_make_eval_case("c1"))
    data = suite.to_dict(include_trace=False)
    assert data["suite_id"] == "s1"
    assert data["name"] == "测试集"
    assert data["description"] == "测试用"
    assert data["version"] == "1.0.0"
    assert len(data["cases"]) == 1
    assert data["cases"][0]["case_id"] == "c1"


# ============================================================
# EvalCaseResult 状态属性
# ============================================================


def test_case_result_is_passed() -> None:
    """is_passed 应反映 status。"""
    result = EvalCaseResult(case_id="c1", status="passed")
    assert result.is_passed is True
    assert result.is_skipped is False


def test_case_result_is_skipped() -> None:
    """is_skipped 应反映 status。"""
    result = EvalCaseResult(case_id="c1", status="skipped")
    assert result.is_skipped is True
    assert result.is_passed is False


def test_case_result_to_dict() -> None:
    """to_dict 应包含所有字段。"""
    result = EvalCaseResult(
        case_id="c1",
        status="passed",
        reason="归因层与期望一致",
        duration_seconds=0.05,
    )
    data = result.to_dict()
    assert data["case_id"] == "c1"
    assert data["status"] == "passed"
    assert data["reason"] == "归因层与期望一致"
    assert data["duration_seconds"] == 0.05
    assert data["attribution"] is None


# ============================================================
# EvalSuiteResult 统计属性
# ============================================================


def test_suite_result_total_count() -> None:
    """total_count 应反映用例结果总数。"""
    result = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="passed"),
            EvalCaseResult(case_id="c2", status="failed"),
            EvalCaseResult(case_id="c3", status="skipped"),
        ],
    )
    assert result.total_count == 3


def test_suite_result_passed_count() -> None:
    """passed_count 应只统计 passed。"""
    result = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="passed"),
            EvalCaseResult(case_id="c2", status="passed"),
            EvalCaseResult(case_id="c3", status="failed"),
        ],
    )
    assert result.passed_count == 2


def test_suite_result_failed_count() -> None:
    """failed_count 应只统计 failed。"""
    result = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="passed"),
            EvalCaseResult(case_id="c2", status="failed"),
            EvalCaseResult(case_id="c3", status="failed"),
        ],
    )
    assert result.failed_count == 2


def test_suite_result_skipped_count() -> None:
    """skipped_count 应只统计 skipped。"""
    result = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="skipped"),
            EvalCaseResult(case_id="c2", status="passed"),
        ],
    )
    assert result.skipped_count == 1


def test_suite_result_error_count() -> None:
    """error_count 应只统计 error。"""
    result = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="error"),
            EvalCaseResult(case_id="c2", status="passed"),
        ],
    )
    assert result.error_count == 1


def test_suite_result_passed_rate() -> None:
    """passed_rate 应排除 skipped 计算。"""
    result = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="passed"),
            EvalCaseResult(case_id="c2", status="passed"),
            EvalCaseResult(case_id="c3", status="skipped"),
            EvalCaseResult(case_id="c4", status="failed"),
        ],
    )
    # 4 个用例，1 跳过，3 非跳过中 2 通过 → 2/3
    assert result.passed_rate == 2 / 3


def test_suite_result_passed_rate_all_skipped() -> None:
    """全部跳过时 passed_rate 应为 0。"""
    result = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="skipped"),
        ],
    )
    assert result.passed_rate == 0.0


def test_suite_result_is_all_passed() -> None:
    """is_all_passed 应忽略跳过。"""
    all_pass = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="passed"),
            EvalCaseResult(case_id="c2", status="skipped"),
        ],
    )
    assert all_pass.is_all_passed is True

    partial = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="passed"),
            EvalCaseResult(case_id="c2", status="failed"),
        ],
    )
    assert partial.is_all_passed is False

    empty = EvalSuiteResult(suite_id="s1", case_results=[])
    assert empty.is_all_passed is False


def test_suite_result_summary() -> None:
    """summary 应返回所有统计字段。"""
    result = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="passed"),
            EvalCaseResult(case_id="c2", status="failed"),
            EvalCaseResult(case_id="c3", status="skipped"),
            EvalCaseResult(case_id="c4", status="error"),
        ],
    )
    summary = result.summary()
    assert summary["total"] == 4
    assert summary["passed"] == 1
    assert summary["failed"] == 1
    assert summary["skipped"] == 1
    assert summary["error"] == 1


def test_suite_result_get_failed_cases() -> None:
    """get_failed_cases 应只返回失败用例。"""
    result = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="passed"),
            EvalCaseResult(case_id="c2", status="failed"),
        ],
    )
    failed = result.get_failed_cases()
    assert len(failed) == 1
    assert failed[0].case_id == "c2"


def test_suite_result_get_passed_cases() -> None:
    """get_passed_cases 应只返回通过用例。"""
    result = EvalSuiteResult(
        suite_id="s1",
        case_results=[
            EvalCaseResult(case_id="c1", status="passed"),
            EvalCaseResult(case_id="c2", status="failed"),
        ],
    )
    passed = result.get_passed_cases()
    assert len(passed) == 1
    assert passed[0].case_id == "c1"


# ============================================================
# EvalRunner：通过用例
# ============================================================


def test_runner_case_passed() -> None:
    """归因层与期望层一致时应通过。"""
    runner = EvalRunner()
    case = _make_eval_case(
        "c1",
        expected_layer=FailureLayer.TOOL,
        trace=_make_failure_trace(failure_layer="tool"),
    )
    suite = EvalSuite(suite_id="s1", name="测试集")
    suite.add_case(case)

    result = runner.run(suite)

    assert result.total_count == 1
    assert result.passed_count == 1
    assert result.is_all_passed is True
    assert result.case_results[0].status == "passed"
    assert result.case_results[0].attribution is not None


# ============================================================
# EvalRunner：失败用例
# ============================================================


def test_runner_case_failed_mismatch() -> None:
    """归因层与期望层不一致时应失败。"""
    runner = EvalRunner()
    case = _make_eval_case(
        "c1",
        expected_layer=FailureLayer.MODEL,
        trace=_make_failure_trace(failure_layer="tool"),  # 实际是 TOOL
    )
    suite = EvalSuite(suite_id="s1", name="测试集")
    suite.add_case(case)

    result = runner.run(suite)

    assert result.failed_count == 1
    assert result.case_results[0].status == "failed"
    assert "归因层=tool" in result.case_results[0].reason
    assert "期望层=model" in result.case_results[0].reason


# ============================================================
# EvalRunner：跳过用例
# ============================================================


def test_runner_case_skipped_by_tags() -> None:
    """用例 tags 与 skip_tags 有交集时应跳过。"""
    runner = EvalRunner(skip_tags={"slow", "broken"})
    case = _make_eval_case("c1", tags=["slow"])
    suite = EvalSuite(suite_id="s1", name="测试集")
    suite.add_case(case)

    result = runner.run(suite)

    assert result.skipped_count == 1
    assert result.case_results[0].status == "skipped"
    assert result.case_results[0].attribution is None


def test_runner_case_not_skipped_no_tag_intersection() -> None:
    """用例 tags 与 skip_tags 无交集时不跳过。"""
    runner = EvalRunner(skip_tags={"slow"})
    case = _make_eval_case(
        "c1",
        expected_layer=FailureLayer.TOOL,
        trace=_make_failure_trace(),
        tags=["fast"],
    )
    suite = EvalSuite(suite_id="s1", name="测试集")
    suite.add_case(case)

    result = runner.run(suite)

    assert result.skipped_count == 0
    assert result.passed_count == 1


# ============================================================
# EvalRunner：错误用例（缺少 Trace）
# ============================================================


def test_runner_case_error_no_trace() -> None:
    """用例缺少 Trace 时应返回 error。"""
    runner = EvalRunner()
    case = EvalCase(
        case_id="c1",
        name="测试",
        trace=None,
        expected_layer=FailureLayer.TOOL,
    )
    suite = EvalSuite(suite_id="s1", name="测试集")
    suite.add_case(case)

    result = runner.run(suite)

    assert result.error_count == 1
    assert result.case_results[0].status == "error"
    assert "Trace" in result.case_results[0].reason


# ============================================================
# EvalRunner：自定义断言
# ============================================================


def test_runner_custom_assertion_pass() -> None:
    """自定义断言返回 True 时应通过。"""
    def _assert(attribution: AttributionResult) -> bool:
        # 任何归因结果都通过
        return True

    runner = EvalRunner()
    case = EvalCase(
        case_id="c1",
        name="自定义",
        trace=_make_failure_trace(),
        expected_layer=FailureLayer.UNKNOWN,  # 期望层被忽略
        custom_assertion=_assert,
    )
    suite = EvalSuite(suite_id="s1", name="测试集")
    suite.add_case(case)

    result = runner.run(suite)

    assert result.passed_count == 1


def test_runner_custom_assertion_fail() -> None:
    """自定义断言返回 False 时应失败。"""
    def _assert(attribution: AttributionResult) -> bool:
        return False

    runner = EvalRunner()
    case = EvalCase(
        case_id="c1",
        name="自定义",
        trace=_make_failure_trace(),
        custom_assertion=_assert,
    )
    suite = EvalSuite(suite_id="s1", name="测试集")
    suite.add_case(case)

    result = runner.run(suite)

    assert result.failed_count == 1


def test_runner_custom_assertion_exception() -> None:
    """自定义断言抛异常应返回 error。"""
    def _assert(attribution: AttributionResult) -> bool:
        raise ValueError("断言异常")

    runner = EvalRunner()
    case = EvalCase(
        case_id="c1",
        name="自定义",
        trace=_make_failure_trace(),
        custom_assertion=_assert,
    )
    suite = EvalSuite(suite_id="s1", name="测试集")
    suite.add_case(case)

    result = runner.run(suite)

    assert result.error_count == 1
    assert "ValueError" in result.case_results[0].reason


# ============================================================
# EvalRunner：多用例混合
# ============================================================


def test_runner_mixed_cases() -> None:
    """混合用例：通过/失败/跳过/错误。"""
    runner = EvalRunner(skip_tags={"skip-me"})

    suite = EvalSuite(suite_id="s1", name="混合")
    suite.add_case(_make_eval_case(
        "c-pass",
        expected_layer=FailureLayer.TOOL,
        trace=_make_failure_trace(failure_layer="tool"),
    ))
    suite.add_case(_make_eval_case(
        "c-fail",
        expected_layer=FailureLayer.MODEL,
        trace=_make_failure_trace(failure_layer="tool"),
    ))
    suite.add_case(_make_eval_case(
        "c-skip",
        expected_layer=FailureLayer.TOOL,
        trace=_make_failure_trace(),
        tags=["skip-me"],
    ))
    suite.add_case(EvalCase(
        case_id="c-error",
        name="错误",
        trace=None,
        expected_layer=FailureLayer.TOOL,
    ))

    result = runner.run(suite)

    assert result.total_count == 4
    assert result.passed_count == 1
    assert result.failed_count == 1
    assert result.skipped_count == 1
    assert result.error_count == 1


# ============================================================
# EvalRunner：自定义归因器注入
# ============================================================


class _StubAttributor(FailureAttributor):
    """始终返回固定层的 stub 归因器。"""

    def __init__(self, fixed_layer: FailureLayer) -> None:
        self._fixed_layer = fixed_layer

    def attribute(self, trace: Trace) -> AttributionResult:  # type: ignore[override]
        return AttributionResult(
            layer=self._fixed_layer,
            reason="stub",
            run_id=trace.run_id,
            confidence="high",
            suggested_fix_layer=self._fixed_layer,
        )


def test_runner_with_custom_attributor() -> None:
    """注入自定义归因器时应使用它。"""
    stub = _StubAttributor(FailureLayer.MODEL)
    runner = EvalRunner(attributor=stub)

    case = _make_eval_case(
        "c1",
        expected_layer=FailureLayer.MODEL,  # 与 stub 一致 → 通过
        trace=_make_failure_trace(failure_layer="tool"),  # 实际 trace 不重要
    )
    suite = EvalSuite(suite_id="s1", name="测试集")
    suite.add_case(case)

    result = runner.run(suite)

    assert result.passed_count == 1
    assert result.case_results[0].attribution is not None
    assert result.case_results[0].attribution.layer is FailureLayer.MODEL


# ============================================================
# 端到端：Attributor + EvalRunner
# ============================================================


def test_e2e_attributor_and_runner() -> None:
    """端到端：用真实 FailureAttributor 跑 EvalRunner。"""
    # 构造一个失败的 Trace（含 model_error 关键词）
    trace = Trace(run_id="r-e2e", session_id="s-001")
    trace.append(_make_event(
        EventType.ERROR,
        payload={"error": "model_error: API 超时"},
        sequence=1,
    ))
    trace.append(_make_event(EventType.RUN_FAILED, sequence=2))

    case = _make_eval_case(
        "c-e2e",
        expected_layer=FailureLayer.MODEL,  # 期望归因到 MODEL
        trace=trace,
    )
    suite = EvalSuite(suite_id="s-e2e", name="端到端")
    suite.add_case(case)

    runner = EvalRunner()
    result = runner.run(suite)

    assert result.is_all_passed is True
    assert result.case_results[0].attribution is not None
    assert result.case_results[0].attribution.layer is FailureLayer.MODEL
