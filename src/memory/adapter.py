"""记忆适配层。

对应 spec SubTask 10.2/10.3：
- 记忆适配层（Agent Loop 调用记忆管线，不破坏原文件产物格式）
- 新任务唤起（从 semantic/consolidated 构建 task_brief）

MemoryAdapter 是 Agent Loop 调用记忆管线的统一入口，提供四个核心接口：
- record_event: 记录 raw 事件（Agent Loop 每步产生的事件）
- recall: 唤起记忆（新任务启动时构建 task_brief）
- trigger_heartbeat: 触发心跳整理（后台增量整理）
- get_task_brief: 获取当前 task_brief（注入 PromptBuilder）

设计依据：
- 上下文窗口不等于任务状态：记忆独立持久化，不依赖聊天历史
- 新任务唤起：从 semantic/consolidated 构建 task_brief，不回灌全部历史
- 适配层解耦：Agent Loop 不直接接触 pipeline / heartbeat 细节
- 不破坏产物格式：record_event 追加到 raw_events.jsonl，字段与 scripts/ 一致
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.memory.heartbeat import HeartbeatReport, HeartbeatRunner
from src.memory.io_utils import MemoryPaths, read_jsonl, write_jsonl
from src.memory.pipeline import MemoryPipeline
from src.memory.types import (
    MemoryEvent,
    MemoryModelClient,
    RawEvent,
    TaskBrief,
)


class MemoryAdapter:
    """记忆适配层。

    提供 Agent Loop 调用记忆管线的统一接口。
    封装 MemoryPipeline 与 HeartbeatRunner，对外暴露简单接口。

    使用示例：
        adapter = MemoryAdapter(paths, model_client, project_id="travel-agent")
        # 新任务启动：唤起记忆
        brief = await adapter.recall(task="带5岁女儿去上海玩两天...")
        # Agent Loop 每步记录事件
        adapter.record_event(MemoryEvent(...))
        # 空闲时触发心跳整理
        report = await adapter.trigger_heartbeat()
    """

    def __init__(
        self,
        paths: MemoryPaths,
        model_client: MemoryModelClient,
        *,
        project_id: str = "",
        default_top_k: int = 2,
        default_keywords: list[str] | None = None,
    ) -> None:
        """初始化记忆适配层。

        Args:
            paths: 记忆文件路径管理器。
            model_client: 模型客户端（注入，测试可替换 mock）。
            project_id: 默认项目标识。
            default_top_k: 默认选中片段数量。
            default_keywords: 默认场景关键词。
        """
        self._paths = paths
        self._pipeline = MemoryPipeline(paths, model_client)
        self._project_id = project_id
        self._default_top_k = default_top_k
        self._default_keywords = default_keywords
        self._heartbeat_runner: HeartbeatRunner | None = None

    # ------------------------------------------------------------
    # 记录 raw 事件
    # ------------------------------------------------------------

    def record_event(self, event: MemoryEvent, project_id: str | None = None) -> None:
        """记录 raw 事件。

        把 Agent Loop 产生的事件追加到 raw_events.jsonl。
        字段格式与 scripts/02 的产物一致。

        追加策略：读取现有 raw_events.jsonl，追加新事件，重写文件。
        这样保证文件格式一致，且不破坏已有事件。

        Args:
            event: 记忆事件。
            project_id: 项目标识（None 表示用默认值）。
        """
        proj_id = project_id or self._project_id
        raw_event = event.to_raw_event(proj_id)

        # 读取现有事件
        existing: list[dict[str, Any]] = []
        if self._paths.raw_events_path.is_file():
            existing = read_jsonl(self._paths.raw_events_path)

        # 追加新事件
        existing.append(raw_event.to_dict())

        # 重写文件
        write_jsonl(self._paths.raw_events_path, existing)

    def record_events(
        self,
        events: list[MemoryEvent],
        project_id: str | None = None,
    ) -> None:
        """批量记录 raw 事件。

        Args:
            events: 记忆事件列表。
            project_id: 项目标识（None 表示用默认值）。
        """
        proj_id = project_id or self._project_id

        # 读取现有事件
        existing: list[dict[str, Any]] = []
        if self._paths.raw_events_path.is_file():
            existing = read_jsonl(self._paths.raw_events_path)

        # 追加新事件
        for event in events:
            raw_event = event.to_raw_event(proj_id)
            existing.append(raw_event.to_dict())

        # 重写文件
        write_jsonl(self._paths.raw_events_path, existing)

    # ------------------------------------------------------------
    # 唤起记忆（新任务启动）
    # ------------------------------------------------------------

    async def recall(
        self,
        task: str,
        project_id: str | None = None,
        *,
        top_k: int | None = None,
        keywords: list[str] | None = None,
    ) -> TaskBrief:
        """唤起记忆（构建 task_brief）。

        对应 spec SubTask 10.3：新任务唤起。
        从 semantic_rules 和 consolidated_sessions 构建 working memory。

        两种模式：
        1. 已有产物：直接读取 semantic + consolidated，按任务打分构建 task_brief
        2. 无产物：返回空 task_brief（首次任务，无历史记忆）

        不主动触发整理（整理由心跳负责），只读取已有产物。

        Args:
            task: 当前任务描述。
            project_id: 项目标识（None 表示用默认值）。
            top_k: 选中片段数量（None 表示用默认值）。
            keywords: 可选场景关键词（None 表示用默认值）。

        Returns:
            TaskBrief 对象。
        """
        proj_id = project_id or self._project_id
        actual_top_k = top_k if top_k is not None else self._default_top_k
        actual_keywords = (
            keywords if keywords is not None else self._default_keywords
        )

        # 如果已有产物，直接构建 task_brief
        if self._paths.semantic_rules_path.is_file():
            return self._pipeline.build_working_memory(
                task,
                proj_id,
                top_k=actual_top_k,
                keywords=actual_keywords,
            )

        # 无产物：返回空 task_brief
        return TaskBrief(task=task, project_id=proj_id)

    # ------------------------------------------------------------
    # 触发心跳整理
    # ------------------------------------------------------------

    async def trigger_heartbeat(
        self,
        task: str | None = None,
        project_id: str | None = None,
    ) -> HeartbeatReport:
        """触发心跳整理。

        对应 spec SubTask 10.4：后台触发抽取、合并、晋升、checkpoint。
        增量整理 raw 事件，更新 semantic 与 working memory。

        Args:
            task: 当前任务描述（None 表示用初始化时的值）。
            project_id: 项目标识（None 表示用默认值）。

        Returns:
            心跳报告。
        """
        actual_task = task if task is not None else ""
        actual_project = project_id or self._project_id

        # 懒初始化 HeartbeatRunner（避免无 task 时报错）
        if self._heartbeat_runner is None or self._heartbeat_runner_needs_update(
            actual_task, actual_project
        ):
            self._heartbeat_runner = HeartbeatRunner(
                self._paths,
                self._pipeline,
                task=actual_task,
                project_id=actual_project,
                top_k=self._default_top_k,
                keywords=self._default_keywords,
            )

        return await self._heartbeat_runner.run_once()

    def _heartbeat_runner_needs_update(
        self, task: str, project_id: str
    ) -> bool:
        """检查 HeartbeatRunner 是否需要重建。

        Args:
            task: 当前任务。
            project_id: 项目标识。

        Returns:
            是否需要重建。
        """
        assert self._heartbeat_runner is not None
        return (
            self._heartbeat_runner._task != task  # noqa: SLF001
            or self._heartbeat_runner._project_id != project_id  # noqa: SLF001
        )

    # ------------------------------------------------------------
    # 获取当前 task_brief
    # ------------------------------------------------------------

    def get_task_brief(self) -> TaskBrief | None:
        """获取当前 task_brief。

        读取已存在的 task_brief.json，供 PromptBuilder 注入系统提示。

        Returns:
            TaskBrief 对象，文件不存在时返回 None。
        """
        return self._pipeline.load_task_brief()

    # ------------------------------------------------------------
    # 查询方法
    # ------------------------------------------------------------

    def get_pipeline(self) -> MemoryPipeline:
        """获取底层管线（供高级用法使用）。"""
        return self._pipeline

    def get_paths(self) -> MemoryPaths:
        """获取记忆路径管理器。"""
        return self._paths

    def load_raw_events(self) -> list[RawEvent]:
        """读取所有 raw 事件。

        Returns:
            RawEvent 列表，文件不存在时返回空列表。
        """
        if not self._paths.raw_events_path.is_file():
            return []
        return [
            RawEvent.from_dict(row)
            for row in read_jsonl(self._paths.raw_events_path)
        ]
