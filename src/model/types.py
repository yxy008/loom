"""模型请求与响应的数据结构。

将开放式生成转成系统可消费的决策与数据，
使上层编排逻辑通过数据结构描述请求，而非直接操作 Agently 链式 API。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ModelRequest:
    """模型请求对象。

    封装 Agently 的 info / input / instruct / output 调用模式。
    上层逻辑填充此结构，由 ModelClient 转换为 Agently 链式调用。

    属性说明：
    - input: 用户输入或任务描述（messages 为空时作为单条 user 消息）
    - instructions: 模型行为指令列表（对应 Agently 的 instruct，
        也作为 system 消息注入各 provider）
    - info: 附加上下文信息（对应 Agently 的 info）
    - output_schema: 结构化输出 schema（对应 Agently 的 output）
    - tools: 可用工具定义列表（Function Calling）
    - model_role: 模型角色，primary 或 secondary（用于模型路由）
    - messages: 多轮对话历史。非空时 provider 直接使用此列表作为
        conversation（在 system 之后），忽略 input。空时回退到
        input 单条 user 消息（向后兼容）。每项形如
        {"role": "user"|"assistant"|"tool", "content": "..."}。
    """

    input: str
    instructions: list[str] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)
    model_role: str = "primary"
    messages: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ModelResponse:
    """模型响应对象。

    统一封装模型返回结果，包含内容、有效性标记和错误信息。
    上层逻辑通过 is_valid 判断是否成功，通过 content 获取结果。

    属性说明：
    - content: 模型返回结果（dict 或 str）
    - is_valid: 是否成功（结构校验通过）
    - error: 失败时的错误信息
    - raw: 原始结果（同 content，保留用于上层需要原始对象的场景）
    - usage: token 用量 dict，格式 {input_tokens, output_tokens, total_tokens}。
        Provider 不支持用量统计时为 None。ModelDecider 据此累加 tokens_used。
    """

    content: Any
    is_valid: bool = True
    error: str | None = None
    raw: Any = None
    usage: dict[str, Any] | None = None
