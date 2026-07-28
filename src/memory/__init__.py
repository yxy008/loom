"""四层记忆系统模块。

对应 spec Task 10：集成四层记忆系统。

四层记忆理论（来自 Hermes 自进化长期记忆）：
- Working Memory: 当前任务的工作记忆（task_brief），按任务挑选稳定规则与相关片段
- Raw Episodic: 原始事件流（raw_events），原样记录对话与工具调用
- Consolidated Episodic: 整理后的会话摘要与候选记忆
- Semantic-Policy: 已晋升的稳定规则与策略

模块结构：
- types: 数据结构与 MemoryModelClient Protocol
- io_utils: JSONL 读写与路径管理
- model_client: AgentlyMemoryModelClient（默认模型实现）
- pipeline: 四层整理管线（raw → consolidated → semantic → working）
- heartbeat: 心跳整理器（增量触发、自适应间隔）
- adapter: 记忆适配层（供 Agent Loop 调用）

设计依据：
- 不破坏原有文件产物格式：字段名、顺序、格式与 scripts/ 保持一致
- 现有脚本保持可独立运行：本模块是正式实现，scripts/ 仍是参考
- 模型调用通过 Protocol 注入：测试时可注入 mock，不依赖真实 API
- 路径参数化：所有路径作为入参，不硬编码
"""

from src.memory.adapter import MemoryAdapter
from src.memory.heartbeat import HeartbeatReport, HeartbeatRunner, HeartbeatState
from src.memory.io_utils import MemoryPaths, read_jsonl, write_jsonl
from src.memory.model_client import AgentlyMemoryModelClient
from src.memory.pipeline import MemoryPipeline, PipelineResult
from src.memory.types import (
    CandidateMemory,
    ConsolidatedSession,
    HeartbeatStateData,
    KeptCandidate,
    MemoryEvent,
    MemoryLayer,
    MemoryModelClient,
    PromotionReason,
    RawEvent,
    SemanticKind,
    SemanticRule,
    TaskBrief,
)

__all__ = [
    "AgentlyMemoryModelClient",
    "CandidateMemory",
    "ConsolidatedSession",
    "HeartbeatReport",
    "HeartbeatRunner",
    "HeartbeatState",
    "HeartbeatStateData",
    "KeptCandidate",
    "MemoryAdapter",
    "MemoryEvent",
    "MemoryLayer",
    "MemoryModelClient",
    "MemoryPaths",
    "MemoryPipeline",
    "PipelineResult",
    "PromotionReason",
    "RawEvent",
    "SemanticKind",
    "SemanticRule",
    "TaskBrief",
    "read_jsonl",
    "write_jsonl",
]
