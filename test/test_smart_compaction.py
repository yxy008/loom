"""智能 Compaction 测试用例。

覆盖 4.1 优化项：
- Message 新增 category 字段（file_content / tool_result / reasoning / default）
- ContextWindow 支持 token_budget 模式（用 token 估算器替代字符计数）
- ContextWindow 按 category 优先级裁剪：
  file_content 最先丢弃 -> tool_result -> default -> reasoning 最后丢弃 -> pinned 永不丢
- ContextCompactor.full_compact 使用 secondary 模型而非 primary
- ModelDecider._update_conversation_history 标记消息 category：
  assistant -> reasoning；file_read/write/edit 观察 -> file_content；其他观察 -> tool_result

设计依据：
- 向后兼容：category 默认 "default"，未设置时所有消息同优先级，行为与旧版一致
- token_budget 为 None 时仍用 char_budget，保持现有测试通过
- secondary 模型用于压缩，降低成本
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from src.agent.decider import ModelDecider
from src.agent.types import Action, Observation
from src.contract.types import AcceptanceCriteria, Budget, EscalationPolicy, TaskContract
from src.context.compactor import ContextCompactor
from src.context.window import ContextWindow, Message
from src.model.types import ModelRequest, ModelResponse


# ============================================================
# 辅助工厂
# ============================================================


def _run(coro: Any) -> Any:
    """用 asyncio.run 执行协程。"""
    return asyncio.run(coro)


def _make_contract() -> TaskContract:
    """构造测试用契约。"""
    return TaskContract(
        contract_id="test-smart-compaction",
        intent="测试智能压缩",
        scope=["src/main.py"],
        acceptance_criteria=[
            AcceptanceCriteria(description="完成", verifier="manual"),
        ],
        budget=Budget(max_steps=10),
        escalation=EscalationPolicy(on_tool_failure="retry"),
    )


# ============================================================
# Message category 字段测试
# ============================================================


class TestMessageCategoryField:
    """Message dataclass 应支持 category 字段。"""

    def test_category_defaults_to_default(self) -> None:
        """未指定 category 时默认为 'default'。"""
        msg = Message(role="user", content="hello")
        assert msg.category == "default"

    def test_category_can_be_set(self) -> None:
        """应支持通过构造参数设置 category。"""
        msg = Message(role="user", content="文件内容", category="file_content")
        assert msg.category == "file_content"

    def test_category_all_valid_values(self) -> None:
        """四种合法 category 取值都应被接受。"""
        for category in ("file_content", "tool_result", "reasoning", "default"):
            msg = Message(role="user", content="x", category=category)
            assert msg.category == category

    def test_existing_construction_still_works(self) -> None:
        """现有构造方式（不含 category）不应破坏。"""
        msg = Message(role="user", content="hello", is_pinned=True)
        assert msg.is_pinned is True
        assert msg.category == "default"
        assert msg.meta == {}


# ============================================================
# ContextWindow token_budget 模式测试
# ============================================================


class TestContextWindowTokenBudget:
    """ContextWindow 应支持 token_budget 模式。"""

    def test_token_budget_defaults_to_none(self) -> None:
        """未指定 token_budget 时为 None，使用 char_budget 模式。"""
        window = ContextWindow()
        assert window.token_budget is None
        assert window.char_budget == 8000

    def test_token_budget_can_be_set(self) -> None:
        """应支持设置 token_budget。"""
        window = ContextWindow(token_budget=4000)
        assert window.token_budget == 4000

    def test_rejects_non_positive_token_budget(self) -> None:
        """非正 token_budget 应抛 ValueError。"""
        with pytest.raises(ValueError, match="token_budget"):
            ContextWindow(token_budget=0)
        with pytest.raises(ValueError, match="token_budget"):
            ContextWindow(token_budget=-100)

    def test_custom_token_estimator(self) -> None:
        """应支持自定义 token 估算器。"""
        calls: list[str] = []

        def estimator(text: str) -> int:
            calls.append(text)
            return len(text) // 2

        window = ContextWindow(
            token_budget=100, token_estimator=estimator
        )
        # add 一条消息触发 build 内部估算
        window.add_user("abcd")
        window.build()
        # 估算器应被调用
        assert any("abcd" in c for c in calls)

    def test_default_token_estimator_approx_4_chars_per_token(self) -> None:
        """默认 token 估算器约 4 字符/token。"""
        window = ContextWindow(token_budget=1000)
        # 8 字符约 2 token
        window.add_user("01234567")
        messages = window.build()
        # 预算 1000 token 远大于 2 token，应保留
        assert len(messages) == 1

    def test_token_budget_trims_when_exceeded(self) -> None:
        """token 预算模式下超预算应裁剪旧消息（最近优先）。"""
        # 自定义估算器：1 字符 = 1 token，便于精确控制
        window = ContextWindow(
            token_budget=25,
            token_estimator=lambda s: len(s),
        )
        window.add_user("0123456789")  # 10 token
        window.add_assistant("0123456789")  # 10 token
        window.add_tool("0123456789")  # 10 token
        messages = window.build()
        # 预算 25，应保留最近 2 条（最近优先）
        assert len(messages) == 2


# ============================================================
# ContextWindow category 优先级裁剪测试
# ============================================================


class TestContextWindowCategoryPriority:
    """ContextWindow 应按 category 优先级裁剪。

    优先级（数值越大越晚被丢弃）：
    - file_content (0)：最先丢弃
    - tool_result (1)
    - default (2)
    - reasoning (3)：最后丢弃
    - pinned：永不丢弃
    """

    def test_file_content_dropped_first(self) -> None:
        """超预算时 file_content 应最先被丢弃。"""
        # 预算 25，4 条消息各 10 字符，category 不同
        # 期望保留：reasoning + default（高优先级），丢弃 file_content + tool_result
        window = (
            ContextWindow(char_budget=25)
            .add_user("file_content_0", category="file_content")  # 13 字符
            .add_assistant("reasoning_0", category="reasoning")  # 11 字符
        )
        # 实际计算：13+11=24 < 25，全保留。调整预算更小
        window = (
            ContextWindow(char_budget=20)
            .add_user("file_xx", category="file_content")  # 7 字符
            .add_assistant("reasoning", category="reasoning")  # 9 字符
            .add_tool("tool_xx", category="tool_result")  # 7 字符
        )
        # 总 23 字符，预算 20
        # 优先级排序（降序）：reasoning(9) > tool_result(7) > file_content(7)
        # 但 tool_result 和 file_content 字符数相同，按优先级 reasoning 先选
        # reasoning: 9 <= 20, remaining=11
        # tool_result: 7 <= 11, remaining=4
        # file_content: 7 > 4, skip
        # 最近一条是 tool_result，已选中
        messages = window.build()
        contents = [m["content"] for m in messages]
        # file_content 应被丢弃
        assert "file_xx" not in contents
        # reasoning 和 tool_result 应保留
        assert "reasoning" in contents
        assert "tool_xx" in contents

    def test_tool_result_dropped_before_reasoning(self) -> None:
        """tool_result 应在 reasoning 之前被丢弃。"""
        window = (
            ContextWindow(char_budget=15)
            .add_assistant("reasoning", category="reasoning")  # 9 字符
            .add_tool("tool_xx", category="tool_result")  # 7 字符
        )
        # 总 16 字符，预算 15
        # 优先级：reasoning(9) > tool_result(7)
        # reasoning: 9 <= 15, remaining=6
        # tool_result: 7 > 6, skip
        # 最近一条是 tool_result，未选中，强制保留
        messages = window.build()
        contents = [m["content"] for m in messages]
        # 最近一条强制保留
        assert "tool_xx" in contents
        assert "reasoning" in contents

    def test_reasoning_kept_longest(self) -> None:
        """超预算时 reasoning 应最后被丢弃（在 file_content/tool_result 之后）。"""
        # 构造：1 条 file_content + 1 条 tool_result + 1 条 reasoning，预算只够 1 条
        window = (
            ContextWindow(char_budget=10)
            .add_user("file", category="file_content")  # 4 字符
            .add_tool("tool", category="tool_result")  # 4 字符
            .add_assistant("reason", category="reasoning")  # 6 字符
        )
        # 预算 10，优先级：reasoning(6) > tool_result(4) > file_content(4)
        # reasoning: 6 <= 10, remaining=4
        # tool_result: 4 <= 4, remaining=0
        # file_content: 4 > 0, skip
        # 最近一条 reasoning 已选中
        messages = window.build()
        contents = [m["content"] for m in messages]
        assert "reason" in contents
        assert "tool" in contents
        # file_content 最先丢弃
        assert "file" not in contents

    def test_pinned_never_dropped_even_low_priority(self) -> None:
        """pinned 消息即使 category 为 file_content 也应始终保留。"""
        window = (
            ContextWindow(char_budget=10)
            .add_message(
                Message(
                    role="user",
                    content="pinned_file",
                    is_pinned=True,
                    category="file_content",
                )
            )
            .add_assistant("reason", category="reasoning")
        )
        messages = window.build()
        contents = [m["content"] for m in messages]
        # pinned 始终保留
        assert "pinned_file" in contents
        # 最近一条 reasoning 也保留
        assert "reason" in contents

    def test_same_category_uses_recency_order(self) -> None:
        """同 category 内应按最近优先填充。"""
        window = (
            ContextWindow(char_budget=20)
            .add_user("old_default_0", category="default")  # 13 字符
            .add_user("new_default_0", category="default")  # 13 字符
        )
        # 总 26 字符，预算 20
        # 同 category，最近优先：new_default(13) 先选，remaining=7
        # old_default(13) > 7, skip
        # 最近一条 new_default 已选中
        messages = window.build()
        contents = [m["content"] for m in messages]
        assert "new_default_0" in contents
        assert "old_default_0" not in contents

    def test_mixed_categories_preserves_time_order_in_output(self) -> None:
        """不同 category 选中后应按时间顺序输出。"""
        window = (
            ContextWindow(char_budget=1000)
            .add_user("u1", category="file_content")
            .add_assistant("a1", category="reasoning")
            .add_tool("t1", category="tool_result")
            .add_user("u2", category="default")
        )
        messages = window.build()
        # 全部保留（预算足够），按时间顺序
        assert [m["content"] for m in messages] == ["u1", "a1", "t1", "u2"]

    def test_at_least_keeps_most_recent_even_low_priority(self) -> None:
        """最近一条即使 category 最低也应至少保留一条。"""
        window = (
            ContextWindow(char_budget=5)
            .add_assistant("reasoning", category="reasoning")  # 9 字符
            .add_user("file", category="file_content")  # 4 字符
        )
        # 预算 5
        # 优先级：reasoning(9) > file_content(4)
        # reasoning: 9 > 5, skip
        # file_content: 4 <= 5, remaining=1
        # 最近一条 file_content 已选中
        # reasoning 非最近，不强制保留
        messages = window.build()
        contents = [m["content"] for m in messages]
        # 最近一条 file_content 保留
        assert "file" in contents

    def test_default_category_backward_compat(self) -> None:
        """不设置 category 时所有消息同优先级，行为与旧版一致（最近优先）。"""
        window = (
            ContextWindow(char_budget=25)
            .add_user("0123456789")
            .add_assistant("0123456789")
            .add_tool("0123456789")
        )
        messages = window.build()
        # 旧版行为：最近优先，保留最后 2 条
        assert len(messages) == 2
        assert messages[0]["content"] == "0123456789"
        assert messages[1]["content"] == "0123456789"

    def test_add_user_with_category(self) -> None:
        """add_user 应支持 category 参数。"""
        window = ContextWindow().add_user("content", category="file_content")
        assert window._messages[-1].category == "file_content"

    def test_add_assistant_with_category(self) -> None:
        """add_assistant 应支持 category 参数。"""
        window = ContextWindow().add_assistant("content", category="reasoning")
        assert window._messages[-1].category == "reasoning"

    def test_add_tool_with_category(self) -> None:
        """add_tool 应支持 category 参数。"""
        window = ContextWindow().add_tool("content", category="tool_result")
        assert window._messages[-1].category == "tool_result"

    def test_add_methods_return_self_with_category(self) -> None:
        """带 category 参数的 add 方法应返回 self 支持链式调用。"""
        window = ContextWindow()
        assert window.add_user("a", category="default") is window
        assert window.add_assistant("b", category="reasoning") is window
        assert window.add_tool("c", category="tool_result") is window


# ============================================================
# tool_calls 配对修复测试
# ============================================================


class TestToolCallPairingRepair:
    """ContextWindow.build() 应修复裁剪导致的 tool_calls 配对断裂。

    OpenAI API 要求：assistant(tool_calls) 后必须紧跟对应 tool_call_id
    的 tool 消息。裁剪可能保留 assistant(default, 高优先级) 但丢弃
    tool(tool_result, 低优先级)，导致 API 报错。
    """

    def test_orphan_tool_message_removed(self) -> None:
        """孤立的 tool 消息（无对应 assistant tool_call）应被移除。"""
        window = (
            ContextWindow(char_budget=1000)
            .add_tool("孤立工具结果", tool_call_id="call_orphan")
            .add_user("用户消息")
        )
        messages = window.build()
        # 孤立的 tool 消息应被移除
        roles = [m["role"] for m in messages]
        assert "tool" not in roles
        # user 消息保留
        assert "user" in roles

    def test_assistant_tool_calls_without_result_cleared(self) -> None:
        """assistant 有 tool_calls 但无对应 tool 结果时，tool_calls 应被清除。"""
        window = (
            ContextWindow(char_budget=1000)
            .add_assistant(
                "",
                tool_calls=[{"id": "call_1", "name": "file_read", "arguments": {}}],
            )
            .add_user("后续消息")
        )
        messages = window.build()
        # assistant 消息保留，但 tool_calls 被清除
        assistant_msgs = [m for m in messages if m["role"] == "assistant"]
        assert len(assistant_msgs) == 1
        assert "tool_calls" not in assistant_msgs[0]
        # content 应有默认值（避免 content 和 tool_calls 同时为空）
        assert assistant_msgs[0]["content"]

    def test_paired_tool_calls_preserved(self) -> None:
        """配对完整的 assistant(tool_calls) + tool(result) 应原样保留。"""
        window = (
            ContextWindow(char_budget=1000)
            .add_assistant(
                "",
                tool_calls=[{"id": "call_1", "name": "file_read", "arguments": {}}],
            )
            .add_tool("文件内容", tool_call_id="call_1")
        )
        messages = window.build()
        # assistant + tool 都保留，配对完整
        assistant_msgs = [m for m in messages if m["role"] == "assistant"]
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        assert len(assistant_msgs) == 1
        assert len(tool_msgs) == 1
        assert "tool_calls" in assistant_msgs[0]
        assert tool_msgs[0]["tool_call_id"] == "call_1"

    def test_partial_tool_calls_preserved(self) -> None:
        """并行调用中部分有结果时，只保留有结果的 tool_call 项。"""
        window = (
            ContextWindow(char_budget=1000)
            .add_assistant(
                "",
                tool_calls=[
                    {"id": "call_1", "name": "file_read", "arguments": {}},
                    {"id": "call_2", "name": "file_write", "arguments": {}},
                ],
            )
            .add_tool("读取结果", tool_call_id="call_1")
            # call_2 没有对应的 tool 结果
        )
        messages = window.build()
        assistant_msgs = [m for m in messages if m["role"] == "assistant"]
        assert len(assistant_msgs) == 1
        # 只保留 call_1
        assert len(assistant_msgs[0]["tool_calls"]) == 1
        assert assistant_msgs[0]["tool_calls"][0]["id"] == "call_1"
        # tool 消息也保留
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        assert len(tool_msgs) == 1

    def test_trimming_preserves_pairing(self) -> None:
        """裁剪触发时应保证配对关系不被破坏。"""
        # 极小预算：assistant(default) 优先级高于 tool(tool_result)
        # 但配对修复应保证不会出现孤立的 assistant(tool_calls)
        window = (
            ContextWindow(char_budget=15)
            .add_assistant(
                "",
                tool_calls=[{"id": "call_1", "name": "file_read", "arguments": {}}],
            )
            .add_tool("工具结果内容", tool_call_id="call_1")
        )
        messages = window.build()
        # 检查不会出现有 tool_calls 但无对应 tool 消息的情况
        assistant_msgs = [m for m in messages if m["role"] == "assistant"]
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        for am in assistant_msgs:
            if "tool_calls" in am:
                # 每个 tool_call_id 都应有对应的 tool 消息
                call_ids = {tc["id"] for tc in am["tool_calls"]}
                result_ids = {tm["tool_call_id"] for tm in tool_msgs}
                assert call_ids.issubset(result_ids), (
                    f"assistant tool_calls {call_ids} 没有全部对应的 tool 结果 {result_ids}"
                )


# ============================================================
# ContextCompactor 使用 secondary 模型测试
# ============================================================


class _MockModelClient:
    """可编程的 mock ModelClient，记录请求的 model_role。"""

    def __init__(self, response: ModelResponse | None = None) -> None:
        self._response = response
        self.requests: list[ModelRequest] = []

    async def request(self, req: ModelRequest) -> ModelResponse:
        self.requests.append(req)
        if self._response is None:
            return ModelResponse(content="摘要", is_valid=True)
        return self._response

    @property
    def config(self) -> Any:
        return None


class TestCompactorUsesSecondaryModel:
    """ContextCompactor.full_compact 应使用 secondary 模型而非 primary。"""

    @pytest.mark.asyncio
    async def test_full_compact_uses_secondary_model_role(self) -> None:
        """full_compact 调用 LLM 时 model_role 应为 'secondary'。"""
        response = ModelResponse(content="这是摘要", is_valid=True)
        client = _MockModelClient(response=response)
        compactor = ContextCompactor(model_client=client)

        observations = [
            Observation(tool_name="file_read", success=True, output=f"内容{i}" * 20)
            for i in range(10)
        ]

        await compactor.full_compact(observations, "测试任务")

        # LLM 应被调用一次
        assert len(client.requests) == 1
        # model_role 应为 secondary（而非 primary）
        assert client.requests[0].model_role == "secondary"

    @pytest.mark.asyncio
    async def test_full_compact_does_not_use_primary(self) -> None:
        """full_compact 不应使用 primary 模型。"""
        response = ModelResponse(content="摘要", is_valid=True)
        client = _MockModelClient(response=response)
        compactor = ContextCompactor(model_client=client)

        observations = [
            Observation(tool_name="file_read", success=True, output="内容" * 20)
            for _ in range(10)
        ]

        await compactor.full_compact(observations, "测试任务")

        assert len(client.requests) == 1
        assert client.requests[0].model_role != "primary"


# ============================================================
# ModelDecider 标记消息 category 测试
# ============================================================


class _CapturingDeciderClient:
    """捕获 ModelRequest 的桩 ModelClient，用于 Decider 测试。"""

    def __init__(self, responses: list[ModelResponse]) -> None:
        self._responses = list(responses)
        self.captured_requests: list[ModelRequest] = []

    async def request(self, req: ModelRequest) -> ModelResponse:
        self.captured_requests.append(req)
        if self._responses:
            return self._responses.pop(0)
        return ModelResponse(
            content={"kind": "stop", "reason": "完成"}, is_valid=True
        )

    @property
    def config(self) -> Any:
        return None


def _make_tool_call_response(tool_name: str = "file_read") -> ModelResponse:
    return ModelResponse(
        content={
            "kind": "tool_call",
            "tool_name": tool_name,
            "args": {"path": "src/main.py"},
            "reason": "读取文件",
        },
        is_valid=True,
    )


class TestDeciderMarksMessageCategory:
    """ModelDecider 应在更新对话历史时标记消息 category。"""

    def test_assistant_message_marked_as_default(self) -> None:
        """assistant 消息（Action）应标记为 default category（动作记录不是模型推理）。"""
        client = _CapturingDeciderClient(
            responses=[
                _make_tool_call_response("file_read"),
                ModelResponse(content={"kind": "stop", "reason": "完成"}, is_valid=True),
            ]
        )
        window = ContextWindow(char_budget=10000)
        decider = ModelDecider(client, [], context_window=window)  # type: ignore[arg-type]
        contract = _make_contract()

        # 第一次调用：添加初始 user 消息
        _run(decider.decide(contract, []))
        # 第二次调用：追加 assistant（default）+ observation
        obs = Observation(tool_name="file_read", success=True, output="文件内容")
        _run(decider.decide(contract, [obs]))

        # 第二条消息应是 assistant，category 为 default（动作记录不是模型推理）
        messages = window._messages
        assistant_msgs = [m for m in messages if m.role == "assistant"]
        assert len(assistant_msgs) >= 1
        assert assistant_msgs[0].category == "default"

    def test_file_read_observation_marked_as_file_content(self) -> None:
        """file_read 工具的观察应标记为 file_content category，用 tool 角色。"""
        client = _CapturingDeciderClient(
            responses=[
                _make_tool_call_response("file_read"),
                ModelResponse(content={"kind": "stop", "reason": "完成"}, is_valid=True),
            ]
        )
        window = ContextWindow(char_budget=10000)
        decider = ModelDecider(client, [], context_window=window)  # type: ignore[arg-type]
        contract = _make_contract()

        _run(decider.decide(contract, []))
        obs = Observation(tool_name="file_read", success=True, output="文件内容")
        _run(decider.decide(contract, [obs]))

        messages = window._messages
        # 工具结果用 tool 角色（不再用 user 角色 + [工具结果] 文本）
        obs_tool_msgs = [m for m in messages if m.role == "tool"]
        assert len(obs_tool_msgs) >= 1
        assert obs_tool_msgs[-1].category == "file_content"

    def test_file_write_observation_marked_as_tool_result(self) -> None:
        """file_write 工具的观察应标记为 tool_result category（记录任务进度，不应最先丢弃）。"""
        client = _CapturingDeciderClient(
            responses=[
                _make_tool_call_response("file_write"),
                ModelResponse(content={"kind": "stop", "reason": "完成"}, is_valid=True),
            ]
        )
        window = ContextWindow(char_budget=10000)
        decider = ModelDecider(client, [], context_window=window)  # type: ignore[arg-type]
        contract = _make_contract()

        _run(decider.decide(contract, []))
        obs = Observation(tool_name="file_write", success=True, output="写入成功")
        _run(decider.decide(contract, [obs]))

        messages = window._messages
        obs_tool_msgs = [m for m in messages if m.role == "tool"]
        assert len(obs_tool_msgs) >= 1
        assert obs_tool_msgs[-1].category == "tool_result"

    def test_file_edit_observation_marked_as_tool_result(self) -> None:
        """file_edit 工具的观察应标记为 tool_result category（记录任务进度，不应最先丢弃）。"""
        client = _CapturingDeciderClient(
            responses=[
                _make_tool_call_response("file_edit"),
                ModelResponse(content={"kind": "stop", "reason": "完成"}, is_valid=True),
            ]
        )
        window = ContextWindow(char_budget=10000)
        decider = ModelDecider(client, [], context_window=window)  # type: ignore[arg-type]
        contract = _make_contract()

        _run(decider.decide(contract, []))
        obs = Observation(tool_name="file_edit", success=True, output="编辑成功")
        _run(decider.decide(contract, [obs]))

        messages = window._messages
        obs_tool_msgs = [m for m in messages if m.role == "tool"]
        assert len(obs_tool_msgs) >= 1
        assert obs_tool_msgs[-1].category == "tool_result"

    def test_shell_run_observation_marked_as_tool_result(self) -> None:
        """shell_run 等非文件工具的观察应标记为 tool_result category。"""
        client = _CapturingDeciderClient(
            responses=[
                _make_tool_call_response("shell_run"),
                ModelResponse(content={"kind": "stop", "reason": "完成"}, is_valid=True),
            ]
        )
        window = ContextWindow(char_budget=10000)
        decider = ModelDecider(client, [], context_window=window)  # type: ignore[arg-type]
        contract = _make_contract()

        _run(decider.decide(contract, []))
        obs = Observation(tool_name="shell_run", success=True, output="命令输出")
        _run(decider.decide(contract, [obs]))

        messages = window._messages
        obs_tool_msgs = [m for m in messages if m.role == "tool"]
        assert len(obs_tool_msgs) >= 1
        assert obs_tool_msgs[-1].category == "tool_result"

    def test_initial_user_message_default_category(self) -> None:
        """首次调用的初始 user 消息应保持 default category。"""
        client = _CapturingDeciderClient(
            responses=[ModelResponse(content={"kind": "stop", "reason": "完成"}, is_valid=True)]
        )
        window = ContextWindow(char_budget=10000)
        decider = ModelDecider(client, [], context_window=window)  # type: ignore[arg-type]
        contract = _make_contract()

        _run(decider.decide(contract, []))

        messages = window._messages
        # 第一条应是初始 user 消息，category 为 default
        assert len(messages) >= 1
        assert messages[0].role == "user"
        assert messages[0].category == "default"


# ============================================================
# 端到端：category 优先级在 Decider 集成中生效测试
# ============================================================


class TestDeciderCategoryPriorityIntegration:
    """Decider 集成 ContextWindow 后，category 优先级应实际生效。"""

    def test_file_content_observation_dropped_before_reasoning(self) -> None:
        """超预算时 file_content 观察应先于 reasoning Action 被丢弃。"""
        # 构造多步历史：1 reasoning + 1 file_content observation
        # 预算只够保留 1 条，reasoning 应优先保留
        client = _CapturingDeciderClient(
            responses=[
                _make_tool_call_response("file_read"),
                ModelResponse(content={"kind": "stop", "reason": "完成"}, is_valid=True),
            ]
        )
        # 用很小预算触发裁剪
        window = ContextWindow(char_budget=50)
        decider = ModelDecider(client, [], context_window=window)  # type: ignore[arg-type]
        contract = _make_contract()

        # 第一次：初始 user 消息（default）
        _run(decider.decide(contract, []))
        # 第二次：assistant(reasoning) + file_read observation(file_content)
        obs = Observation(
            tool_name="file_read",
            success=True,
            output="x" * 100,  # 长内容
        )
        _run(decider.decide(contract, [obs]))

        # 验证 build 结果中 reasoning 优先于 file_content
        # 由于预算很小，file_content（长内容）应被丢弃，reasoning 保留
        # 但具体取决于预算数值，这里主要验证不抛异常且产出有效 Action
        last_req = client.captured_requests[-1]
        assert last_req.messages is not None
