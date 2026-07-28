"""多轮对话历史测试用例。

覆盖 1.2 优化项：
- ModelRequest.messages 字段携带多轮对话历史
- 各 Provider 在 req.messages 非空时使用完整多轮历史（而非单条 input）
- ModelDecider 跨 decide() 调用维护对话历史：
  - 首次调用：添加初始用户消息（任务意图）
  - 后续调用：追加上一步 Action（assistant）+ 新 Observation（tool 结果）
- ContextWindow 管理历史长度，超预算时裁剪旧消息

设计依据：
- 文本式多轮：assistant 消息内容为 Action JSON，tool 结果用 user 角色传递
  （避免 OpenAI tool role 需要 tool_call_id 的限制），全 provider 通用
- ContextWindow 管理字符预算，pinned 消息始终保留
- 向后兼容：req.messages 为空时，provider 回退到 input 单条用户消息
"""

from __future__ import annotations

import asyncio
from typing import Any

from src.agent.decider import ModelDecider
from src.agent.types import Action, Observation
from src.config.settings import ModelConfig
from src.contract.types import AcceptanceCriteria, Budget, EscalationPolicy, TaskContract
from src.context.window import ContextWindow
from src.model.providers import (
    OpenAICompatibleProvider,
    OpenAIProvider,
)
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
        contract_id="test-multi-turn",
        intent="读取并修改 src/main.py",
        scope=["src/main.py"],
        acceptance_criteria=[
            AcceptanceCriteria(description="文件已修改", verifier="manual"),
        ],
        budget=Budget(max_steps=10),
        escalation=EscalationPolicy(on_tool_failure="retry"),
    )


def _make_action(tool_name: str = "file_read", reason: str = "读取文件") -> Action:
    """构造测试用 tool_call Action。"""
    return Action(
        kind="tool_call",
        tool_name=tool_name,
        args={"path": "src/main.py"},
        reason=reason,
    )


def _make_observation(tool_name: str = "file_read", output: str = "文件内容") -> Observation:
    """构造测试用 Observation。"""
    return Observation(
        tool_name=tool_name,
        success=True,
        output=output,
    )


class _CapturingModelClient:
    """捕获 ModelRequest 的桩 ModelClient，返回预设响应。

    记录每次 request() 调用收到的 ModelRequest，供测试断言。
    """

    def __init__(self, responses: list[ModelResponse]) -> None:
        """初始化。

        Args:
            responses: 按调用顺序返回的响应列表，每次 request 弹出第一个。
        """
        self._responses = list(responses)
        self.captured_requests: list[ModelRequest] = []

    async def request(self, req: ModelRequest) -> ModelResponse:
        self.captured_requests.append(req)
        if self._responses:
            return self._responses.pop(0)
        return ModelResponse(
            content={"kind": "stop", "reason": "默认完成"},
            is_valid=True,
        )

    @property
    def config(self) -> Any:
        return None


def _make_stop_response() -> ModelResponse:
    """构造 stop 响应。"""
    return ModelResponse(
        content={"kind": "stop", "reason": "完成"},
        is_valid=True,
    )


def _make_tool_call_response(tool_name: str = "file_read") -> ModelResponse:
    """构造 tool_call 响应。"""
    return ModelResponse(
        content={
            "kind": "tool_call",
            "tool_name": tool_name,
            "args": {"path": "src/main.py"},
            "reason": "读取文件",
        },
        is_valid=True,
    )


# ============================================================
# ModelRequest.messages 字段测试
# ============================================================


class TestModelRequestMessagesField:
    """ModelRequest 应支持 messages 字段，默认空列表保持向后兼容。"""

    def test_messages_field_defaults_to_empty(self) -> None:
        """未指定 messages 时默认为空列表。"""
        req = ModelRequest(input="测试")
        assert req.messages == []

    def test_messages_field_can_be_set(self) -> None:
        """messages 字段可被显式设置。"""
        messages = [
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "你好，有什么可以帮你？"},
        ]
        req = ModelRequest(input="继续", messages=messages)
        assert req.messages == messages

    def test_existing_construction_still_works(self) -> None:
        """现有构造方式（不含 messages）不应破坏。"""
        req = ModelRequest(input="测试", output_schema={"k": "str"})
        assert req.input == "测试"
        assert req.messages == []


