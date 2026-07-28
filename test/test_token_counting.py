"""Token 计数与预算检查测试用例。

覆盖 1.3 优化项：
- ModelResponse.usage 字段携带 token 用量
- 各 Provider 通过 last_usage 属性暴露单次调用 token 用量
- ModelClient 把 provider.last_usage 传播到 ModelResponse.usage
- ModelDecider 暴露 last_usage 属性，每次 decide() 后更新
- AgentLoop 累加 tokens_used，使 Budget.max_cost_tokens 检查真正生效

设计依据：
- Provider 通过 last_usage 属性暴露用量，避免改动 complete() 签名
- usage 字段统一规范化为 {input_tokens, output_tokens, total_tokens}
- Agently 等不暴露用量的 provider，last_usage 保持 None，tokens_used 不累加
- 用 getattr 兼容未实现 last_usage 的自定义 Decider，保持 Protocol 开放
"""

from __future__ import annotations

import asyncio
from typing import Any

from src.agent.loop import AgentLoop
from src.agent.types import Action, Observation
from src.config.settings import AppConfig, ModelConfig, RetryConfig
from src.contract.types import Budget, EscalationPolicy, TaskContract
from src.model.client import ModelClient
from src.model.providers import (
    AgentlyProvider,
    AnthropicProvider,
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


def _make_contract(*, max_cost_tokens: int = 100_000) -> TaskContract:
    return TaskContract(
        contract_id="test-contract",
        intent="测试任务",
        budget=Budget(max_steps=10, max_cost_tokens=max_cost_tokens),
        escalation=EscalationPolicy(on_tool_failure="fail"),
    )


# ============================================================
# ModelResponse.usage 字段测试
# ============================================================


class TestModelResponseUsageField:
    """ModelResponse 应支持 usage 字段，默认 None 保持向后兼容。"""

    def test_usage_field_defaults_to_none(self) -> None:
        """未指定 usage 时默认为 None。"""
        resp = ModelResponse(content={"k": "v"}, is_valid=True)
        assert resp.usage is None

    def test_usage_field_can_be_set(self) -> None:
        """usage 字段可被显式设置。"""
        usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
        resp = ModelResponse(content={"k": "v"}, is_valid=True, usage=usage)
        assert resp.usage == usage

    def test_existing_construction_still_works(self) -> None:
        """现有构造方式（不含 usage）不应破坏。"""
        resp = ModelResponse(content="text", is_valid=True, raw="text")
        assert resp.content == "text"
        assert resp.usage is None


# ============================================================
# Provider last_usage 属性测试
# ============================================================


class TestProviderLastUsageAttribute:
    """各 Provider 应暴露 last_usage 属性，初始为 None。"""

    def test_openai_provider_has_last_usage(self) -> None:
        provider = OpenAIProvider()
        assert getattr(provider, "last_usage", None) is None

    def test_anthropic_provider_has_last_usage(self) -> None:
        provider = AnthropicProvider()
        assert getattr(provider, "last_usage", None) is None

    def test_http_provider_has_last_usage(self) -> None:
        provider = OpenAICompatibleProvider()
        assert getattr(provider, "last_usage", None) is None

    def test_agently_provider_has_last_usage(self) -> None:
        provider = AgentlyProvider()
        assert getattr(provider, "last_usage", None) is None


# ============================================================
# OpenAI Provider usage 提取测试
# ============================================================


class TestOpenAIUsageExtraction:
    """OpenAIProvider 应从 response.usage 提取 token 用量。"""

    def test_extract_usage_from_openai_response(self) -> None:
        """_extract_usage 从 OpenAI response.usage 提取 total_tokens 等。"""

        class _MockUsage:
            prompt_tokens = 100
            completion_tokens = 50
            total_tokens = 150

        class _MockResponse:
            usage = _MockUsage()

        usage = OpenAIProvider._extract_usage(_MockResponse)
        assert usage is not None
        assert usage["total_tokens"] == 150
        assert usage["input_tokens"] == 100
        assert usage["output_tokens"] == 50

    def test_extract_usage_none_when_no_usage(self) -> None:
        """response 无 usage 属性时返回 None。"""

        class _MockResponse:
            pass

        usage = OpenAIProvider._extract_usage(_MockResponse())
        assert usage is None


# ============================================================
# Anthropic Provider usage 提取测试
# ============================================================


class TestAnthropicUsageExtraction:
    """AnthropicProvider 应从 response.usage 提取 token 用量。"""

    def test_extract_usage_from_anthropic_response(self) -> None:
        """Anthropic usage 含 input_tokens/output_tokens，无 total_tokens，需相加。"""

        class _MockUsage:
            input_tokens = 200
            output_tokens = 80

        class _MockResponse:
            usage = _MockUsage()

        usage = AnthropicProvider._extract_usage(_MockResponse())
        assert usage is not None
        assert usage["input_tokens"] == 200
        assert usage["output_tokens"] == 80
        assert usage["total_tokens"] == 280

    def test_extract_usage_none_when_no_usage(self) -> None:
        """response 无 usage 时返回 None。"""

        class _MockResponse:
            pass

        usage = AnthropicProvider._extract_usage(_MockResponse())
        assert usage is None


# ============================================================
# HTTP Provider usage 提取测试
# ============================================================


class TestHttpUsageExtraction:
    """OpenAICompatibleProvider 应从 response_data["usage"] 提取 token 用量。"""

    def test_extract_usage_from_http_response(self) -> None:
        """HTTP 响应 dict 含 usage 字段。"""
        response_data = {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {
                "prompt_tokens": 30,
                "completion_tokens": 20,
                "total_tokens": 50,
            },
        }
        usage = OpenAICompatibleProvider._extract_usage(response_data)
        assert usage is not None
        assert usage["total_tokens"] == 50
        assert usage["input_tokens"] == 30
        assert usage["output_tokens"] == 20

    def test_extract_usage_none_when_no_usage(self) -> None:
        """响应无 usage 字段时返回 None。"""
        response_data = {"choices": [{"message": {"content": "ok"}}]}
        usage = OpenAICompatibleProvider._extract_usage(response_data)
        assert usage is None


# ============================================================
# ModelClient usage 传播测试
# ============================================================


class _FakeProvider:
    """伪 Provider：可预设 last_usage，用于测试 ModelClient 传播。"""

    name = "fake"

    def __init__(self, result: Any, usage: dict[str, Any] | None = None) -> None:
        self._result = result
        self.last_usage: dict[str, Any] | None = usage

    async def complete(self, req: ModelRequest, config: ModelConfig) -> Any:
        return self._result


class TestModelClientUsagePropagation:
    """ModelClient 应把 provider.last_usage 传播到 ModelResponse.usage。"""

    def test_propagates_usage_from_provider(self) -> None:
        """provider.last_usage 非空时，传播到 ModelResponse.usage。"""
        from src.model.providers import ProviderRegistry

        usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
        provider = _FakeProvider(result={"kind": "stop", "reason": ""}, usage=usage)
        registry = ProviderRegistry()
        registry.register("fake", provider)

        config = AppConfig(
            primary_model=ModelConfig(
                provider="fake",
                name="test",
                base_url="",
                api_key="x",
                model="m",
            ),
            retry=RetryConfig(max_attempts=1, base_delay=0.0),
        )
        client = ModelClient(config, registry=registry)

        req = ModelRequest(
            input="测试",
            output_schema={"kind": "str", "reason": "str"},
        )
        resp = _run(client.request(req))
        assert resp.is_valid
        assert resp.usage == usage

    def test_usage_none_when_provider_no_usage(self) -> None:
        """provider.last_usage 为 None 时，ModelResponse.usage 也为 None。"""
        from src.model.providers import ProviderRegistry

        provider = _FakeProvider(result={"kind": "stop", "reason": ""}, usage=None)
        registry = ProviderRegistry()
        registry.register("fake", provider)

        config = AppConfig(
            primary_model=ModelConfig(
                provider="fake",
                name="test",
                base_url="",
                api_key="x",
                model="m",
            ),
            retry=RetryConfig(max_attempts=1, base_delay=0.0),
        )
        client = ModelClient(config, registry=registry)

        req = ModelRequest(
            input="测试",
            output_schema={"kind": "str", "reason": "str"},
        )
        resp = _run(client.request(req))
        assert resp.is_valid
        assert resp.usage is None


# ============================================================
# ModelDecider last_usage 属性测试
# ============================================================


class _StubModelClient:
    """桩 ModelClient：返回预设的 ModelResponse（含 usage）。"""

    def __init__(self, response: ModelResponse) -> None:
        self._response = response

    async def request(self, req: ModelRequest) -> ModelResponse:
        return self._response

    @property
    def config(self) -> Any:
        return None


class TestModelDeciderLastUsage:
    """ModelDecider 应暴露 last_usage 属性，每次 decide() 后更新。"""

    def test_initial_last_usage_is_zero(self) -> None:
        from src.agent.decider import ModelDecider

        decider = ModelDecider(_StubModelClient(ModelResponse(content=None)), [])  # type: ignore[arg-type]
        assert decider.last_usage == 0

    def test_last_usage_updated_after_decide(self) -> None:
        """decide() 后 last_usage 应反映本次模型调用的 total_tokens。"""
        from src.agent.decider import ModelDecider

        usage = {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}
        response = ModelResponse(
            content={"kind": "stop", "reason": "完成"},
            is_valid=True,
            usage=usage,
        )
        decider = ModelDecider(_StubModelClient(response), [])  # type: ignore[arg-type]
        contract = _make_contract()
        action = _run(decider.decide(contract, []))
        assert action.kind == "stop"
        assert decider.last_usage == 150

    def test_last_usage_zero_when_no_usage(self) -> None:
        """ModelResponse.usage 为 None 时，last_usage 为 0。"""
        from src.agent.decider import ModelDecider

        response = ModelResponse(
            content={"kind": "stop", "reason": "完成"},
            is_valid=True,
            usage=None,
        )
        decider = ModelDecider(_StubModelClient(response), [])  # type: ignore[arg-type]
        contract = _make_contract()
        _run(decider.decide(contract, []))
        assert decider.last_usage == 0

    def test_last_usage_zero_when_invalid_response(self) -> None:
        """模型调用失败时，last_usage 保持 0。"""
        from src.agent.decider import ModelDecider

        response = ModelResponse(
            content=None,
            is_valid=False,
            error="调用失败",
            usage=None,
        )
        decider = ModelDecider(_StubModelClient(response), [])  # type: ignore[arg-type]
        contract = _make_contract()
        action = _run(decider.decide(contract, []))
        assert action.kind == "fail"
        assert decider.last_usage == 0


# ============================================================
# AgentLoop token 累加测试
# ============================================================


class _CountingDecider:
    """计数 Decider：每次 decide 返回 stop，last_usage 递增。

    用于验证 AgentLoop 是否累加 tokens_used。
    """

    def __init__(self, usage_per_call: int = 100) -> None:
        self._usage_per_call = usage_per_call
        self._call_count = 0

    async def decide(
        self, contract: TaskContract, observations: list[Observation]
    ) -> Action:
        self._call_count += 1
        return Action(kind="stop", reason="完成")

    @property
    def last_usage(self) -> int:
        return self._usage_per_call

    @property
    def call_count(self) -> int:
        return self._call_count


class _NoUsageDecider:
    """无 last_usage 属性的 Decider：验证 getattr 兜底为 0。"""

    def __init__(self) -> None:
        self._call_count = 0

    async def decide(
        self, contract: TaskContract, observations: list[Observation]
    ) -> Action:
        self._call_count += 1
        return Action(kind="stop", reason="完成")

    @property
    def call_count(self) -> int:
        return self._call_count


class _StubToolExecutor:
    """桩 ToolExecutor：永不被调用（decider 直接 stop）。"""

    async def execute(self, action: Action) -> Observation:
        raise NotImplementedError("不应被调用")


class TestAgentLoopTokenAccumulation:
    """AgentLoop 应累加 tokens_used，并使 Budget.max_cost_tokens 检查生效。"""

    def test_tokens_used_accumulated_in_result(self) -> None:
        """AgentResult.tokens_used 应反映累加的 token 数。"""
        contract = _make_contract(max_cost_tokens=10_000)
        decider = _CountingDecider(usage_per_call=100)
        loop = AgentLoop(contract, decider, _StubToolExecutor())
        result = _run(loop.run())
        # decider 每次返回 stop，但无验收标准契约 is_complete=False。
        # 过早 stop 会反馈并回到 PLAN 重试，最多 max_premature_stops(10) 次后 FAILED，
        # 共 11 次调用（1 原始 + 10 重试），每次 100 tokens = 1100
        assert result.tokens_used == 1100

    def test_no_usage_decider_tokens_used_zero(self) -> None:
        """无 last_usage 的 Decider，tokens_used 保持 0。"""
        contract = _make_contract(max_cost_tokens=10_000)
        decider = _NoUsageDecider()
        loop = AgentLoop(contract, decider, _StubToolExecutor())
        result = _run(loop.run())
        assert result.tokens_used == 0

    def test_budget_triggers_on_token_exhaustion(self) -> None:
        """token 累加超过 max_cost_tokens 时，应触发预算耗尽终止。"""
        # 设定 max_cost_tokens=50，每次调用消耗 100，第一次 PLAN 后累加 100 > 50
        # 第二次循环顶部预算检查应触发 token 耗尽
        contract = TaskContract(
            contract_id="test-token-budget",
            intent="测试 token 预算",
            budget=Budget(max_steps=10, max_cost_tokens=50),
            escalation=EscalationPolicy(on_tool_failure="fail"),
        )
        # 让 decider 第一次返回 tool_call（避免 stop 提前结束），
        # 工具成功后回到 PLAN，第二次预算检查时 tokens_used=100 > 50 触发耗尽
        call_count = {"n": 0}

        class _ToolCallThenStopDecider:
            @property
            def last_usage(self) -> int:
                return 100

            async def decide(
                self, contract: TaskContract, observations: list[Observation]
            ) -> Action:
                call_count["n"] += 1
                if call_count["n"] == 1:
                    return Action(
                        kind="tool_call",
                        tool_name="stub",
                        args={},
                        reason="第一步",
                    )
                return Action(kind="stop", reason="完成")

        class _SuccessToolExecutor:
            async def execute(self, action: Action) -> Observation:
                return Observation(
                    tool_name=action.tool_name or "",
                    success=True,
                    output="ok",
                )

        loop = AgentLoop(
            contract,
            _ToolCallThenStopDecider(),
            _SuccessToolExecutor(),
        )
        result = _run(loop.run())
        # 第一次 PLAN(100) + ACT + OBSERVE + REFLECT
        # 第二次 PLAN 顶部预算检查：tokens_used=100 > 50，触发 FAILED
        assert result.final_state.value == "failed"
        assert "token 预算耗尽" in (result.failure_reason or "")
        assert result.tokens_used == 100
