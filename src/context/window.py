"""上下文窗口管理：消息历史裁剪与关键信息保留。

对应 spec 的"任务感知上下文"Requirement 与概念导论 T3：
- 进入模型窗口的信息由当前任务和观察决定，而不是把全部历史堆回去
- 关键信息（系统决策、工具失败、用户最终交代）通过 pin 机制保留
- 非关键消息按字符预算裁剪，优先保留最近若干步

设计依据：
- 上下文窗口不等于任务状态：本模块只管"进入模型窗口的消息序列"，
  任务状态（计划、进度、决策、证据）由 Session/Progress 模块持久化
- 能用确定性机制表达的约束不写成自然语言：裁剪策略由代码执行，
  不依赖模型自觉遵守"请简短"

4.1 智能 Compaction 扩展：
- 支持 token 预算模式（token_budget + token_estimator），更贴近模型真实成本
- 消息按 category 差异化压缩优先级：
  file_content（文件内容）最早被丢弃 -> tool_result -> default -> reasoning 最后丢弃
- pinned 消息永不丢弃，无论 category
- token_budget 为 None 时回退到 char_budget 模式，保持向后兼容
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Message:
    """消息条目。

    用于 ContextWindow 的内部存储，build() 时转为模型可消费的消息 dict。

    属性说明：
    - role: 消息角色，user / assistant / tool
    - content: 消息内容
    - is_pinned: 是否为关键信息，pinned 消息在裁剪时始终保留
    - meta: 附加元数据（如工具名、调用 ID），不进入模型窗口，仅用于调试
    - category: 消息类别，决定压缩优先级。取值：
        file_content（文件内容，最先丢弃）/ tool_result（工具结果）/
        reasoning（模型推理，最后丢弃）/ default（默认，中等优先级）
    - tool_calls: assistant 消息携带的 native tool_call 列表，格式：
        [{"name": "file_write", "arguments": {...}}]。
        非 None 时 build() 输出标准 OpenAI tool_calls 字段，
        让模型能用训练先验正确理解对话结构。None 时输出纯 content。
    - tool_call_id: tool 消息关联的 tool_call ID，用于 OpenAI 标准对话结构。
        assistant(tool_call) → tool(result, tool_call_id) → assistant(next)。
        非 None 时 build() 输出 tool_call_id 字段。
    """

    role: str
    content: str
    is_pinned: bool = False
    meta: dict[str, Any] = field(default_factory=dict)
    category: str = "default"
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None


class ContextWindow:
    """上下文窗口管理器。

    收集消息历史，按预算裁剪，输出最终进入模型窗口的消息序列。
    裁剪策略（4.1 智能 Compaction）：
    1. pinned 消息始终保留（按时间顺序），无论 category
    2. 剩余预算按 category 优先级填充未 pinned 消息：
       reasoning（最高）-> default -> tool_result -> file_content（最低）
    3. 同 category 内按"最近优先"填充
    4. 若单条未 pinned 消息超过剩余预算，跳过该条（不截断）
    5. 至少保留最近一条消息，保证模型能看到最新观察

    预算模式：
    - token_budget 模式：用 token_estimator 估算每条消息的 token 数，
      更贴近模型真实成本（推荐）
    - char_budget 模式（默认）：用 len(content) 计数，向后兼容

    设计原则：
    - 裁剪逻辑由代码执行，不依赖模型自觉
    - 不在内部做语义判断（哪些值得保留），语义判断由调用方通过 pin 表达
    """

    # category 压缩优先级：数值越大越晚被丢弃（越先被选中填充预算）
    # file_content 最先丢弃（文件内容可重新读取），reasoning 最后丢弃（模型推理最珍贵）
    CATEGORY_PRIORITY: dict[str, int] = {
        "file_content": 0,  # 文件内容最早压缩
        "tool_result": 1,   # 工具结果次之
        "default": 2,       # 默认
        "reasoning": 3,     # 模型推理保持完整最久
    }

    def __init__(
        self,
        char_budget: int = 8000,
        *,
        token_budget: int | None = None,
        token_estimator: Callable[[str], int] | None = None,
    ) -> None:
        """初始化窗口管理器。

        Args:
            char_budget: 消息内容总字符预算。pinned 消息也计入此预算；
                若 pinned 消息已超预算，仍全部保留（pinned 优先级最高）。
                当 token_budget 非 None 时，char_budget 不生效（仅用于属性查询）。
            token_budget: 可选的 token 预算。非 None 时启用 token 预算模式，
                用 token_estimator 估算每条消息的 token 数。None 时使用 char_budget 模式。
            token_estimator: 自定义 token 估算器。None 时使用默认估算器
                （约 4 字符/token，即 len(text) // 4）。仅在 token_budget 非 None 时生效。
        """
        if char_budget <= 0:
            raise ValueError("char_budget 必须为正数")
        if token_budget is not None and token_budget <= 0:
            raise ValueError("token_budget 必须为正数")
        self._messages: list[Message] = []
        self._char_budget = char_budget
        self._token_budget = token_budget
        self._token_estimator = token_estimator or self._default_token_estimator

    @staticmethod
    def _default_token_estimator(text: str) -> int:
        """默认 token 估算器：约 4 字符/token。

        Args:
            text: 待估算文本。

        Returns:
            估算的 token 数（至少为 0）。
        """
        return len(text) // 4

    # ------------------------------------------------------------
    # 添加消息
    # ------------------------------------------------------------

    def add_user(
        self, content: str, *, category: str = "default"
    ) -> "ContextWindow":
        """添加一条 user 消息。

        Args:
            content: 消息内容。
            category: 消息类别，决定压缩优先级。默认 "default"。

        Returns:
            self，支持链式调用。
        """
        self._messages.append(
            Message(role="user", content=content, category=category)
        )
        return self

    def add_assistant(
        self,
        content: str,
        *,
        category: str = "default",
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> "ContextWindow":
        """添加一条 assistant 消息。

        当携带 tool_calls 时，build() 输出标准 OpenAI 格式：
        {"role": "assistant", "content": "", "tool_calls": [...]}
        让模型能用训练先验正确理解对话结构，避免被自定义文本格式诱导复制。

        Args:
            content: 消息内容。携带 tool_calls 时可为空串。
            category: 消息类别，决定压缩优先级。默认 "default"。
            tool_calls: native tool_call 列表，格式：
                [{"name": "file_write", "arguments": {...}}]。
                非 None 时输出标准 tool_calls 字段。

        Returns:
            self，支持链式调用。
        """
        self._messages.append(
            Message(
                role="assistant",
                content=content,
                category=category,
                tool_calls=tool_calls,
            )
        )
        return self

    def add_tool(
        self,
        content: str,
        meta: dict[str, Any] | None = None,
        *,
        category: str = "default",
        tool_call_id: str | None = None,
    ) -> "ContextWindow":
        """添加一条 tool 消息（工具调用结果）。

        当携带 tool_call_id 时，build() 输出标准 OpenAI 格式：
        {"role": "tool", "content": "...", "tool_call_id": "..."}
        让模型能用训练先验正确理解工具结果与调用的关联。

        Args:
            content: 工具结果文本。
            meta: 附加元数据（如工具名），不进入模型窗口。
            category: 消息类别，决定压缩优先级。默认 "default"。
            tool_call_id: 关联的 tool_call ID，用于 OpenAI 标准对话结构。

        Returns:
            self，支持链式调用。
        """
        self._messages.append(
            Message(
                role="tool",
                content=content,
                meta=dict(meta or {}),
                category=category,
                tool_call_id=tool_call_id,
            )
        )
        return self

    def add_message(self, message: Message) -> "ContextWindow":
        """添加一条已构造的 Message。

        用于需要预设 is_pinned 的场景。

        Args:
            message: 消息对象。

        Returns:
            self，支持链式调用。
        """
        self._messages.append(message)
        return self

    # ------------------------------------------------------------
    # 标记关键信息
    # ------------------------------------------------------------

    def pin_last(self) -> "ContextWindow":
        """将最后一条消息标记为关键信息（pinned）。

        典型用途：用户最终交代、关键决策、工具失败原因等。

        Returns:
            self，支持链式调用。
        """
        if self._messages:
            self._messages[-1].is_pinned = True
        return self

    def pin_by_index(self, index: int) -> "ContextWindow":
        """按索引标记某条消息为关键信息。

        Args:
            index: 消息索引（支持负索引）。

        Returns:
            self，支持链式调用。
        """
        if self._messages:
            self._messages[index].is_pinned = True
        return self

    # ------------------------------------------------------------
    # 构建消息序列
    # ------------------------------------------------------------

    def build(self) -> list[dict[str, str]]:
        """构建最终进入模型窗口的消息序列。

        裁剪策略（4.1 智能 Compaction）：
        1. pinned 消息按时间顺序始终保留（无论 category）
        2. 剩余预算按 category 优先级填充未 pinned 消息：
           reasoning（最高）-> default -> tool_result -> file_content（最低）
        3. 同 category 内按"最近优先"填充
        4. 若单条未 pinned 消息超过剩余预算，跳过该条（不截断）
        5. 至少保留最近一条未 pinned 消息（即使超预算），保证模型能看到最新观察

        当所有消息 category 均为 "default" 时，退化为"最近优先"裁剪，
        与旧版行为完全一致（向后兼容）。

        Returns:
            消息 dict 列表，每项形如 {"role": "user", "content": "..."}。
            列表按时间顺序排列，被裁剪的消息不出现。
        """
        if not self._messages:
            return []

        pinned = [msg for msg in self._messages if msg.is_pinned]
        unpinned = [msg for msg in self._messages if not msg.is_pinned]

        # pinned 消息始终保留，先计入已用预算
        used = sum(self._measure(msg.content) for msg in pinned)
        budget = self._get_budget()
        remaining = budget - used

        # 给每条 unpinned 消息打上原始索引，便于排序与去重（用 id 避免相等比较歧义）
        indexed_unpinned: list[tuple[int, Message]] = [
            (i, msg) for i, msg in enumerate(self._messages) if not msg.is_pinned
        ]

        # 按 (category 优先级降序, 原始索引降序) 排序：
        # 优先级数值越大越先被选中（越晚被丢弃），同优先级内最近（索引大）的先选
        def sort_key(item: tuple[int, Message]) -> tuple[int, int]:
            idx, msg = item
            priority = self.CATEGORY_PRIORITY.get(msg.category, 2)
            return (-priority, -idx)

        ordered_unpinned = sorted(indexed_unpinned, key=sort_key)

        selected_unpinned: list[Message] = []
        for _, msg in ordered_unpinned:
            size = self._measure(msg.content)
            if size <= remaining:
                selected_unpinned.append(msg)
                remaining -= size
            # 超预算的消息跳过，不截断

        # 至少保留最近一条未 pinned 消息（如果存在且尚未选中）
        # 用 id 比较避免 dataclass __eq__ 在内容相同时误判
        if unpinned:
            latest = unpinned[-1]
            if not any(id(m) == id(latest) for m in selected_unpinned):
                selected_unpinned.append(latest)

        # 按原始时间顺序合并并输出
        selected_ids = set(id(msg) for msg in pinned) | set(
            id(msg) for msg in selected_unpinned
        )
        ordered = [msg for msg in self._messages if id(msg) in selected_ids]
        # 修复裁剪导致的 tool_calls 配对断裂：
        # 裁剪可能保留 assistant(tool_calls) 但丢弃对应的 tool 结果，
        # 或反过来。OpenAI API 要求 assistant(tool_calls) 后必须紧跟
        # 对应 tool_call_id 的 tool 消息，否则报错。
        ordered = self._repair_tool_call_pairing(ordered)
        return [self._message_to_dict(msg) for msg in ordered]

    @staticmethod
    def _repair_tool_call_pairing(
        messages: list[Message],
    ) -> list[Message]:
        """修复裁剪导致的 tool_calls 配对断裂。

        OpenAI API 要求：assistant 消息带 tool_calls 时，后面必须紧跟
        对应每个 tool_call_id 的 tool 消息。裁剪可能破坏这一配对：
        - assistant(default, 优先级高) 保留，但 tool(tool_result, 优先级低) 被裁剪
        - 或反过来

        修复策略：
        1. 收集所有保留消息中的 assistant tool_call_id 和 tool tool_call_id
        2. 移除孤立的 tool 消息（没有对应 assistant tool_call 的）
        3. 对 assistant 消息：移除没有对应 tool 结果的 tool_call 项
           - 如果所有 tool_calls 都被移除，把 tool_calls 设为 None，
             content 设为简洁文本（避免 content 和 tool_calls 同时为空）

        Args:
            messages: 裁剪后按时间顺序排列的消息列表。

        Returns:
            修复配对后的消息列表（可能比输入短，或某些消息 tool_calls 被清除）。
        """
        # 收集所有保留的 tool 消息的 tool_call_id
        tool_result_ids: set[str] = set()
        for msg in messages:
            if msg.role == "tool" and msg.tool_call_id is not None:
                tool_result_ids.add(msg.tool_call_id)

        # 收集所有 assistant tool_calls 的 id
        assistant_call_ids: set[str] = set()
        for msg in messages:
            if msg.role == "assistant" and msg.tool_calls is not None:
                for tc in msg.tool_calls:
                    tc_id = tc.get("id")
                    if tc_id is not None:
                        assistant_call_ids.add(tc_id)

        result: list[Message] = []
        for msg in messages:
            if msg.role == "tool" and msg.tool_call_id is not None:
                # 移除孤立的 tool 消息（没有对应 assistant tool_call）
                if msg.tool_call_id not in assistant_call_ids:
                    continue
                result.append(msg)
            elif msg.role == "assistant" and msg.tool_calls is not None:
                # 过滤掉没有对应 tool 结果的 tool_call 项
                kept_calls = [
                    tc
                    for tc in msg.tool_calls
                    if tc.get("id") in tool_result_ids
                ]
                if not kept_calls:
                    # 所有 tool_calls 都没有对应 tool 结果：
                    # 把 tool_calls 设为 None，content 设为简洁文本
                    # 避免 content 和 tool_calls 同时为空导致 API 报错
                    result.append(
                        Message(
                            role="assistant",
                            content=msg.content or "(已调用工具)",
                            is_pinned=msg.is_pinned,
                            meta=msg.meta,
                            category=msg.category,
                            tool_calls=None,
                            tool_call_id=None,
                        )
                    )
                elif len(kept_calls) < len(msg.tool_calls):
                    # 部分 tool_calls 保留
                    result.append(
                        Message(
                            role="assistant",
                            content=msg.content,
                            is_pinned=msg.is_pinned,
                            meta=msg.meta,
                            category=msg.category,
                            tool_calls=kept_calls,
                            tool_call_id=None,
                        )
                    )
                else:
                    result.append(msg)
            else:
                result.append(msg)
        return result

    @staticmethod
    def _message_to_dict(msg: Message) -> dict[str, Any]:
        """把 Message 转为模型可消费的消息 dict。

        输出标准 OpenAI 格式：
        - assistant + tool_calls: {"role":"assistant","content":"","tool_calls":[...]}
        - tool + tool_call_id: {"role":"tool","content":"...","tool_call_id":"..."}
        - 其他: {"role":"...","content":"..."}

        Args:
            msg: 消息对象。

        Returns:
            消息 dict。
        """
        result: dict[str, Any] = {"role": msg.role, "content": msg.content}
        if msg.tool_calls is not None:
            # 输出标准 OpenAI tool_calls 格式
            result["tool_calls"] = [
                {
                    "id": tc.get("id", f"call_{i}"),
                    "type": "function",
                    "function": {
                        "name": tc.get("name", ""),
                        "arguments": json.dumps(tc.get("arguments", {}), ensure_ascii=False),
                    },
                }
                for i, tc in enumerate(msg.tool_calls)
            ]
        if msg.tool_call_id is not None:
            result["tool_call_id"] = msg.tool_call_id
        return result

    def _measure(self, content: str) -> int:
        """测量消息内容的预算单位。

        token_budget 模式下用 token_estimator 估算 token 数；
        否则用 len(content) 字符计数（向后兼容）。

        Args:
            content: 消息内容。

        Returns:
            预算单位数（token 数或字符数）。
        """
        if self._token_budget is not None:
            return self._token_estimator(content)
        return len(content)

    def _get_budget(self) -> int:
        """获取当前生效的预算上限。

        token_budget 非 None 时返回 token 预算，否则返回 char_budget。

        Returns:
            预算上限。
        """
        if self._token_budget is not None:
            return self._token_budget
        return self._char_budget

    # ------------------------------------------------------------
    # 状态查询
    # ------------------------------------------------------------

    def __len__(self) -> int:
        """返回已添加的消息总数（含被裁剪的）。"""
        return len(self._messages)

    @property
    def char_budget(self) -> int:
        """返回当前字符预算。"""
        return self._char_budget

    @property
    def token_budget(self) -> int | None:
        """返回 token 预算（None 表示使用 char_budget 模式）。"""
        return self._token_budget

    @property
    def pinned_count(self) -> int:
        """返回 pinned 消息数量。"""
        return sum(1 for msg in self._messages if msg.is_pinned)

    # ------------------------------------------------------------
    # 序列化（4.2 对话持久化与恢复）
    # ------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict，用于 checkpoint 持久化。

        保留所有消息的 role/content/is_pinned/meta/category 字段，
        以及 char_budget/token_budget 预算配置。

        Returns:
            可 JSON 序列化的 dict。
        """
        return {
            "char_budget": self._char_budget,
            "token_budget": self._token_budget,
            "messages": [
                {
                    "role": msg.role,
                    "content": msg.content,
                    "is_pinned": msg.is_pinned,
                    "meta": dict(msg.meta),
                    "category": msg.category,
                    "tool_calls": msg.tool_calls,
                    "tool_call_id": msg.tool_call_id,
                }
                for msg in self._messages
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ContextWindow":
        """从 dict 反序列化，用于 checkpoint 恢复。

        向后兼容：缺少 category 的旧消息默认为 "default"。

        Args:
            data: to_dict 产出的 dict（或兼容格式）。

        Returns:
            恢复的 ContextWindow 对象。
        """
        window = cls(
            char_budget=int(data.get("char_budget", 8000)),
            token_budget=data.get("token_budget"),
        )
        for msg_data in data.get("messages", []):
            window.add_message(
                Message(
                    role=str(msg_data["role"]),
                    content=str(msg_data["content"]),
                    is_pinned=bool(msg_data.get("is_pinned", False)),
                    meta=dict(msg_data.get("meta") or {}),
                    category=str(msg_data.get("category", "default")),
                    tool_calls=msg_data.get("tool_calls"),
                    tool_call_id=msg_data.get("tool_call_id"),
                )
            )
        return window

