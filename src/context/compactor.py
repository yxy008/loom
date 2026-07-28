"""上下文压缩器：在 Agent Loop 步间压缩观察历史。

对标 Claude Code 的四层压缩中的两层：
- MicroCompact（微压缩）：清除旧工具结果，保留最近若干条完整观察
- FullCompact（全压缩）：用 LLM 总结旧观察，生成摘要文本

对应概念导论 T3（任务感知的上下文与状态管理）：
- 上下文窗口不等于任务状态：观察历史由代码治理，不依赖模型自觉
- 抽取靠模型，治理靠代码：哪些观察被压缩、哪些被保留由代码决定
- 失败降级：LLM 调用失败时仅做微压缩，不抛异常影响主流程

设计依据：
- 微压缩在每步开始前自动调用，零成本清除冗长工具输出
- 全压缩在观察数量超过阈值时触发，用 LLM 生成结构化摘要
- 保留最近 KEEP_RECENT 条完整观察，保证模型能看到最新执行结果
"""

from __future__ import annotations

from typing import Any

from src.agent.types import Observation
from src.model.client import ModelClient
from src.model.types import ModelRequest


class ContextCompactor:
    """上下文压缩器。

    提供两级压缩能力：
    1. 微压缩（micro_compact）：原地替换旧工具结果为简短摘要
    2. 全压缩（full_compact）：用 LLM 总结旧观察，替换为单条摘要

    使用示例：
        # 仅微压缩（无需模型客户端）
        compactor = ContextCompactor()
        compactor.micro_compact(observations)

        # 支持全压缩（注入模型客户端）
        compactor = ContextCompactor(model_client=client)
        if compactor.should_full_compact(observations):
            await compactor.full_compact(observations, task_description)

    属性说明：
    - COMPACTABLE_TOOLS: 可压缩的工具名集合，仅这些工具的观察会被微压缩
    - KEEP_RECENT: 保留最近 N 条完整观察
    - FULL_COMPACT_THRESHOLD: 观察数量超过此值时触发全压缩
    """

    # 可压缩的工具名集合：仅这些工具的观察结果会被微压缩
    COMPACTABLE_TOOLS = frozenset(
        {
            "file_read",
            "file_write",
            "file_edit",
            "shell_run",
            "glob_find",
            "grep_search",
            "list_dir",
        }
    )
    KEEP_RECENT = 8  # 保留最近 8 条完整观察（多文件任务需要更多上下文）
    FULL_COMPACT_THRESHOLD = 20  # 超过 20 条触发全压缩
    # 微压缩时摘要的最大字符数
    MICRO_SUMMARY_CHARS = 100
    # 全压缩时每条观察的最大字符数（用于构造 LLM 输入）
    FULL_COMPACT_OBS_CHARS = 500

    def __init__(self, model_client: ModelClient | None = None) -> None:
        """初始化，可选注入 ModelClient 用于全压缩。

        Args:
            model_client: 模型客户端。None 时仅支持微压缩，
                全压缩会降级为微压缩。
        """
        self._model_client = model_client

    # ------------------------------------------------------------
    # 微压缩
    # ------------------------------------------------------------

    def micro_compact(self, observations: list[Observation]) -> list[Observation]:
        """微压缩：清除旧工具结果，保留最近 KEEP_RECENT 条。

        对可压缩工具的旧观察结果替换为简短摘要，
        非可压缩工具的观察与最近 KEEP_RECENT 条观察保持完整。
        原地修改 observations 并返回。

        Args:
            observations: 观察历史列表（按时间顺序）。

        Returns:
            压缩后的观察列表（与输入为同一对象，原地修改）。
        """
        total = len(observations)
        if total <= self.KEEP_RECENT:
            return observations

        # 旧观察的索引范围：[0, total - KEEP_RECENT)
        old_end = total - self.KEEP_RECENT
        for index in range(old_end):
            obs = observations[index]
            if obs.tool_name in self.COMPACTABLE_TOOLS:
                # 替换为摘要，保留元数据便于追溯
                summary_output = self._make_micro_summary(obs)
                observations[index] = Observation(
                    tool_name=obs.tool_name,
                    success=obs.success,
                    output=summary_output,
                    error=obs.error,
                    metadata=dict(obs.metadata),
                )
        return observations

    # ------------------------------------------------------------
    # 全压缩
    # ------------------------------------------------------------

    async def full_compact(
        self,
        observations: list[Observation],
        task_description: str,
    ) -> list[Observation]:
        """全压缩：用 LLM 总结旧观察结果。

        摘要替换所有旧观察结果，只保留摘要 + 最近 KEEP_RECENT 条观察。
        若未注入 ModelClient 或 LLM 调用失败，降级为微压缩。
        原地修改 observations 并返回。

        Args:
            observations: 观察历史列表（按时间顺序）。
            task_description: 任务描述，作为摘要的上下文。

        Returns:
            压缩后的观察列表（与输入为同一对象，原地修改）。
        """
        # 未注入模型客户端：降级为微压缩
        if self._model_client is None:
            return self.micro_compact(observations)

        total = len(observations)
        if total <= self.KEEP_RECENT:
            return observations

        # 旧观察索引范围：[0, total - KEEP_RECENT)
        old_end = total - self.KEEP_RECENT
        old_observations = observations[:old_end]
        recent_observations = observations[old_end:]

        # 调用 LLM 生成摘要
        summary = await self._summarize_with_llm(old_observations, task_description)
        if summary is None:
            # LLM 调用失败，降级为微压缩
            return self.micro_compact(observations)

        # 替换：1 条摘要 Observation + 最近 KEEP_RECENT 条
        summary_observation = Observation(
            tool_name="context_compact",
            success=True,
            output=summary,
            metadata={
                "compact_kind": "full",
                "summarized_count": len(old_observations),
            },
        )
        # 原地修改 observations：先清空再填充
        new_observations: list[Observation] = [
            summary_observation
        ] + recent_observations
        observations.clear()
        observations.extend(new_observations)
        return observations

    def should_full_compact(self, observations: list[Observation]) -> bool:
        """判断是否需要全压缩。

        当观察数量超过 FULL_COMPACT_THRESHOLD 时返回 True。

        Args:
            observations: 观察历史列表。

        Returns:
            True 表示需要全压缩。
        """
        return len(observations) > self.FULL_COMPACT_THRESHOLD

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _make_micro_summary(self, observation: Observation) -> str:
        """构造微压缩摘要文本。

        对文件写入/编辑工具，显式保留文件路径信息，
        避免模型在上下文压缩后丢失"已生成哪些文件"的认知。

        Args:
            observation: 待压缩的观察。

        Returns:
            摘要文本，形如 [旧工具结果已清除: file_write -> path/to/file.js 已写入 X 字符]。
        """
        output_preview = (observation.output or "")[: self.MICRO_SUMMARY_CHARS]
        # 对文件写入/编辑工具，从 metadata 中提取路径信息显式保留
        path_info = ""
        if observation.tool_name in ("file_write", "file_edit", "file_multi_edit"):
            path = observation.metadata.get("path", "")
            if path:
                path_info = f" 文件: {path}"
        return (
            f"[旧工具结果已清除: {observation.tool_name} -> {output_preview}{path_info}]"
        )

    async def _summarize_with_llm(
        self,
        observations: list[Observation],
        task_description: str,
    ) -> str | None:
        """调用 LLM 总结观察历史。

        Args:
            observations: 待总结的观察列表。
            task_description: 任务描述，作为摘要的上下文。

        Returns:
            摘要文本，调用失败时返回 None。
        """
        if not observations:
            return None

        # 构造观察历史文本
        obs_lines: list[str] = []
        for index, obs in enumerate(observations, start=1):
            output_preview = (obs.output or "")[: self.FULL_COMPACT_OBS_CHARS]
            status = "成功" if obs.success else "失败"
            error_info = f" 错误：{obs.error}" if obs.error else ""
            # 对文件写入/编辑工具，显式保留文件路径信息
            path_info = ""
            if obs.tool_name in ("file_write", "file_edit", "file_multi_edit"):
                path = obs.metadata.get("path", "")
                if path:
                    path_info = f" 文件: {path}"
            obs_lines.append(
                f"{index}. [{obs.tool_name}] {status}{error_info}{path_info} 输出：{output_preview}"
            )
        obs_text = "\n".join(obs_lines)

        prompt_input = (
            f"任务：{task_description}\n\n"
            f"以下是 Agent 历史执行的观察记录，请总结关键信息：\n"
            f"{obs_text}\n\n"
            f"请输出一段简洁的摘要，保留关键事实、决策依据、未解决问题。"
            f"特别注意：必须列出已创建/修改的所有文件路径清单，"
            f"以及还需要完成的工作。"
        )

        request = ModelRequest(
            input=prompt_input,
            instructions=[
                "你是上下文压缩助手，负责总结 Agent 的执行历史。",
                "摘要应保留关键事实、决策依据、错误信息与未解决问题。",
                "不要编造未在观察记录中出现的信息。",
                "直接输出摘要文本，不要包含额外说明。",
            ],
            # 4.1 智能 Compaction：使用更便宜的 secondary 模型而非 primary，
            # 压缩是辅助任务，不需要主模型的强能力，降低成本
            model_role="secondary",
        )

        try:
            response = await self._model_client.request(request)  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            # 模型调用异常时降级为微压缩，不影响主流程
            return None

        if not response.is_valid or response.content is None:
            return None

        # content 可能是 str 或 dict，统一转 str
        content: Any = response.content
        if isinstance(content, str):
            return content
        return str(content)
