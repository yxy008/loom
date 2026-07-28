"""四层记忆整理管线。

对应 spec SubTask 10.1/10.3：将记忆管线重构为正式模块。

把 scripts/08/memory_pipeline.py 的 build_file_memory 拆分为可单独调用的
四个阶段方法，并保留原有产物格式与字段契约。

四阶段：
1. collect_raw: 收集 raw 事件 → raw_events.jsonl + event_index.jsonl
2. consolidate: 抽取会话摘要与候选记忆 → consolidated_sessions.jsonl + candidate_memories.jsonl
3. promote_semantic: 合并候选、判定晋升 → semantic_rules.jsonl + kept_candidates.jsonl + promotion_report.json
4. build_working_memory: 按任务挑选规则与片段 → task_brief.json

设计依据：
- 抽取靠模型（阶段 2/3 的模型调用），治理靠代码（晋升判定 promotion_reason）
- 不破坏原有产物格式：to_dict 输出字段与 scripts/ 完全一致
- 路径参数化：通过 MemoryPaths 管理所有产物路径
- 模型客户端注入：通过 MemoryModelClient Protocol，测试可替换
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.memory.io_utils import MemoryPaths, read_json, read_jsonl, write_json, write_jsonl
from src.memory.types import (
    SEMANTIC_KIND_BY_TYPE,
    CandidateMemory,
    ConsolidatedSession,
    KeptCandidate,
    MemoryModelClient,
    RawEvent,
    SemanticRule,
    TaskBrief,
)


# ============================================================
# 管线结果
# ============================================================


@dataclass
class PipelineResult:
    """管线执行结果。

    记录四阶段产物的统计信息。

    属性说明：
    - raw_count: raw 事件数量
    - consolidated_count: 整理后会话数量
    - candidate_count: 候选记忆数量
    - semantic_count: 晋升规则数量
    - kept_count: 暂留候选数量
    - task_brief: 生成的任务简报（None 表示未构建）
    - paths: 产物文件路径映射
    """

    raw_count: int = 0
    consolidated_count: int = 0
    candidate_count: int = 0
    semantic_count: int = 0
    kept_count: int = 0
    task_brief: TaskBrief | None = None
    paths: dict[str, Path] = field(default_factory=dict)


# ============================================================
# 晋升判定（代码层，不靠模型）
# ============================================================


def promotion_reason(
    merged_type: str,
    members: list[dict[str, Any]],
    supporting_event_ids: list[str],
    event_by_id: dict[str, dict[str, Any]],
) -> str | None:
    """判定合并后的记忆是否可晋升为语义规则。

    与 scripts/04_promote_semantic.py 的 promotion_reason 逻辑一致：
    - repeated_across_sessions: 跨 2 个以上会话出现
    - tool_failure_evidence: 有失败事件支撑
    - explicit_user_instruction: 用户显式要求长期生效
    - None: 证据不足，保留为 kept_candidate

    此函数是"治理靠代码"的核心：晋升判定不交给模型，由代码按规则判定。

    Args:
        merged_type: 合并后的类型（user_preference / fact / lesson）。
        members: 合并成员列表（含 session_id / durable 字段）。
        supporting_event_ids: 支撑事件 id 列表。
        event_by_id: 事件 id 到事件的映射（用于查 status）。

    Returns:
        晋升原因字符串，None 表示不晋升。
    """
    supporting_sessions = {member["session_id"] for member in members}
    failure_backed = any(
        event_by_id[event_id].get("status") == "failed"
        for event_id in supporting_event_ids
        if event_id in event_by_id
    )
    explicit_durable = merged_type == "user_preference" and any(
        member.get("durable") for member in members
    )
    if len(supporting_sessions) >= 2:
        return "repeated_across_sessions"
    if failure_backed:
        return "tool_failure_evidence"
    if explicit_durable:
        return "explicit_user_instruction"
    return None


# ============================================================
# 打分函数（构建 working memory 用）
# ============================================================


def score_by_keywords(text: str, query: str, keywords: list[str]) -> int:
    """按指定关键词打分。

    与 scripts/05 的 score_text 逻辑一致：
    - 关键词同时在 text 和 query 中：+2
    - 关键词只在 text 中：+1

    Args:
        text: 待评分文本。
        query: 任务文本。
        keywords: 关键词列表。

    Returns:
        匹配分数。
    """
    return sum(2 for kw in keywords if kw in text and kw in query) + sum(
        1 for kw in keywords if kw in text and kw not in query
    )


def score_by_overlap(text: str, query: str) -> int:
    """按词重叠打分（通用，不依赖场景关键词）。

    将 text 与 query 分词后计算重叠词数。

    Args:
        text: 待评分文本。
        query: 任务文本。

    Returns:
        重叠词数。
    """
    import re

    # 英文按非字母数字分割，中文按 2-gram
    text_words = set(re.findall(r"[a-zA-Z]+", text.lower()))
    text_words.update(re.findall(r"[\u4e00-\u9fa5]{2}", text))
    query_words = set(re.findall(r"[a-zA-Z]+", query.lower()))
    query_words.update(re.findall(r"[\u4e00-\u9fa5]{2}", query))
    return len(text_words & query_words)


# ============================================================
# 四层整理管线
# ============================================================


class MemoryPipeline:
    """四层记忆整理管线。

    把 scripts/08/memory_pipeline.py 的 build_file_memory 拆分为可单独调用的
    四个阶段方法。每个阶段读取上一阶段产物，写入本阶段产物。

    设计原则：
    - 阶段解耦：每个阶段可单独调用（前提是上游产物已存在）
    - 格式锁定：to_dict 输出字段与 scripts/ 完全一致
    - 模型注入：阶段 2/3 的模型调用通过 MemoryModelClient 注入
    - 路径参数化：通过 MemoryPaths 管理所有产物路径

    使用示例：
        paths = MemoryPaths(memory_dir=Path("/data/memory"))
        pipeline = MemoryPipeline(paths, model_client)
        await pipeline.collect_raw(events)
        await pipeline.consolidate(project_id="travel-agent")
        await pipeline.promote_semantic()
        brief = pipeline.build_working_memory(task="...", project_id="travel-agent")
    """

    def __init__(
        self,
        paths: MemoryPaths,
        model_client: MemoryModelClient,
    ) -> None:
        """初始化管线。

        Args:
            paths: 记忆文件路径管理器。
            model_client: 模型客户端（用于会话抽取与候选合并）。
        """
        self._paths = paths
        self._model_client = model_client

    # ------------------------------------------------------------
    # 阶段 1: 收集 raw 事件
    # ------------------------------------------------------------

    def collect_raw(self, events: list[dict[str, Any]]) -> list[RawEvent]:
        """收集 raw 事件。

        把原始事件写入 raw_events.jsonl 和 event_index.jsonl。
        两个文件字段一致，event_index 是 raw 的副本（用于 04 的 event_by_id 查找）。

        Args:
            events: 原始事件列表（dict 格式，需含 event_id / project_id /
                session_id / turn / role / text，可选 tool / status）。

        Returns:
            RawEvent 对象列表。
        """
        self._paths.ensure_dirs()

        raw_events = [RawEvent.from_dict(event) for event in events]
        raw_rows = [event.to_dict() for event in raw_events]

        # raw_events.jsonl 与 event_index.jsonl 字段一致
        write_jsonl(self._paths.raw_events_path, raw_rows)
        write_jsonl(self._paths.event_index_path, raw_rows)

        return raw_events

    # ------------------------------------------------------------
    # 阶段 2: 整理 consolidated
    # ------------------------------------------------------------

    async def consolidate(
        self,
        *,
        project_id: str | None = None,
    ) -> tuple[list[ConsolidatedSession], list[CandidateMemory]]:
        """整理 consolidated 层。

        读取 raw_events.jsonl，按会话分组，调用模型抽取会话摘要与候选记忆。
        写入 consolidated_sessions.jsonl 和 candidate_memories.jsonl。

        与 scripts/03 的逻辑一致：
        - 按 (project_id, session_id) 分组
        - 每组调 extract_session_memories
        - candidate_id 格式 "<session_id>#<idx>"
        - supported_event_ids 必须在 event_by_id 中存在

        Args:
            project_id: 可选项目过滤，None 表示处理所有项目。

        Returns:
            (ConsolidatedSession 列表, CandidateMemory 列表)。

        Raises:
            FileNotFoundError: raw_events.jsonl 不存在时。
        """
        if not self._paths.raw_events_path.is_file():
            raise FileNotFoundError(
                f"raw_events.jsonl 不存在，请先调用 collect_raw: {self._paths.raw_events_path}"
            )

        raw_events = read_jsonl(self._paths.raw_events_path)

        # 过滤项目
        if project_id is not None:
            raw_events = [
                e for e in raw_events if e.get("project_id") == project_id
            ]

        # 构建 event_by_id 查找表（用于校验 supported_event_ids）
        event_by_id: dict[str, dict[str, Any]] = {
            event["event_id"]: event for event in raw_events
        }

        # 按 (project_id, session_id) 分组
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for event in raw_events:
            key = (event["project_id"], event["session_id"])
            grouped[key].append(event)

        consolidated_rows: list[ConsolidatedSession] = []
        candidate_rows: list[CandidateMemory] = []

        for (proj_id, session_id), session_events in grouped.items():
            session_events.sort(key=lambda e: e["turn"])
            extraction = await self._model_client.extract_session_memories(
                session_events
            )
            memory_items = list(extraction.get("memory_items") or [])

            consolidated_rows.append(
                ConsolidatedSession(
                    project_id=proj_id,
                    session_id=session_id,
                    summary=extraction["episode_summary"],
                    source_event_ids=[e["event_id"] for e in session_events],
                    candidate_count=len(memory_items),
                )
            )

            for index, item in enumerate(memory_items):
                candidate_rows.append(
                    CandidateMemory(
                        candidate_id=f"{session_id}#{index}",
                        project_id=proj_id,
                        session_id=session_id,
                        type=str(item.get("type", "fact")),
                        statement=str(item.get("statement", "")),
                        durable=bool(item.get("durable")),
                        supported_event_ids=[
                            event_id
                            for event_id in (item.get("supported_event_ids") or [])
                            if event_id in event_by_id
                        ],
                    )
                )

        # 写入产物
        write_jsonl(
            self._paths.consolidated_sessions_path,
            [row.to_dict() for row in consolidated_rows],
        )
        write_jsonl(
            self._paths.candidate_memories_path,
            [row.to_dict() for row in candidate_rows],
        )

        return consolidated_rows, candidate_rows

    # ------------------------------------------------------------
    # 阶段 3: 语义晋升
    # ------------------------------------------------------------

    async def promote_semantic(
        self,
    ) -> tuple[list[SemanticRule], list[KeptCandidate]]:
        """语义晋升。

        读取 candidate_memories.jsonl，调用模型合并同义候选，
        代码判定晋升（promotion_reason），写入：
        - semantic_rules.jsonl: 已晋升规则
        - kept_candidates.jsonl: 暂留候选
        - promotion_report.json: 晋升报告

        与 scripts/04 的逻辑一致：
        - 按 project_id 分组合并
        - rule_id 格式 "rule_NNN"（全局递增）
        - 晋升判定由 promotion_reason 函数执行（代码层）
        - 未晋升的写入 kept_candidates，reason="not_enough_evidence"

        Returns:
            (SemanticRule 列表, KeptCandidate 列表)。

        Raises:
            FileNotFoundError: candidate_memories.jsonl 不存在时。
        """
        if not self._paths.candidate_memories_path.is_file():
            raise FileNotFoundError(
                f"candidate_memories.jsonl 不存在，请先调用 consolidate: "
                f"{self._paths.candidate_memories_path}"
            )

        # 读取候选记忆与事件索引
        candidate_rows = read_jsonl(self._paths.candidate_memories_path)
        event_index_path = self._paths.event_index_path
        event_by_id: dict[str, dict[str, Any]] = {}
        if event_index_path.is_file():
            event_by_id = {
                e["event_id"]: e for e in read_jsonl(event_index_path)
            }

        # 读取 consolidated（用于 derived_from 的 summary）
        consolidated_by_session: dict[str, dict[str, Any]] = {}
        if self._paths.consolidated_sessions_path.is_file():
            for row in read_jsonl(self._paths.consolidated_sessions_path):
                consolidated_by_session[row["session_id"]] = row

        # 按 project_id 分组
        candidates_by_project: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for candidate in candidate_rows:
            candidates_by_project[candidate["project_id"]].append(candidate)

        semantic_rules: list[SemanticRule] = []
        kept_candidates: list[KeptCandidate] = []
        rule_index = 1

        for proj_id, project_candidates in candidates_by_project.items():
            merged_memories = await self._model_client.merge_candidates(
                project_candidates
            )
            candidate_by_id = {
                c["candidate_id"]: c for c in project_candidates
            }

            for merged in merged_memories:
                member_ids = merged.get("member_ids") or []
                members = [
                    candidate_by_id[mid]
                    for mid in member_ids
                    if mid in candidate_by_id
                ]
                if not members:
                    continue

                supporting_event_ids = sorted(
                    {eid for m in members for eid in m["supported_event_ids"]}
                )
                supporting_sessions = sorted(
                    {m["session_id"] for m in members}
                )
                merged_type = str(merged.get("type", "fact"))
                reason = promotion_reason(
                    merged_type, members, supporting_event_ids, event_by_id
                )

                if reason is None:
                    kept_candidates.append(
                        KeptCandidate(
                            project_id=proj_id,
                            statement=str(merged["statement"]),
                            member_ids=member_ids,
                            reason="not_enough_evidence",
                        )
                    )
                    continue

                semantic_rules.append(
                    SemanticRule(
                        rule_id=f"rule_{rule_index:03d}",
                        project_id=proj_id,
                        kind=SEMANTIC_KIND_BY_TYPE.get(
                            merged_type, "project_rule"
                        ),
                        rule=str(merged["statement"]),
                        promotion_reason=reason,
                        supporting_event_ids=supporting_event_ids,
                        supporting_sessions=supporting_sessions,
                        derived_from=[
                            {
                                "session_id": sid,
                                "summary": consolidated_by_session.get(sid, {}).get(
                                    "summary", ""
                                ),
                            }
                            for sid in supporting_sessions
                        ],
                    )
                )
                rule_index += 1

        # 写入产物
        write_jsonl(
            self._paths.semantic_rules_path,
            [rule.to_dict() for rule in semantic_rules],
        )
        write_jsonl(
            self._paths.kept_candidates_path,
            [kept.to_dict() for kept in kept_candidates],
        )

        # 晋升报告
        report = {
            "semantic_count": len(semantic_rules),
            "kept_count": len(kept_candidates),
            "rules": [
                {
                    "rule_id": rule.rule_id,
                    "project_id": rule.project_id,
                    "kind": rule.kind,
                    "reason": rule.promotion_reason,
                    "rule": rule.rule,
                }
                for rule in semantic_rules
            ],
        }
        write_json(self._paths.promotion_report_path, report)

        return semantic_rules, kept_candidates

    # ------------------------------------------------------------
    # 阶段 4: 构建 working memory
    # ------------------------------------------------------------

    def build_working_memory(
        self,
        task: str,
        project_id: str,
        *,
        top_k: int = 2,
        keywords: list[str] | None = None,
    ) -> TaskBrief:
        """构建 working memory（task_brief）。

        读取 semantic_rules.jsonl 和 consolidated_sessions.jsonl，
        按任务挑选稳定规则与最相关片段，写入 task_brief.json。

        与 scripts/05 的逻辑一致：
        - stable_rules: 取该项目的所有已晋升规则
        - selected_episodes: 按任务文本打分排序，取 top_k
        - source_files: 记录源文件相对路径

        打分策略：
        - 提供 keywords 时用 score_by_keywords（场景关键词）
        - 不提供 keywords 时用 score_by_overlap（通用词重叠）

        Args:
            task: 当前任务描述。
            project_id: 项目标识。
            top_k: 选中片段数量（默认 2）。
            keywords: 可选场景关键词列表。

        Returns:
            TaskBrief 对象。

        Raises:
            FileNotFoundError: semantic_rules.jsonl 或 consolidated_sessions.jsonl 不存在时。
        """
        if not self._paths.semantic_rules_path.is_file():
            raise FileNotFoundError(
                f"semantic_rules.jsonl 不存在，请先调用 promote_semantic: "
                f"{self._paths.semantic_rules_path}"
            )
        if not self._paths.consolidated_sessions_path.is_file():
            raise FileNotFoundError(
                f"consolidated_sessions.jsonl 不存在，请先调用 consolidate: "
                f"{self._paths.consolidated_sessions_path}"
            )

        semantic_rows = read_jsonl(self._paths.semantic_rules_path)
        consolidated_rows = read_jsonl(self._paths.consolidated_sessions_path)

        # 筛选当前项目的规则
        semantic_for_task = [
            row for row in semantic_rows if row["project_id"] == project_id
        ]
        consolidated_for_task = [
            row for row in consolidated_rows if row["project_id"] == project_id
        ]

        # 打分排序选片段
        if keywords is not None:
            ranked = sorted(
                consolidated_for_task,
                key=lambda r: score_by_keywords(r["summary"], task, keywords),
                reverse=True,
            )
        else:
            ranked = sorted(
                consolidated_for_task,
                key=lambda r: score_by_overlap(r["summary"], task),
                reverse=True,
            )

        # 构造 source_files（相对路径，与 scripts/ 一致）
        memory_parent = self._paths.memory_dir.parent
        source_files = [
            str(self._paths.semantic_rules_path.relative_to(memory_parent)),
            str(self._paths.consolidated_sessions_path.relative_to(memory_parent)),
        ]

        task_brief = TaskBrief(
            task=task,
            project_id=project_id,
            stable_rules=[
                {
                    "rule_id": row["rule_id"],
                    "kind": row["kind"],
                    "rule": row["rule"],
                    "promotion_reason": row["promotion_reason"],
                }
                for row in semantic_for_task
            ],
            selected_episodes=[
                {"session_id": row["session_id"], "summary": row["summary"]}
                for row in ranked[:top_k]
            ],
            source_files=source_files,
        )

        write_json(self._paths.task_brief_path, task_brief.to_dict())
        return task_brief

    # ------------------------------------------------------------
    # 一键跑通四层
    # ------------------------------------------------------------

    async def run_full_pipeline(
        self,
        events: list[dict[str, Any]],
        task: str,
        project_id: str,
        *,
        top_k: int = 2,
        keywords: list[str] | None = None,
        clean_dir: bool = False,
    ) -> PipelineResult:
        """一键跑通四层整理。

        串联 collect_raw → consolidate → promote_semantic → build_working_memory。
        与 scripts/08 的 build_file_memory 对应。

        Args:
            events: 原始事件列表。
            task: 当前任务描述。
            project_id: 项目标识。
            top_k: 选中片段数量。
            keywords: 可选场景关键词。
            clean_dir: 是否清空 memory_dir 后再运行（与 scripts/08 的 rmtree 一致）。

        Returns:
            PipelineResult，含各阶段统计与产物路径。
        """
        import shutil

        if clean_dir and self._paths.memory_dir.exists():
            shutil.rmtree(self._paths.memory_dir)

        self._paths.ensure_dirs()

        # 阶段 1
        raw_events = self.collect_raw(events)

        # 阶段 2
        consolidated, candidates = await self.consolidate()

        # 阶段 3
        semantic_rules, kept = await self.promote_semantic()

        # 阶段 4
        task_brief = self.build_working_memory(
            task, project_id, top_k=top_k, keywords=keywords
        )

        return PipelineResult(
            raw_count=len(raw_events),
            consolidated_count=len(consolidated),
            candidate_count=len(candidates),
            semantic_count=len(semantic_rules),
            kept_count=len(kept),
            task_brief=task_brief,
            paths={
                "raw": self._paths.raw_events_path,
                "consolidated": self._paths.consolidated_sessions_path,
                "candidates": self._paths.candidate_memories_path,
                "event_index": self._paths.event_index_path,
                "semantic": self._paths.semantic_rules_path,
                "kept": self._paths.kept_candidates_path,
                "promotion_report": self._paths.promotion_report_path,
                "task_brief": self._paths.task_brief_path,
            },
        )

    # ------------------------------------------------------------
    # 读取方法（供适配层使用）
    # ------------------------------------------------------------

    def load_task_brief(self) -> TaskBrief | None:
        """读取已存在的 task_brief。

        Returns:
            TaskBrief 对象，文件不存在时返回 None。
        """
        if not self._paths.task_brief_path.is_file():
            return None
        return TaskBrief.from_dict(read_json(self._paths.task_brief_path))

    def load_semantic_rules(self) -> list[SemanticRule]:
        """读取已存在的语义规则。

        Returns:
            SemanticRule 列表，文件不存在时返回空列表。
        """
        if not self._paths.semantic_rules_path.is_file():
            return []
        return [
            SemanticRule.from_dict(row)
            for row in read_jsonl(self._paths.semantic_rules_path)
        ]

    def load_consolidated_sessions(self) -> list[ConsolidatedSession]:
        """读取已整理的会话摘要。

        Returns:
            ConsolidatedSession 列表，文件不存在时返回空列表。
        """
        if not self._paths.consolidated_sessions_path.is_file():
            return []
        return [
            ConsolidatedSession.from_dict(row)
            for row in read_jsonl(self._paths.consolidated_sessions_path)
        ]
