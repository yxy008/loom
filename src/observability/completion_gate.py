"""完成前策略门。

对应 spec SubTask 17.2：完成前强制检查验收标准。

设计依据：
- T4 独立控制：完成由证据决定，模型说"完成"不算数，必须运行验收器核对
- 与 PolicyGate 区别：PolicyGate 是工具执行前的风险检查；
  CompletionGate 是任务完成前的验收检查
- 默认安全：未通过验收时拒绝完成
- 错误不抛上层：失败转为决策结果（must_pass 例外，用于强制场景）

调用位置（AgentLoop 中）：
1. 模型声明 stop 后，调用 completion_gate.check(contract)
2. decision.approved=True 时宣布任务完成
3. decision.approved=False 时把失败原因反馈给 Agent 继续推进

接口：
- check(contract) -> CompletionDecision：同步检查（内部用 asyncio.run）
- check_async(contract) -> CompletionDecision：异步检查（推荐在 AgentLoop 内使用）
- must_pass(contract)：强制版本，未通过抛 CompletionDeniedError
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from src.contract.types import TaskContract
from src.observability.verifier import (
    AcceptanceVerifierImpl,
    VerificationResult,
)


# ============================================================
# 异常：完成被拒绝
# ============================================================


class CompletionDeniedError(Exception):
    """完成被拒绝异常。

    由 must_pass 抛出，携带失败原因与未通过的验收标准。
    """

    def __init__(self, decision: "CompletionDecision") -> None:
        """初始化。

        Args:
            decision: 拒绝完成的决策。
        """
        self.decision = decision
        reasons = "; ".join(decision.failed_criteria) or decision.reason
        super().__init__(f"任务完成被拒绝：{reasons}")


# ============================================================
# 完成决策数据结构
# ============================================================


@dataclass
class CompletionDecision:
    """完成决策结果。

    属性说明：
    - approved: 是否批准完成
    - reason: 决策理由（用于日志与归因）
    - contract_id: 关联的契约 ID
    - total_criteria: 验收标准总数
    - passed_count: 通过的标准数
    - failed_criteria: 未通过的标准描述列表
    - results: 按验收标准描述索引的核对结果
    - checked_at: 检查时间（ISO 8601 UTC）
    - duration_seconds: 检查耗时
    """

    approved: bool
    reason: str = ""
    contract_id: str = ""
    total_criteria: int = 0
    passed_count: int = 0
    failed_criteria: list[str] = field(default_factory=list)
    results: dict[str, VerificationResult] = field(default_factory=dict)
    checked_at: str = ""
    duration_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "approved": self.approved,
            "reason": self.reason,
            "contract_id": self.contract_id,
            "total_criteria": self.total_criteria,
            "passed_count": self.passed_count,
            "failed_criteria": list(self.failed_criteria),
            "results": {
                desc: result.to_dict() for desc, result in self.results.items()
            },
            "checked_at": self.checked_at,
            "duration_seconds": self.duration_seconds,
        }

    @property
    def is_full_pass(self) -> bool:
        """是否所有验收标准均通过。"""
        return (
            self.total_criteria > 0
            and self.passed_count == self.total_criteria
        )

    @property
    def is_empty_contract(self) -> bool:
        """是否空契约（无验收标准）。"""
        return self.total_criteria == 0


# ============================================================
# 完成策略
# ============================================================


def _now_iso() -> str:
    """返回当前时间的 ISO 8601 UTC 字符串。"""
    return datetime.now(timezone.utc).isoformat()


class CompletionGate:
    """完成前策略门。

    在 Agent 声明 stop 后、宣布任务完成前强制检查验收标准。
    与 PolicyGate 区别：
    - PolicyGate 是工具执行前的风险检查（按动作风险等级与策略规则）
    - CompletionGate 是任务完成前的验收检查（按契约验收标准）

    检查流程：
    1. 调用 AcceptanceVerifier 核对契约的所有 AcceptanceCriteria
    2. 统计通过 / 未通过的标准数
    3. 全部通过 → approved=True
    4. 任一未通过 → approved=False，附失败原因列表
    5. 空契约（无验收标准）按配置处理（默认拒绝，避免空契约误判完成）

    使用示例：
        verifier = AcceptanceVerifierImpl(registry)
        gate = CompletionGate(verifier)
        decision = gate.check(contract)
        if decision.approved:
            # 宣布任务完成
            ...
        else:
            # 反馈失败原因，Agent 继续
            ...
    """

    def __init__(
        self,
        verifier: AcceptanceVerifierImpl,
        *,
        allow_empty_contract: bool = False,
    ) -> None:
        """初始化完成策略门。

        Args:
            verifier: 独立验收器实例。
            allow_empty_contract: 是否允许无验收标准的契约通过。
                False（默认）时空契约被拒绝（安全默认，避免空契约误判完成）。
                True 时空契约视为通过。
        """
        self._verifier = verifier
        self._allow_empty = allow_empty_contract
        # 统计信息
        self._check_count: int = 0
        self._pass_count: int = 0
        self._fail_count: int = 0
        # 最近一次决策
        self._last_decision: CompletionDecision | None = None

    # ------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------

    @property
    def verifier(self) -> AcceptanceVerifierImpl:
        """返回内部验收器。"""
        return self._verifier

    @property
    def allow_empty_contract(self) -> bool:
        """是否允许空契约通过。"""
        return self._allow_empty

    @property
    def check_count(self) -> int:
        """总检查次数。"""
        return self._check_count

    @property
    def pass_count(self) -> int:
        """通过次数。"""
        return self._pass_count

    @property
    def fail_count(self) -> int:
        """拒绝次数。"""
        return self._fail_count

    @property
    def last_decision(self) -> CompletionDecision | None:
        """最近一次决策。"""
        return self._last_decision

    # ------------------------------------------------------------
    # 同步检查
    # ------------------------------------------------------------

    def check(self, contract: TaskContract) -> CompletionDecision:
        """同步检查任务是否可宣布完成。

        内部用 asyncio.run 包裹异步验收器。
        AgentLoop 中如果在事件循环内，应使用 check_async。

        Args:
            contract: 待检查的任务契约。

        Returns:
            CompletionDecision 完成决策。
        """
        start = _monotonic()
        results = self._run_verify(contract)
        decision = self._build_decision(contract, results, start)
        self._record_decision(decision)
        return decision

    async def check_async(
        self, contract: TaskContract
    ) -> CompletionDecision:
        """异步检查任务是否可宣布完成。

        推荐 AgentLoop 在事件循环内使用此方法，避免 asyncio.run 嵌套。

        Args:
            contract: 待检查的任务契约。

        Returns:
            CompletionDecision 完成决策。
        """
        start = _monotonic()
        results = await self._verifier.verify_async(contract)
        decision = self._build_decision(contract, results, start)
        self._record_decision(decision)
        return decision

    # ------------------------------------------------------------
    # 强制版本：未通过抛异常
    # ------------------------------------------------------------

    def must_pass(self, contract: TaskContract) -> None:
        """强制检查，未通过抛 CompletionDeniedError。

        适用于不允许跳过完成检查的场景（如最终交付前的硬性校验）。

        Args:
            contract: 待检查的任务契约。

        Raises:
            CompletionDeniedError: 验收未通过。
        """
        decision = self.check(contract)
        if not decision.approved:
            raise CompletionDeniedError(decision)

    async def must_pass_async(self, contract: TaskContract) -> None:
        """异步强制检查，未通过抛 CompletionDeniedError。"""
        decision = await self.check_async(contract)
        if not decision.approved:
            raise CompletionDeniedError(decision)

    # ------------------------------------------------------------
    # 统计重置
    # ------------------------------------------------------------

    def reset_stats(self) -> None:
        """重置统计信息（不影响 last_decision）。"""
        self._check_count = 0
        self._pass_count = 0
        self._fail_count = 0

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _run_verify(
        self, contract: TaskContract
    ) -> dict[str, VerificationResult]:
        """同步执行验收（处理事件循环嵌套）。"""
        # 先检测是否已在事件循环中，避免创建被丢弃的协程
        # （asyncio.run 在事件循环中会立即抛 RuntimeError，导致
        #   verify_async(contract) 创建的协程从未被 await）
        try:
            asyncio.get_running_loop()
            in_loop = True
        except RuntimeError:
            in_loop = False

        if in_loop:
            self._verifier.verify(contract)
            return dict(self._verifier.last_results)

        try:
            return asyncio.run(self._verifier.verify_async(contract))
        except RuntimeError:
            # 已在事件循环中：退化为同步 verify
            self._verifier.verify(contract)
            return dict(self._verifier.last_results)

    def _build_decision(
        self,
        contract: TaskContract,
        results: dict[str, VerificationResult],
        start: float,
    ) -> CompletionDecision:
        """根据验收结果构造决策。"""
        total = len(contract.acceptance_criteria)
        duration = _monotonic() - start

        # 空契约处理
        if total == 0:
            approved = self._allow_empty
            return CompletionDecision(
                approved=approved,
                reason=(
                    "无验收标准的契约"
                    + ("，按配置允许通过" if approved else "，拒绝完成")
                ),
                contract_id=contract.contract_id,
                total_criteria=0,
                passed_count=0,
                failed_criteria=[],
                results={},
                checked_at=_now_iso(),
                duration_seconds=duration,
            )

        # 统计通过 / 未通过
        failed_descs: list[str] = []
        passed_count = 0
        for criteria in contract.acceptance_criteria:
            result = results.get(criteria.description)
            if result is not None and result.passed:
                passed_count += 1
            else:
                failed_descs.append(criteria.description)

        approved = passed_count == total
        if approved:
            reason = f"所有 {total} 条验收标准均通过"
        else:
            reason = f"{len(failed_descs)}/{total} 条验收标准未通过"

        return CompletionDecision(
            approved=approved,
            reason=reason,
            contract_id=contract.contract_id,
            total_criteria=total,
            passed_count=passed_count,
            failed_criteria=failed_descs,
            results=results,
            checked_at=_now_iso(),
            duration_seconds=duration,
        )

    def _record_decision(self, decision: CompletionDecision) -> None:
        """记录决策到统计。"""
        self._check_count += 1
        if decision.approved:
            self._pass_count += 1
        else:
            self._fail_count += 1
        self._last_decision = decision


def _monotonic() -> float:
    """返回单调时钟时间（避免在模块顶部 import time）。"""
    import time

    return time.monotonic()
