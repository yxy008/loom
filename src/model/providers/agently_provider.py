"""Agently Provider：基于 Agently 框架的模型调用。

迁移现有 ModelClient.request 中的 Agently 调用逻辑，
保持与 DeepSeek 等 OpenAI 兼容服务的兼容性。

设计依据：
- 保留现有 Agently 链式调用方式（info / instruct / output / input / async_start）
- Agently 全局配置由 ModelClient.__init__ 中的 configure_agently 完成
- AgentlyProvider 只负责调用，不负责配置，避免与 ModelClient 重复
- 结构化输出校验仍由 ModelClient 完成，Provider 只返回原始结果
"""

from __future__ import annotations

from typing import Any

from src.config.settings import ModelConfig
from src.model.types import ModelRequest


class AgentlyProvider:
    """Agently 框架 Provider。

    通过 Agently.create_agent() 创建 Agent，按链式调用发起请求。
    适用于 DeepSeek 等 OpenAI 兼容服务。

    使用前需确保 Agently 已配置（由 ModelClient.__init__ 调用 configure_agently 完成）。

    token 用量：Agently 链式调用的返回值不统一暴露 usage 字段，
    last_usage 始终为 None。如需 token 计数，请改用 openai/http provider。
    """

    name = "agently"
    # 上一次 complete() 调用的 token 用量；Agently 不暴露用量，保持 None
    last_usage: dict[str, Any] | None = None

    async def complete(self, req: ModelRequest, config: ModelConfig) -> Any:
        """执行 Agently 模型请求。

        Args:
            req: 模型请求对象。
            config: 模型配置（保留参数，Agently 使用全局配置）。

        Returns:
            Agently 返回的原始结果（dict 或 str）。

        Raises:
            ImportError: 当 agently 未安装时。
            RuntimeError: 当调用失败时。
        """
        from agently import Agently

        agent = Agently.create_agent()
        if req.info:
            agent.info(req.info)
        if req.instructions:
            agent.instruct(req.instructions)
        if req.output_schema:
            agent.output(req.output_schema)
        result = await agent.input(req.input).async_start()
        # Agently 不统一暴露 usage 字段，保持 last_usage 为 None
        self.last_usage = None
        return result
