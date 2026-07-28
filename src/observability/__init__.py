"""观测、验证与 Eval 模块。

对应 spec Task 16-18：观测、验证与 Eval。

模块构成：
- trace: 执行轨迹记录（Trace / TraceEntry / TraceRecorder / TraceStore）
- replay: 过程回放（TraceReplayer）
- verifier: 独立验收机制（TestRunner / LintRunner / AssertionChecker）
- completion_gate: 完成前策略门（CompletionGate）
- attribution: 失败归因（FailureAttributor）
- eval: Eval 回归集（EvalSuite / EvalRunner）
- versioning: Loom 版本记录（LoomVersion / VersionedTrace）

设计依据：
- T4 独立控制：验收由代码执行，不依赖模型自觉
- 失败进入回归闭环：保存 Trace、定位失败层、加入 Eval 集
- 过程可还原：Trace 记录完整执行过程，支持回放
"""

from src.observability.trace import (
    Trace,
    TraceEntry,
    TraceRecorder,
    TraceStatus,
    TraceStore,
)
from src.observability.replay import TraceReplayer
from src.observability.verifier import (
    AcceptanceVerifierImpl,
    AssertionChecker,
    AssertionSpec,
    CommandRunner,
    CriteriaVerifier,
    LintRunner,
    ManualVerifier,
    TestRunner,
    VerificationResult,
    VerifierRegistry,
)
from src.observability.completion_gate import (
    CompletionDecision,
    CompletionDeniedError,
    CompletionGate,
)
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
from src.observability.versioning import (
    LoomVersion,
    VersionedConfig,
    VersionedTrace,
    VersionRecord,
)

__all__ = [
    "Trace",
    "TraceEntry",
    "TraceRecorder",
    "TraceStatus",
    "TraceStore",
    "TraceReplayer",
    "AcceptanceVerifierImpl",
    "AssertionChecker",
    "AssertionSpec",
    "CommandRunner",
    "CriteriaVerifier",
    "LintRunner",
    "ManualVerifier",
    "TestRunner",
    "VerificationResult",
    "VerifierRegistry",
    "CompletionDecision",
    "CompletionDeniedError",
    "CompletionGate",
    "AttributionResult",
    "FailureAttributor",
    "FailureLayer",
    "EvalCase",
    "EvalCaseResult",
    "EvalRunner",
    "EvalSuite",
    "EvalSuiteResult",
    "LoomVersion",
    "VersionedConfig",
    "VersionedTrace",
    "VersionRecord",
]
