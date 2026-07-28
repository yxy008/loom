"""基于 Agently 的记忆模型客户端。

对应 spec SubTask 10.1：记忆管线的模型调用层。

保留 scripts/03_extract_consolidated.py 和 04_promote_semantic.py 的
prompt 指令、output schema、重试逻辑，封装为 MemoryModelClient Protocol 实现。

设计依据：
- 抽取靠模型：会话摘要与候选记忆抽取由模型完成
- 治理靠代码：晋升判定（promotion_reason）不在此层，由 pipeline 代码执行
- 不破坏原有逻辑：prompt 指令、output schema、transient 校验原样保留
- 可注入 mock：实现 MemoryModelClient Protocol，测试时可替换
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")


def _is_transient_model_error(error: Exception) -> bool:
    """判断是否为瞬态模型错误。

    与 scripts/ 的 is_transient_model_error 逻辑一致。

    Args:
        error: 异常对象。

    Returns:
        是否为瞬态错误（可重试）。
    """
    message = str(error)
    return (
        "503" in message
        or "Service is too busy" in message
        or "service_unavailable" in message
        or "Expected response header Content-Type" in message
        or "transient_model_parse_failed" in message
    )


async def _run_with_retry(
    call: Callable[[], Awaitable[T]], *, attempts: int = 4
) -> T:
    """带重试的异步调用。

    与 scripts/ 的 run_model_request_with_retry 逻辑一致：
    - 线性退避（2 * attempt 秒）
    - 仅重试瞬态错误

    Args:
        call: 异步调用工厂。
        attempts: 最大尝试次数。

    Returns:
        调用结果。

    Raises:
        最后一次失败时抛出原始异常。
    """
    for attempt in range(1, attempts + 1):
        try:
            return await call()
        except Exception as error:
            if attempt >= attempts or not _is_transient_model_error(error):
                raise
            await asyncio.sleep(2 * attempt)
    raise RuntimeError("unreachable retry state")


class AgentlyMemoryModelClient:
    """基于 Agently 的记忆模型客户端。

    实现 MemoryModelClient Protocol，保留 scripts/03-04 的 prompt 逻辑。
    测试时可用 MockMemoryModelClient 替换，不依赖真实 API。

    使用方式：
        client = AgentlyMemoryModelClient()
        result = await client.extract_session_memories(session_events)
    """

    def __init__(
        self,
        *,
        configure: bool = True,
        project_root: Path | None = None,
    ) -> None:
        """初始化模型客户端。

        Args:
            configure: 是否立即配置 Agently（测试时设为 False）。
            project_root: 项目根目录（用于查找 .env），None 表示自动推断。
        """
        self._configured = False
        if configure:
            self._configure_model(project_root)

    def _configure_model(self, project_root: Path | None) -> None:
        """配置 Agently + DeepSeek。

        与 scripts/ 的 configure_model 逻辑一致：
        - 从 project_root 向上查找 .env
        - 读取 DEEPSEEK_API_KEY / BASE_URL / DEFAULT_MODEL
        - 配置 Agently OpenAICompatible

        Args:
            project_root: 项目根目录。

        Raises:
            RuntimeError: 缺少 DEEPSEEK_API_KEY 时。
        """
        if self._configured:
            return

        # 延迟导入 agently，避免无依赖环境导入失败
        from agently import Agently

        # 查找 .env
        try:
            from dotenv import load_dotenv
        except ImportError:
            load_dotenv = None  # type: ignore[assignment]

        if load_dotenv is not None:
            search_root = project_root or Path.cwd()
            for directory in (search_root, *search_root.parents):
                env_path = directory / ".env"
                if env_path.is_file():
                    load_dotenv(env_path, override=False)
                    break

        api_key = os.getenv("DEEPSEEK_API_KEY")
        if not api_key:
            raise RuntimeError(
                "需要 DEEPSEEK_API_KEY（放在项目根目录 .env 或 shell 导出）。"
            )

        Agently.set_settings(
            "OpenAICompatible",
            {
                "base_url": os.getenv(
                    "DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"
                ),
                "api_key": api_key,
                "model": os.getenv(
                    "DEEPSEEK_DEFAULT_MODEL", "deepseek-chat"
                ),
            },
        )
        self._configured = True

    async def extract_session_memories(
        self, session_events: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """单会话记忆抽取。

        保留 scripts/03 的 prompt 指令与 output schema：
        - 输入：会话事件流（event_id / role / text / tool / status）
        - 输出：episode_summary + memory_items
        - memory_items 含 type / statement / supported_event_ids / durable

        Args:
            session_events: 单会话的事件列表（dict 格式）。

        Returns:
            抽取结果，含 episode_summary 与 memory_items。

        Raises:
            RuntimeError: 模型返回结构无效时。
        """
        from agently import Agently

        payload = [
            {
                "event_id": event["event_id"],
                "role": event["role"],
                "text": event["text"],
                **(
                    {"tool": event["tool"], "status": event["status"]}
                    if event.get("tool")
                    else {}
                ),
            }
            for event in session_events
        ]

        async def request() -> dict[str, Any]:
            agent = Agently.create_agent()
            result = await (
                agent.info({"对话事件流": payload})
                .input("对这段对话事件流做记忆抽取。")
                .instruct(
                    [
                        "episode_summary：三句话以内，概括这次会话做了什么、失败过什么、怎么修正的。",
                        "memory_items：只抽取以后任务还会用得上的信息。",
                        "type 只能是 user_preference、fact、lesson 三类之一。",
                        "statement 写成脱离本次对话也能读懂的一句话。",
                        "supported_event_ids 只能取给定事件里的 event_id。",
                        "durable：用户明确表示长期生效才是 true。",
                    ]
                )
                .output(
                    {
                        "episode_summary": ("str",),
                        "memory_items": [
                            {
                                "type": ("str", "user_preference | fact | lesson"),
                                "statement": ("str",),
                                "supported_event_ids": [("str",)],
                                "durable": ("bool", "用户是否显式要求长期生效"),
                            }
                        ],
                    }
                )
                .async_start()
            )
            if not isinstance(result, dict) or "episode_summary" not in result or "memory_items" not in result:
                raise RuntimeError(
                    "transient_model_parse_failed: memory extraction returned invalid structure"
                )
            return result

        return await _run_with_retry(request)

    async def merge_candidates(
        self, candidates: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """候选记忆合并。

        保留 scripts/04 的 prompt 指令与 output schema：
        - 输入：候选记忆列表（candidate_id / type / statement）
        - 输出：合并后的记忆列表（statement / type / member_ids）

        Args:
            candidates: 候选记忆列表。

        Returns:
            合并后的记忆列表。

        Raises:
            RuntimeError: 模型返回结构无效时。
        """
        from agently import Agently

        async def request() -> dict[str, Any]:
            agent = Agently.create_agent()
            result = await (
                agent.info(
                    {
                        "候选记忆": [
                            {
                                "candidate_id": candidate["candidate_id"],
                                "type": candidate["type"],
                                "statement": candidate["statement"],
                            }
                            for candidate in candidates
                        ]
                    }
                )
                .input("判断候选记忆里哪些说的是同一件事，把同义的合并成一条。")
                .instruct(
                    [
                        "同一个偏好、同一条做法、同一个事实的不同表述要合并；",
                        "合并后的 statement 是一条规则，不是原句拼接；",
                        "member_ids 列出被合并进来的 candidate_id；",
                        "独立的候选也要输出，member_ids 只放它自己；",
                        "不要发明候选里没有的内容。",
                    ]
                )
                .output(
                    {
                        "merged_memories": [
                            {
                                "statement": ("str",),
                                "type": ("str", "user_preference | fact | lesson"),
                                "member_ids": [("str",)],
                            }
                        ]
                    }
                )
                .async_start()
            )
            if not isinstance(result, dict) or not isinstance(
                result.get("merged_memories"), list
            ):
                raise RuntimeError(
                    "transient_model_parse_failed: merge returned invalid structure"
                )
            return result

        result = await _run_with_retry(request)
        return result["merged_memories"]
