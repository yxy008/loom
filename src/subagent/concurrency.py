"""并发控制器。

对应 spec SubTask 13.3：实现并发控制（子 Agent 并发执行、结果收集）。

ConcurrencyController 管理多个子 Agent 的并发执行：
- 通过 asyncio.Semaphore 限制最大并发数
- 用 asyncio.gather 并发启动所有子 Agent
- 子 Agent 失败不阻断其他子 Agent（return_exceptions=False，由 SubAgent 内部捕获异常）
- 支持运行中终止单个子 Agent
- 支持查询所有子 Agent 状态

设计依据：
- T4 独立控制：并发数由代码限制，不由模型决定
- 错误隔离：单个子 Agent 失败不影响其他子 Agent
- 资源可控：超出并发数的子 Agent 排队等待
- 可观测：所有子 Agent 状态可查询
"""

from __future__ import annotations

import asyncio
from typing import Any

from src.subagent.subagent import SubAgent
from src.subagent.types import SubAgentResult, SubAgentStatus


class ConcurrencyController:
    """并发控制器。

    管理多个 SubAgent 的并发执行与结果收集。

    使用示例：
        controller = ConcurrencyController(max_concurrent=4)
        # 提交多个子 Agent
        controller.submit(subagent_1)
        controller.submit(subagent_2)
        # 并发执行所有
        results = await controller.run_all()
        # 查询状态
        statuses = controller.get_status()
    """

    def __init__(self, *, max_concurrent: int = 4) -> None:
        """初始化并发控制器。

        Args:
            max_concurrent: 最大并发数。默认 4。

        Raises:
            ValueError: max_concurrent 小于 1。
        """
        if max_concurrent < 1:
            raise ValueError("max_concurrent 不能小于 1")
        self._max_concurrent = max_concurrent
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._subagents: dict[str, SubAgent] = {}
        self._tasks: dict[str, asyncio.Task[SubAgentResult]] = {}

    # ------------------------------------------------------------
    # 提交与查询
    # ------------------------------------------------------------

    def submit(self, subagent: SubAgent) -> None:
        """提交子 Agent 到控制器。

        Args:
            subagent: 待执行的子 Agent。

        Raises:
            ValueError: subagent_id 重复。
        """
        if subagent.subagent_id in self._subagents:
            raise ValueError(
                f"子 Agent 已提交: {subagent.subagent_id}"
            )
        self._subagents[subagent.subagent_id] = subagent

    def get_subagent(self, subagent_id: str) -> SubAgent | None:
        """获取子 Agent。

        Args:
            subagent_id: 子 Agent ID。

        Returns:
            SubAgent 实例，不存在时返回 None。
        """
        return self._subagents.get(subagent_id)

    def list_subagents(self) -> list[SubAgent]:
        """列出所有已提交的子 Agent。

        Returns:
            SubAgent 列表。
        """
        return list(self._subagents.values())

    def get_status(self) -> dict[str, SubAgentStatus]:
        """获取所有子 Agent 状态。

        Returns:
            {subagent_id: SubAgentStatus} 字典。
        """
        return {
            sid: subagent.status
            for sid, subagent in self._subagents.items()
        }

    @property
    def max_concurrent(self) -> int:
        """返回最大并发数。"""
        return self._max_concurrent

    @property
    def pending_count(self) -> int:
        """返回尚未执行（CREATED）的子 Agent 数。"""
        return sum(
            1
            for subagent in self._subagents.values()
            if subagent.status is SubAgentStatus.CREATED
        )

    @property
    def running_count(self) -> int:
        """返回执行中（RUNNING）的子 Agent 数。"""
        return sum(
            1
            for subagent in self._subagents.values()
            if subagent.status is SubAgentStatus.RUNNING
        )

    @property
    def terminal_count(self) -> int:
        """返回已终态的子 Agent 数。"""
        return sum(
            1
            for subagent in self._subagents.values()
            if subagent.is_terminal
        )

    # ------------------------------------------------------------
    # 并发执行
    # ------------------------------------------------------------

    async def run_all(self) -> list[SubAgentResult]:
        """并发执行所有已提交的子 Agent。

        子 Agent 失败不阻断其他子 Agent（异常由 SubAgent 内部捕获）。
        返回结果顺序与提交顺序一致。

        Returns:
            SubAgentResult 列表，顺序与 submit 顺序一致。
        """
        if not self._subagents:
            return []

        # 按提交顺序构造任务
        subagent_ids = list(self._subagents.keys())
        tasks = [
            asyncio.create_task(self._run_one(self._subagents[sid]))
            for sid in subagent_ids
        ]
        # 记录任务便于终止
        for sid, task in zip(subagent_ids, tasks):
            self._tasks[sid] = task

        # 并发等待所有完成（异常已在 SubAgent.run 内捕获）
        results = await asyncio.gather(*tasks)

        # 清理任务引用
        self._tasks.clear()

        return list(results)

    async def run_one(self, subagent: SubAgent) -> SubAgentResult:
        """执行单个子 Agent（受并发信号量限制）。

        Args:
            subagent: 待执行的子 Agent。

        Returns:
            SubAgentResult。
        """
        if subagent.subagent_id not in self._subagents:
            # 自动提交未注册的子 Agent
            self.submit(subagent)

        return await self._run_one(subagent)

    async def _run_one(self, subagent: SubAgent) -> SubAgentResult:
        """内部执行方法（带信号量限制）。

        Args:
            subagent: 待执行的子 Agent。

        Returns:
            SubAgentResult。
        """
        async with self._semaphore:
            return await subagent.run()

    # ------------------------------------------------------------
    # 终止与回收
    # ------------------------------------------------------------

    def terminate(self, subagent_id: str, reason: str = "") -> SubAgentResult | None:
        """终止指定子 Agent。

        Args:
            subagent_id: 子 Agent ID。
            reason: 终止原因。

        Returns:
            SubAgentResult（TERMINATED），子 Agent 不存在时返回 None。
        """
        subagent = self._subagents.get(subagent_id)
        if subagent is None:
            return None

        # 取消未完成的任务
        task = self._tasks.get(subagent_id)
        if task is not None and not task.done():
            task.cancel()

        return subagent.terminate(reason)

    def terminate_all(self, reason: str = "") -> list[SubAgentResult]:
        """终止所有未终态的子 Agent。

        Args:
            reason: 终止原因。

        Returns:
            被终止的 SubAgentResult 列表。
        """
        results: list[SubAgentResult] = []
        # 取消所有未完成任务
        for sid, task in list(self._tasks.items()):
            if not task.done():
                task.cancel()

        for subagent in self._subagents.values():
            if not subagent.is_terminal:
                result = subagent.terminate(reason)
                results.append(result)
        return results

    # ------------------------------------------------------------
    # 资源释放
    # ------------------------------------------------------------

    def release_all(self) -> None:
        """释放所有子 Agent 资源。

        终态后调用，清理每个子 Agent 占用的资源。
        """
        for subagent in self._subagents.values():
            subagent.release()
        self._subagents.clear()
        self._tasks.clear()

    # ------------------------------------------------------------
    # 统计
    # ------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        """返回控制器统计摘要。

        Returns:
            含总数、各状态计数、并发数等信息的 dict。
        """
        status_counts: dict[str, int] = {}
        for subagent in self._subagents.values():
            key = subagent.status.value
            status_counts[key] = status_counts.get(key, 0) + 1

        return {
            "total": len(self._subagents),
            "max_concurrent": self._max_concurrent,
            "status_counts": status_counts,
            "pending": self.pending_count,
            "running": self.running_count,
            "terminal": self.terminal_count,
        }