# ============================================================
# Provider 使用 messages 测试
# ============================================================


class TestOpenAIProviderUsesMessages:
    """OpenAIProvider 在 req.messages 非空时使用完整多轮历史。"""

    def test_uses_messages_when_provided(self) -> None:
        """req.messages 非空时，_build_messages 应包含这些消息。"""
        messages = [
            {"role": "user", "content": "第一步"},
            {"role": "assistant", "content": '{"kind":"tool_call",...}'},
            {"role": "user", "content": "工具结果：ok"},
        ]
        req = ModelRequest(
            input="继续",
            instructions=["你是 Agent"],
            messages=messages,
        )
        result = OpenAIProvider._build_messages(req)
        # 应包含 system（来自 instructions）
        assert result[0]["role"] == "system"
        assert "你是 Agent" in result[0]["content"]
        # 应包含 messages 中的全部 3 条
        assert result[1:] == messages

    def test_falls_back_to_input_when_no_messages(self) -> None:
        """req.messages 为空时，回退到 input 单条用户消息（向后兼容）。"""
        req = ModelRequest(
            input="你好",
            instructions=["你是 Agent"],
        )
        result = OpenAIProvider._build_messages(req)
        # system + user
        assert len(result) == 2
        assert result[0]["role"] == "system"
        assert result[1]["role"] == "user"
        assert result[1]["content"] == "你好"


class TestHttpProviderUsesMessages:
    """OpenAICompatibleProvider 在 req.messages 非空时使用完整多轮历史。"""

    def test_uses_messages_when_provided(self) -> None:
        """req.messages 非空时，_build_payload 的 messages 应包含这些消息。"""
        messages = [
            {"role": "user", "content": "第一步"},
            {"role": "assistant", "content": "助手回复"},
        ]
        from src.config.settings import ModelConfig

        req = ModelRequest(
            input="继续",
            instructions=["你是 Agent"],
            messages=messages,
        )
        config = ModelConfig(
            provider="http",
            name="test",
            base_url="https://api.test.com/v1",
            api_key="x",
            model="m",
        )
        payload = OpenAICompatibleProvider._build_payload(req, config)
        payload_messages = payload["messages"]
        # 应包含 system + messages 中的全部 2 条
        assert payload_messages[0]["role"] == "system"
        assert payload_messages[1:] == messages

    def test_falls_back_to_input_when_no_messages(self) -> None:
        """req.messages 为空时，回退到 input 单条用户消息。"""
        from src.config.settings import ModelConfig

        req = ModelRequest(input="你好", instructions=["你是 Agent"])
        config = ModelConfig(
            provider="http",
            name="test",
            base_url="https://api.test.com/v1",
            api_key="x",
            model="m",
        )
        payload = OpenAICompatibleProvider._build_payload(req, config)
        payload_messages = payload["messages"]
        # system + user
        assert len(payload_messages) == 2
        assert payload_messages[0]["role"] == "system"
        assert payload_messages[1]["role"] == "user"
        assert payload_messages[1]["content"] == "你好"


# ============================================================
# ModelDecider 多轮对话历史测试
# ============================================================


