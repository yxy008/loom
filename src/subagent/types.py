"""子 Agent 数据结构与状态定义。

对应 spec SubTask 13.1：定义子 Agent 生命周期（创建、执行、回收、资源释放）。

子 Agent 生命周期状态：
- CREATED:   已创建，未启动（资源已分配，AgentLoop 已注入）
- RUNNING:   执行中（AgentLoop.run 已调用）
- COMPLETED: 正常完成（契约验收通过）
- FAILED:    执行失败（预算耗尽 / 工具失败 / 验收未通过）
- TERMINATED: 被外部终止（取消信号 / 超时 / 主调度器回收）

状态转移：
  CREATED -> RUNNING | TERMINATED
  RUNNING -> COMPLETED | FAILED | TERMINATED
  COMPLETED / FAILED / TERMINATED -> 终态

设计依据：
- T4 独立控制：子 Agent 终态由 AgentResult 决定，不由子 Agent 自述
- 错误不抛给上层：失败转为 FAILED 的 SubAgentResult，不抛异常
- 资源释放：终态后调用 release() 释放队列、文件句柄等资源
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class SubAgentStatus(Enum):
    """子 Agent 生命周期状态。"""

    CREATED = "created"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TERMINATED = "terminated"


# 终态集合：进入后不再转移
TERMINAL_SUBAGENT_STATES: frozenset[SubAgentStatus] = frozenset(
    {SubAgentStatus.COMPLETED, SubAgentStatus.FAILED, SubAgentStatus.TERMINATED}
)


# 合法状态转移表
SUBAGENT_TRANSITIONS: dict[SubAgentStatus, frozenset[SubAgentStatus]] = {
    SubAgentStatus.CREATED: frozenset({SubAgentStatus.RUNNING, SubAgentStatus.TERMINATED}),
    SubAgentStatus.RUNNING: frozenset(
        {SubAgentStatus.COMPLETED, SubAgentStatus.FAILED, SubAgentStatus.TERMINATED}
    ),
    SubAgentStatus.COMPLETED: frozenset(),
    SubAgentStatus.FAILED: frozenset(),
    SubAgentStatus.TERMINATED: frozenset(),
}


def can_subagent_transition(
    source: SubAgentStatus, target: SubAgentStatus
) -> bool:
    """判断子 Agent 状态转移是否合法。

    Args:
        source: 源状态。
        target: 目标状态。

    Returns:
        True 表示合法转移。
    """
    return target in SUBAGENT_TRANSITIONS.get(source, frozenset())


# ============================================================
# 消息类型（Agent 间通信）
# ============================================================


class MessageType(Enum):
    """Agent 间消息类型。"""

    REQUEST = "request"      # 请求（如调用工具、查询状态）
    RESPONSE = "response"    # 响应
    EVENT = "event"          # 事件通知（如进度更新）
    ERROR = "error"          # 错误上报


@dataclass
class Message:
    """Agent 间消息。

    每条消息携带会话身份（session_id）与运行实例标识（run_id），
    便于跨会话追踪与消息路由。

    属性说明：
    - message_id: 消息唯一标识
    - from_id: 发送方标识（session_id 或 subagent_id）
    - to_id: 接收方标识（"orchestrator" 表示主调度器）
    - session_id: 会话身份（贯穿整条调度链）
    - run_id: 运行实例标识（同一次调度的所有消息共享）
    - timestamp: 发送时间（ISO 格式）
    - message_type: 消息类型
    - payload: 消息载荷（结构化 dict）
    """

    message_id: str
    from_id: str
    to_id: str
    session_id: str
    run_id: str
    timestamp: str
    message_type: MessageType
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "message_id": self.message_id,
            "from_id": self.from_id,
            "to_id": self.to_id,
            "session_id": self.session_id,
            "run_id": self.run_id,
            "timestamp": self.timestamp,
            "message_type": self.message_type.value,
            "payload": dict(self.payload),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Message":
        """从 dict 构造。"""
        return cls(
            message_id=str(data["message_id"]),
            from_id=str(data["from_id"]),
            to_id=str(data["to_id"]),
            session_id=str(data["session_id"]),
            run_id=str(data["run_id"]),
            timestamp=str(data["timestamp"]),
            message_type=MessageType(str(data["message_type"])),
            payload=dict(data.get("payload") or {}),
        )


# ============================================================
# 子 Agent 执行结果
# ============================================================


@dataclass
class SubAgentResult:
    """子 Agent 执行结果。

    由 SubAgent.run() 产出，封装 AgentLoop 的 AgentResult，
    并补充子 Agent 元信息（feature_id、session_id 等）。

    对应 spec "完成由证据决定"：
    is_complete 由契约验收决定，不由子 Agent 自述。

    属性说明：
    - subagent_id: 子 Agent 唯一标识
    - session_id: 子 Agent 关联的会话 ID
    - contract_id: 子 Agent 执行的契约 ID
    - feature_id: 关联的功能项 ID（来自目标分解）
    - status: 终态（COMPLETED / FAILED / TERMINATED）
    - is_complete: 是否真正完成（契约验收通过）
    - evidence: 完成证据（来自验收标准）
    - failure_reason: 失败原因（FAILED / TERMINATED 时填写）
    - steps_taken: 执行步数
    - time_used: 执行耗时（秒）
    - trace: 执行轨迹
    """

    subagent_id: str
    session_id: str
    contract_id: str
    feature_id: str
    status: SubAgentStatus
    is_complete: bool = False
    evidence: str = ""
    failure_reason: str | None = None
    steps_taken: int = 0
    time_used: float = 0.0
    trace: list[dict[str, Any]] = field(default_factory=list)

    @property
    def is_terminal(self) -> bool:
        """是否为终态。"""
        return self.status in TERMINAL_SUBAGENT_STATES

    @property
    def succeeded(self) -> bool:
        """是否成功完成（COMPLETED 且 is_complete）。"""
        return self.status is SubAgentStatus.COMPLETED and self.is_complete

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict。"""
        return {
            "subagent_id": self.subagent_id,
            "session_id": self.session_id,
            "contract_id": self.contract_id,
            "feature_id": self.feature_id,
            "status": self.status.value,
            "is_complete": self.is_complete,
            "evidence": self.evidence,
            "failure_reason": self.failure_reason,
            "steps_taken": self.steps_taken,
            "time_used": self.time_used,
            "trace": list(self.trace),
        }
