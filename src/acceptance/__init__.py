"""四问法达标验收模块。

对应 spec Task 19：四问法达标验收。

模块构成：
- four_question: 四问法验收器（T1-T4 各自达标判定）

设计依据：
- 概念导论四问法：T1（运行时闭环）、T2（环境行动接口）、T3（任务感知上下文）、T4（独立控制验证）
- 抽取靠模型，治理靠代码：达标判定由代码核对证据，不依赖模型自述
- 验收证据来自已有模块：AgentResult / Session / Progress / Checkpoint / CompletionDecision 等
- 失败可追溯：每条验收结果携带证据列表与失败原因
"""

from src.acceptance.four_question import (
    AcceptanceEvidence,
    AcceptanceReport,
    FourQuestionAcceptor,
    QuestionResult,
    QuestionStatus,
    T1_EVIDENCE_KEYS,
    T2_EVIDENCE_KEYS,
    T3_EVIDENCE_KEYS,
    T4_EVIDENCE_KEYS,
)

__all__ = [
    "AcceptanceEvidence",
    "AcceptanceReport",
    "FourQuestionAcceptor",
    "QuestionResult",
    "QuestionStatus",
    "T1_EVIDENCE_KEYS",
    "T2_EVIDENCE_KEYS",
    "T3_EVIDENCE_KEYS",
    "T4_EVIDENCE_KEYS",
]
