"""Eval 回归集。

对应 spec SubTask 18.2：失败场景固化、回归测试。

设计依据：
- 重要失败进入回归闭环：失败 Trace 固化为 EvalCase，防止修复后复发
- 回归由代码执行：不依赖模型自述，基于 Trace 与期望层对比
- 测试集可序列化：EvalSuite 可保存/加载，支持跨版本回归

数据模型：
- EvalCase:        单个回归用例（含 Trace、期望失败层、标签）
- EvalSuite:       测试集（多个 EvalCase + 元数据）
- EvalCaseResult:  单用例执行结果（passed/failed/skipped + 归因）
- EvalSuiteResult: 测试集执行结果（汇总 + 统计）

执行流程：
1. EvalRunner.run(suite) 遍历所有 EvalCase
2. 对每个 case：
   a. 检查 skip_tags，匹配则跳过
   b. 调用 FailureAttributor 归因 trace
   c. 对比归因层与 expected_layer
   d. 一致 → passed，不一致 → failed
3. 汇总所有结果到 EvalSuiteResult
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from src.observability.attribution import (
    AttributionResult,
    FailureAttributor,
    FailureLayer,
)
from src.observability.trace import Trace


# ============================================================
# EvalCase：单个回归用例
# ============================================================


@dataclass
class EvalCase:
    """单个 Eval 回归用例。

    属性说明：
    - case_id: 用例 ID（唯一）
    - name: 用例名称（人类可读）
    - description: 用例描述（说明失败场景）
    - trace: 关联的 Trace（必填）
    - expected_layer: 期望的失败层（归因器应输出此层）
    - tags: 标签列表（用于过滤跳过）
    - severity: 严重级别（critical/major/minor）
    - created_at: 创建时间（ISO 8601 UTC）
    - custom_assertion: 自定义断言函数（可选，输入 AttributionResult 返回 bool）
    """

    case_id: str
    name: str
    description: str = ""
    trace: Trace | None = None
    expected_layer: FailureLayer = FailureLayer.UNKNOWN
    tags: list[str] = field(default_factory=list)
    severity: str = "major"
    created_at: str = ""
    custom_assertion: Callable[[AttributionResult], bool] | None = None

    def __post_init__(self) -> None:
        """填充默认创建时间。"""
        if not self.created_at:
            self.created_at = datetime.now(timezone.utc).isoformat()

    def to_dict(self, *, include_trace: bool = True) -> dict[str, Any]:
        """序列化为 dict。

        Args:
            include_trace: 是否包含完整 Trace 数据（False 时只包含 trace run_id）。
        """
        trace_data: dict[str, Any] | None = None
        if self.trace is not None:
            if include_trace:
                trace_data = self.trace.to_dict()
            else:
                trace_data = {"run_id": self.trace.run_id}
        return {
            "case_id": self.case_id,
            "name": self.name,
            "description": self.description,
            "trace": trace_data,
            "expected_layer": self.expected_layer.value,
            "tags": list(self.tags),
            "severity": self.severity,
            "created_at": self.created_at,
        }


# ============================================================
# EvalSuite：测试集
# ============================================================


@dataclass
class EvalSuite:
    """Eval 测试集。

    属性说明：
    - suite_id: 测试集 ID
    - name: 测试集名称
    - description: 测试集描述
    - cases: 用例列表
    - version: 测试集版本（语义化版本）
    - created_at: 创建时间
    - tags: 测试集级标签
    """

    suite_id: str
    name: str
    description: str = ""
    cases: list[EvalCase] = field(default_factory=list)
    version: str = "0.1.0"
    created_at: str = ""
    tags: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        """填充默认创建时间。"""
        if not self.created_at:
            self.created_at = datetime.now(timezone.utc).isoformat()

    def add_case(self, case: EvalCase) -> "EvalSuite":
        """添加用例。"""
        self.cases.append(case)
        return self

    def remove_case(self, case_id: str) -> bool:
        """移除用例。"""
        for i, case in enumerate(self.cases):
            if case.case_id == case_id:
                del self.cases[i]
                return True
        return False

    def get_case(self, case_id: str) -> EvalCase | None:
        """获取用例。"""
        for case in self.cases:
            if case.case_id == case_id:
                return case
        return None

    @property
    def case_count(self) -> int:
        """用例数。"""
        return len(self.cases)

    def to_dict(self, *, include_trace: bool = True) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "suite_id": self.suite_id,
            "name": self.name,
            "description": self.description,
            "cases": [c.to_dict(include_trace=include_trace) for c in self.cases],
            "version": self.version,
            "created_at": self.created_at,
            "tags": list(self.tags),
        }


# ============================================================
# EvalCaseResult：单用例结果
# ============================================================


@dataclass
class EvalCaseResult:
    """单个 Eval 用例的执行结果。

    属性说明：
    - case_id: 关联的用例 ID
    - status: 执行状态（passed/failed/skipped/error）
    - attribution: 归因结果（skipped 时为 None）
    - reason: 状态理由（如跳过原因、失败原因）
    - duration_seconds: 执行耗时
    """

    case_id: str
    status: str = "failed"  # passed / failed / skipped / error
    attribution: AttributionResult | None = None
    reason: str = ""
    duration_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "case_id": self.case_id,
            "status": self.status,
            "attribution": self.attribution.to_dict() if self.attribution else None,
            "reason": self.reason,
            "duration_seconds": self.duration_seconds,
        }

    @property
    def is_passed(self) -> bool:
        """是否通过。"""
        return self.status == "passed"

    @property
    def is_skipped(self) -> bool:
        """是否跳过。"""
        return self.status == "skipped"


# ============================================================
# EvalSuiteResult：测试集结果
# ============================================================


@dataclass
class EvalSuiteResult:
    """Eval 测试集的执行结果。

    属性说明：
    - suite_id: 关联的测试集 ID
    - case_results: 各用例结果列表
    - started_at / ended_at: 起止时间
    - duration_seconds: 总耗时
    """

    suite_id: str
    case_results: list[EvalCaseResult] = field(default_factory=list)
    started_at: str = ""
    ended_at: str = ""
    duration_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "suite_id": self.suite_id,
            "case_results": [r.to_dict() for r in self.case_results],
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_seconds": self.duration_seconds,
            "summary": self.summary(),
        }

    # ------------------------------------------------------------
    # 统计属性
    # ------------------------------------------------------------

    @property
    def total_count(self) -> int:
        """总用例数。"""
        return len(self.case_results)

    @property
    def passed_count(self) -> int:
        """通过数。"""
        return sum(1 for r in self.case_results if r.status == "passed")

    @property
    def failed_count(self) -> int:
        """失败数。"""
        return sum(1 for r in self.case_results if r.status == "failed")

    @property
    def skipped_count(self) -> int:
        """跳过数。"""
        return sum(1 for r in self.case_results if r.status == "skipped")

    @property
    def error_count(self) -> int:
        """错误数（用例本身异常）。"""
        return sum(1 for r in self.case_results if r.status == "error")

    @property
    def passed_rate(self) -> float:
        """通过率（不含跳过）。"""
        non_skipped = self.total_count - self.skipped_count
        if non_skipped == 0:
            return 0.0
        return self.passed_count / non_skipped

    @property
    def is_all_passed(self) -> bool:
        """是否全部通过（忽略跳过）。"""
        non_skipped = [r for r in self.case_results if r.status != "skipped"]
        if not non_skipped:
            return False
        return all(r.status == "passed" for r in non_skipped)

    def summary(self) -> dict[str, Any]:
        """返回汇总统计。"""
        return {
            "total": self.total_count,
            "passed": self.passed_count,
            "failed": self.failed_count,
            "skipped": self.skipped_count,
            "error": self.error_count,
            "passed_rate": self.passed_rate,
            "is_all_passed": self.is_all_passed,
        }

    def get_failed_cases(self) -> list[EvalCaseResult]:
        """返回失败的用例结果。"""
        return [r for r in self.case_results if r.status == "failed"]

    def get_passed_cases(self) -> list[EvalCaseResult]:
        """返回通过的用例结果。"""
        return [r for r in self.case_results if r.status == "passed"]


# ============================================================
# EvalRunner：测试集执行器
# ============================================================


class EvalRunner:
    """Eval 测试集执行器。

    对每个 EvalCase：
    1. 检查 skip_tags，匹配则跳过
    2. 调用 FailureAttributor 归因 trace
    3. 对比归因层与 expected_layer（或调用 custom_assertion）
    4. 一致 → passed，不一致 → failed

    使用示例：
        runner = EvalRunner()
        result = runner.run(suite)
        if result.is_all_passed:
            print("所有回归用例通过")
    """

    def __init__(
        self,
        attributor: FailureAttributor | None = None,
        *,
        skip_tags: set[str] | None = None,
    ) -> None:
        """初始化。

        Args:
            attributor: 失败归因器，None 时使用默认实例。
            skip_tags: 跳过标签集合（用例 tags 与此集合有交集则跳过）。
        """
        self._attributor = attributor or FailureAttributor()
        self._skip_tags = skip_tags or set()

    def run(self, suite: EvalSuite) -> EvalSuiteResult:
        """执行测试集。

        Args:
            suite: 待执行的测试集。

        Returns:
            EvalSuiteResult 测试集结果。
        """
        import time

        started_at = _now_iso()
        start = time.monotonic()
        case_results: list[EvalCaseResult] = []

        for case in suite.cases:
            result = self._run_case(case)
            case_results.append(result)

        duration = time.monotonic() - start
        return EvalSuiteResult(
            suite_id=suite.suite_id,
            case_results=case_results,
            started_at=started_at,
            ended_at=_now_iso(),
            duration_seconds=duration,
        )

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _run_case(self, case: EvalCase) -> EvalCaseResult:
        """执行单个用例。"""
        import time

        # 1. 检查跳过
        if self._should_skip(case):
            return EvalCaseResult(
                case_id=case.case_id,
                status="skipped",
                attribution=None,
                reason="用例标签匹配跳过集合",
                duration_seconds=0.0,
            )

        # 2. 检查 trace
        if case.trace is None:
            return EvalCaseResult(
                case_id=case.case_id,
                status="error",
                attribution=None,
                reason="用例缺少 Trace",
                duration_seconds=0.0,
            )

        start = time.monotonic()
        try:
            # 3. 归因
            attribution = self._attributor.attribute(case.trace)
            duration = time.monotonic() - start

            # 4. 判定
            if case.custom_assertion is not None:
                # 自定义断言
                try:
                    passed = bool(case.custom_assertion(attribution))
                except Exception as error:
                    return EvalCaseResult(
                        case_id=case.case_id,
                        status="error",
                        attribution=attribution,
                        reason=f"自定义断言异常：{type(error).__name__}: {error}",
                        duration_seconds=duration,
                    )
            else:
                # 默认：对比失败层
                passed = attribution.layer is case.expected_layer

            status = "passed" if passed else "failed"
            reason = (
                "归因层与期望一致"
                if passed
                else f"归因层={attribution.layer.value}，期望层={case.expected_layer.value}"
            )

            return EvalCaseResult(
                case_id=case.case_id,
                status=status,
                attribution=attribution,
                reason=reason,
                duration_seconds=duration,
            )
        except Exception as error:
            duration = time.monotonic() - start
            return EvalCaseResult(
                case_id=case.case_id,
                status="error",
                attribution=None,
                reason=f"归因器异常：{type(error).__name__}: {error}",
                duration_seconds=duration,
            )

    def _should_skip(self, case: EvalCase) -> bool:
        """判断用例是否应跳过。"""
        if not self._skip_tags:
            return False
        return bool(set(case.tags) & self._skip_tags)


def _now_iso() -> str:
    """返回当前时间的 ISO 8601 UTC 字符串。"""
    return datetime.now(timezone.utc).isoformat()
