"""心跳整理器。

对应 spec SubTask 10.4：集成心跳整理器（后台触发抽取、合并、晋升、checkpoint）。

把 scripts/06_heartbeat_trigger.py 的逻辑重构为同进程调用：
- 不用 subprocess 调子脚本，改为同进程调用 MemoryPipeline 方法
- 不用 Agently TriggerFlow，改为简单的顺序执行
- 保留增量驱动逻辑（processed_event_ids 对比）
- 保留自适应间隔
- 保留"无新事件则跳过"的短路逻辑

心跳四步（与 scripts/06 一致）：
1. ensure_raw: 确保 raw 文件存在，加载事件 id 列表
2. scan_checkpoint: 对比 checkpoint，找出新事件
3. run_consolidation: 有新事件时触发 consolidate + promote_semantic + build_working_memory
4. write_checkpoint: 更新 checkpoint，生成报告

设计依据：
- 增量驱动：只处理新增的 raw 事件，避免重复整理
- 自适应间隔：根据新事件数量调整下次心跳间隔
- 短路优化：无新事件时跳过整理步骤
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.memory.io_utils import MemoryPaths, read_json, read_jsonl, write_json
from src.memory.pipeline import MemoryPipeline
from src.memory.types import HeartbeatStateData


# ============================================================
# 心跳报告
# ============================================================


@dataclass
class HeartbeatReport:
    """心跳报告。

    对应 heartbeat_state.json 的 last_report 字段。
    与 scripts/06 的报告结构一致。

    属性说明：
    - new_raw_count: 本次新事件数
    - processed_event_count: 累计已处理事件数
    - steps_ran: 本次运行的步骤列表
    - next_interval_seconds: 下次心跳间隔（秒）
    - skipped: 是否跳过整理（无新事件时为 True）
    - reason: 跳过原因（skipped=True 时有值）
    """

    new_raw_count: int = 0
    processed_event_count: int = 0
    steps_ran: list[str] = field(default_factory=list)
    next_interval_seconds: int = 900
    skipped: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict（与 scripts/06 的 last_report 格式兼容）。

        注意：skipped 与 reason 是扩展字段，scripts/06 没有这两个字段。
        写入 heartbeat_state.json 时只保留 scripts/06 的字段，保证兼容。
        """
        return {
            "new_raw_count": self.new_raw_count,
            "processed_event_count": self.processed_event_count,
            "steps_ran": list(self.steps_ran),
            "next_interval_seconds": self.next_interval_seconds,
        }


# ============================================================
# 心跳状态管理
# ============================================================


class HeartbeatState:
    """心跳状态管理。

    封装 heartbeat_state.json 的读写。
    与 scripts/06 的 read_state / write_state 逻辑一致。

    属性说明：
    - paths: 记忆路径管理器
    """

    def __init__(self, paths: MemoryPaths) -> None:
        """初始化心跳状态管理器。

        Args:
            paths: 记忆路径管理器。
        """
        self._paths = paths

    def load(self) -> HeartbeatStateData:
        """读取心跳状态。

        文件不存在时返回初始状态（空 processed_event_ids）。

        Returns:
            HeartbeatStateData 对象。
        """
        state_path = self._paths.heartbeat_state_path
        if not state_path.is_file():
            return HeartbeatStateData()
        return HeartbeatStateData.from_dict(read_json(state_path))

    def save(self, data: HeartbeatStateData) -> None:
        """写入心跳状态。

        Args:
            data: 心跳状态数据。
        """
        write_json(self._paths.heartbeat_state_path, data.to_dict())


# ============================================================
# 心跳执行器
# ============================================================