class TestModelDeciderMultiTurn:
    """ModelDecider 应跨 decide() 调用维护对话历史。"""

    def test_first_call_sends_initial_user_message(self) -> None:
        """首次 decide() 应发送包含任务意图的初始用户消息。"""
        responses = [_make_stop_response()]
        client = _CapturingModelClient(responses)
        decider = ModelDecider(client, [])  # type: ignore[arg-type]
        contract = _make_contract()

        _run(decider.decide(contract, []))

        assert len(client.captured_requests) == 1
        req = client.captured_requests[0]
        # messages 应非空，包含初始用户消息
        assert len(req.messages) >= 1
        # 第一条消息应是 user 角色且包含任务意图
        first_msg = req.messages[0]
        assert first_msg["role"] == "user"
        assert "读取并修改" in first_msg["content"]

    def test_second_call_includes_previous_action_and_tool_result(self) -> None:
        """第二次 decide() 应包含上一步 Action（assistant）+ 工具结果（tool 角色）。"""
        # 第一次返回 tool_call，第二次返回 stop
        responses = [_make_tool_call_response("file_read"), _make_stop_response()]
        client = _CapturingModelClient(responses)
        decider = ModelDecider(client, [])  # type: ignore[arg-type]
        contract = _make_contract()

        # 第一次调用：无观察历史
        action1 = _run(decider.decide(contract, []))
        assert action1.kind == "tool_call"

        # 第二次调用：有一条观察（第一次工具的结果）
        obs = _make_observation("file_read", output="print('hello')")
        action2 = _run(decider.decide(contract, [obs]))
        assert action2.kind == "stop"

        # 验证第二次请求的 messages 包含 assistant + tool result
        assert len(client.captured_requests) == 2
        req2 = client.captured_requests[1]
        roles = [msg["role"] for msg in req2.messages]
        # 应有 user（初始）+ assistant（上一步 action，携带 tool_calls）+ tool（工具结果）
        assert "assistant" in roles
        assert "tool" in roles
        # assistant 消息应携带 tool_calls 字段（标准 native function calling 格式）
        assistant_msgs = [
            msg for msg in req2.messages if msg["role"] == "assistant"
        ]
        assert any("tool_calls" in msg for msg in assistant_msgs)
        # 工具结果消息（tool 角色）应包含工具输出
        tool_msgs = [msg for msg in req2.messages if msg["role"] == "tool"]
        assert any("print('hello')" in msg["content"] for msg in tool_msgs)

    def test_third_call_accumulates_full_history(self) -> None:
        """第三次调用应包含前两步的完整历史。"""
        responses = [
            _make_tool_call_response("file_read"),
            _make_tool_call_response("file_edit"),
            _make_stop_response(),
        ]
        client = _CapturingModelClient(responses)
        decider = ModelDecider(client, [])  # type: ignore[arg-type]
        contract = _make_contract()

        _run(decider.decide(contract, []))
        obs1 = _make_observation("file_read", output="内容A")
        _run(decider.decide(contract, [obs1]))
        obs2 = _make_observation("file_edit", output="编辑成功")
        _run(decider.decide(contract, [obs1, obs2]))

        # 第三次请求应包含完整的 5 条消息：
        # user(初始) + assistant(action1) + tool(obs1) + assistant(action2) + tool(obs2)
        req3 = client.captured_requests[2]
        assert len(req3.messages) >= 5
        roles = [msg["role"] for msg in req3.messages]
        assert roles.count("assistant") >= 2
        assert roles.count("tool") >= 2

    def test_context_window_trims_old_messages(self) -> None:
        """ContextWindow 字符预算超限时应裁剪旧消息。"""
        # 用极小的 char_budget 触发裁剪：消息超 50 字符时只保留最近一条
        window = ContextWindow(char_budget=50)
        responses = [
            _make_tool_call_response("file_read"),
            _make_tool_call_response("file_edit"),
            _make_stop_response(),
        ]
        client = _CapturingModelClient(responses)
        decider = ModelDecider(
            client, [], context_window=window  # type: ignore[arg-type]
        )
        contract = _make_contract()

        _run(decider.decide(contract, []))
        # 长输出填满预算
        obs1 = _make_observation("file_read", output="A" * 500)
        _run(decider.decide(contract, [obs1]))
        obs2 = _make_observation("file_edit", output="B" * 500)
        _run(decider.decide(contract, [obs1, obs2]))

        # 第三次请求的 messages 应被裁剪（完整历史是 5 条）
        req3 = client.captured_requests[2]
        # 裁剪后消息数应少于完整历史（5条）
        assert len(req3.messages) < 5
        # 但至少保留最近一条消息
        assert len(req3.messages) >= 1


class TestModelDeciderBackwardCompat:
    """ModelDecider 无 context_window 时应仍能工作（使用内部默认）。"""

    def test_works_without_explicit_context_window(self) -> None:
        """不传 context_window 时，ModelDecider 内部创建默认窗口。"""
        responses = [_make_stop_response()]
        client = _CapturingModelClient(responses)
        # 不传 context_window，应使用默认
        decider = ModelDecider(client, [])  # type: ignore[arg-type]
        contract = _make_contract()

        action = _run(decider.decide(contract, []))
        assert action.kind == "stop"
        # 应仍有多轮消息
        assert len(client.captured_requests) == 1
        assert len(client.captured_requests[0].messages) >= 1