class HeartbeatRunner:
    """心跳执行器。

    把 scripts/06 的心跳逻辑重构为同进程调用。
    每次心跳执行四步：ensure_raw → scan_checkpoint → run_consolidation → write_checkpoint。

    与 scripts/06 的区别：
    - 不用 subprocess 调子脚本，改为同进程调用 MemoryPipeline
    - 不用 Agently TriggerFlow，改为顺序执行
    - 保留增量驱动与自适应间隔

    设计原则：
    - 增量驱动：只处理新增的 raw 事件
    - 短路优化：无新事件时跳过整理步骤
    - 幂等性：重复心跳不会重复整理已处理事件

    使用示例：
        runner = HeartbeatRunner(paths, pipeline, task="...", project_id="...")
        report = await runner.run_once()
    """

    # 整理步骤名称（与 scripts/06 的 STEP_SCRIPTS[1:] 对应）
    CONSOLIDATION_STEPS = ["consolidate", "promote_semantic", "build_working_memory"]

    def __init__(
        self,
        paths: MemoryPaths,
        pipeline: MemoryPipeline,
        *,
        task: str = "",
        project_id: str = "",
        top_k: int = 2,
        keywords: list[str] | None = None,
    ) -> None:
        """初始化心跳执行器。

        Args:
            paths: 记忆路径管理器。
            pipeline: 四层整理管线（心跳触发整理时调用）。
            task: 当前任务描述（构建 working memory 时用）。
            project_id: 项目标识。
            top_k: 选中片段数量。
            keywords: 可选场景关键词。
        """
        self._paths = paths
        self._pipeline = pipeline
        self._state = HeartbeatState(paths)
        self._task = task
        self._project_id = project_id
        self._top_k = top_k
        self._keywords = keywords

    # ------------------------------------------------------------
    # 执行一次心跳
    # ------------------------------------------------------------

    async def run_once(self) -> HeartbeatReport:
        """执行一次心跳。

        四步顺序执行：
        1. ensure_raw: 读取 raw 事件 id 列表
        2. scan_checkpoint: 对比 checkpoint 找新事件
        3. run_consolidation: 有新事件时触发整理
        4. write_checkpoint: 更新 checkpoint 与报告

        Returns:
            心跳报告。
        """
        # 步骤 1: 确保 raw 文件存在并加载事件 id
        raw_event_ids = self._ensure_raw()

        # 步骤 2: 对比 checkpoint 找新事件
        previous_state = self._state.load()
        new_event_ids = self._scan_checkpoint(raw_event_ids, previous_state)

        # 步骤 3: 有新事件时触发整理
        steps_ran: list[str] = []
        skipped = False
        reason = ""
        if not new_event_ids:
            skipped = True
            reason = "no_new_raw_events"
        else:
            steps_ran = await self._run_consolidation()

        # 步骤 4: 更新 checkpoint 与报告
        processed = sorted(
            set(previous_state.processed_event_ids) | set(new_event_ids)
        )
        # 如果没有任何新事件且 processed 为空，则用全量 raw_event_ids 兜底
        # 与 scripts/06 的逻辑一致
        if not processed and raw_event_ids:
            processed = list(raw_event_ids)

        report = HeartbeatReport(
            new_raw_count=len(new_event_ids),
            processed_event_count=len(processed),
            steps_ran=steps_ran,
            next_interval_seconds=self._adaptive_interval(len(new_event_ids)),
            skipped=skipped,
            reason=reason,
        )

        # 写回 checkpoint
        new_state = HeartbeatStateData(
            processed_event_ids=processed,
            last_report=report.to_dict(),
        )
        self._state.save(new_state)

        return report

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _ensure_raw(self) -> list[str]:
        """确保 raw 文件存在并返回事件 id 列表。

        与 scripts/06 的 ensure_raw_file 对应。
        如果 raw_events.jsonl 不存在，返回空列表（不主动收集，由适配层负责）。

        Returns:
            raw 事件 id 列表。
        """
        raw_path = self._paths.raw_events_path
        if not raw_path.is_file():
            return []
        raw_events = read_jsonl(raw_path)
        return [event["event_id"] for event in raw_events]

    def _scan_checkpoint(
        self,
        raw_event_ids: list[str],
        state: HeartbeatStateData,
    ) -> list[str]:
        """对比 checkpoint 找出未处理的新事件。

        与 scripts/06 的 scan_checkpoint 对应。

        Args:
            raw_event_ids: 当前 raw 事件 id 列表。
            state: 上次心跳状态。

        Returns:
            新事件 id 列表。
        """
        processed = set(state.processed_event_ids)
        return [eid for eid in raw_event_ids if eid not in processed]

    async def _run_consolidation(self) -> list[str]:
        """触发整理步骤。

        与 scripts/06 的 run_consolidation_steps 对应。
        依次执行 consolidate → promote_semantic → build_working_memory。

        Returns:
            实际运行的步骤名称列表。
        """
        # 阶段 2: 整理 consolidated
        await self._pipeline.consolidate()
        # 阶段 3: 语义晋升
        await self._pipeline.promote_semantic()
        # 阶段 4: 构建 working memory（需要 task 与 project_id）
        if self._task and self._project_id:
            self._pipeline.build_working_memory(
                self._task,
                self._project_id,
                top_k=self._top_k,
                keywords=self._keywords,
            )
        return list(self.CONSOLIDATION_STEPS)

    @staticmethod
    def _adaptive_interval(new_count: int) -> int:
        """根据新事件数量自适应下一次心跳间隔（秒）。

        与 scripts/06 的 adaptive_interval_seconds 一致：
        - new_count >= 10: 60 秒（高频）
        - new_count >= 1: 300 秒（中频）
        - 0: 900 秒（低频）

        Args:
            new_count: 新事件数量。

        Returns:
            下次心跳间隔（秒）。
        """
        if new_count >= 10:
            return 60
        if new_count >= 1:
            return 300
        return 900
