"""Token 级流式输出测试用例。

覆盖 2.2 优化项：
- EventType.TOKEN_STREAMED：新增事件类型，归属 progress 分类
- OpenAIProvider.stream()：流式返回文本 chunk，结束后暴露 last_stream_result 与 last_usage
- ModelClient.stream_request()：通过 on_token 回调实时输出，返回完整 ModelResponse
- ModelDecider token_callback：注入回调后走流式路径，未注入时走阻塞路径
- RichRenderer 渲染 TOKEN_STREAMED：增量追加文本，不换行
- TaskRunner _make_event_callback：把 "token" 事件类型映射到 EventType.TOKEN_STREAMED

设计依据：
- 不调用真实模型，通过 monkeypatch 替换 AsyncOpenAI
- 异步测试用 asyncio.run 包裹，避免引入 pytest-asyncio 依赖
- 渲染测试通过 Console(file=StringIO) 捕获输出
"""

from __future__ import annotations

import asyncio
import io
import sys
import types
from typing import Any

import pytest
from rich.console import Console

from src.agent.decider import ModelDecider
from src.cli.display import Display, RichEventFormatter, RichRenderer
from src.config.settings import AppConfig, ModelConfig, RetryConfig
from src.events.bus import EventBus
from src.events.types import (
    EVENT_CATEGORIES,
    Event,
    EventType,
    RunContext,
)
from src.model.client import ModelClient
from src.model.providers import OpenAIProvider, ProviderRegistry
from src.model.types import ModelRequest, ModelResponse


# ============================================================
# 辅助函数与桩对象
# ============================================================


def _run(coro: Any) -> Any:
    """用 asyncio.run 执行协程，避免引入 pytest-asyncio。"""
    return asyncio.run(coro)


def _make_model_config() -> ModelConfig:
    """构造测试用 OpenAI ModelConfig。"""
    return ModelConfig(
        provider="openai",
        name="primary",
        base_url="https://api.test.com/v1",
        api_key="test-key",
        model="gpt-test",
    )


def _make_app_config() -> AppConfig:
    """构造测试用 AppConfig（OpenAI provider）。"""
    return AppConfig(
        primary_model=_make_model_config(),
        retry=RetryConfig(max_attempts=1, base_delay=0.0),
    )


class _FakeFunction:
    """模拟 OpenAI delta.function（流式 tool_call delta）。"""

    def __init__(self, name: str = "", arguments: str = "") -> None:
        self.name = name
        self.arguments = arguments


class _FakeToolCallDelta:
    """模拟 OpenAI delta.tool_calls[i]（流式 tool_call delta）。"""

    def __init__(
        self,
        index: int = 0,
        function: _FakeFunction | None = None,
    ) -> None:
        self.index = index
        self.function = function


class _FakeDelta:
    """模拟 OpenAI 流式 chunk 的 choices[0].delta。"""

    def __init__(
        self,
        content: str | None = None,
        tool_calls: list[_FakeToolCallDelta] | None = None,
    ) -> None:
        self.content = content
        self.tool_calls = tool_calls


class _FakeChoice:
    """模拟 OpenAI 流式 chunk 的 choices[0]。"""

    def __init__(self, delta: _FakeDelta) -> None:
        self.delta = delta


class _FakeUsage:
    """模拟 OpenAI 流式最后 chunk 的 usage。"""

    def __init__(
        self,
        prompt_tokens: int = 10,
        completion_tokens: int = 5,
        total_tokens: int = 15,
    ) -> None:
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.total_tokens = total_tokens


class _FakeChunk:
    """模拟 OpenAI 流式单个 chunk。"""

    def __init__(
        self,
        delta: _FakeDelta,
        usage: _FakeUsage | None = None,
    ) -> None:
        self.choices = [_FakeChoice(delta)]
        self.usage = usage


class _FakeStreamResponse:
    """模拟 OpenAI SDK 的 async iterator 流式响应。"""

    def __init__(self, chunks: list[_FakeChunk]) -> None:
        self._chunks = list(chunks)
        self._index = 0

    def __aiter__(self) -> "_FakeStreamResponse":
        return self

    async def __anext__(self) -> _FakeChunk:
        if self._index >= len(self._chunks):
            raise StopAsyncIteration
        chunk = self._chunks[self._index]
        self._index += 1
        return chunk


class _FakeChatCompletions:
    """模拟 openai.AsyncOpenAI().chat.completions。"""

    def __init__(self, chunks: list[_FakeChunk]) -> None:
        self._chunks = chunks
        self.last_kwargs: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> _FakeStreamResponse:
        self.last_kwargs = dict(kwargs)
        return _FakeStreamResponse(self._chunks)


class _FakeChat:
    """模拟 openai.AsyncOpenAI().chat。"""

    def __init__(self, completions: _FakeChatCompletions) -> None:
        self.completions = completions


class _FakeAsyncOpenAI:
    """模拟 openai.AsyncOpenAI 客户端。"""

    def __init__(self, chat: _FakeChat) -> None:
        self.chat = chat


def _install_fake_openai_module(
    monkeypatch: pytest.MonkeyPatch,
    chunks: list[_FakeChunk],
) -> _FakeChatCompletions:
    """在 sys.modules 注入伪 openai 模块，返回捕获 kwargs 的 completions 对象。

    Args:
        monkeypatch: pytest fixture。
        chunks: 流式 chunk 列表。

    Returns:
        _FakeChatCompletions 实例，可读取最后一次 create 的 kwargs。
    """
    completions = _FakeChatCompletions(chunks)
    fake_module = types.ModuleType("openai")
    fake_module.AsyncOpenAI = lambda **kwargs: _FakeAsyncOpenAI(_FakeChat(completions))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openai", fake_module)
    return completions


# ============================================================
# EventType.TOKEN_STREAMED 测试
# ============================================================


class TestEventTypeTokenStreamed:
    """EventType.TOKEN_STREAMED 枚举与分类测试。"""

    def test_token_streamed_exists(self) -> None:
        """EventType 应含 TOKEN_STREAMED，值为 'token_streamed'。"""
        assert hasattr(EventType, "TOKEN_STREAMED")
        assert EventType.TOKEN_STREAMED.value == "token_streamed"

    def test_token_streamed_in_progress_category(self) -> None:
        """TOKEN_STREAMED 应归属 progress 分类。"""
        assert EventType.TOKEN_STREAMED in EVENT_CATEGORIES["progress"]


# ============================================================
# OpenAIProvider.stream() 测试
# ============================================================


class TestOpenAIProviderStream:
    """OpenAIProvider.stream() 流式输出测试。"""

    def test_stream_yields_text_chunks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """stream() 应按 chunk 顺序 yield 非空文本 delta。"""
        chunks = [
            _FakeChunk(_FakeDelta(content="Hello")),
            _FakeChunk(_FakeDelta(content=" ")),
            _FakeChunk(_FakeDelta(content="World")),
            _FakeChunk(_FakeDelta(), usage=_FakeUsage()),
        ]
        _install_fake_openai_module(monkeypatch, chunks)

        provider = OpenAIProvider()
        req = ModelRequest(input="测试")
        config = _make_model_config()

        collected: list[str] = []

        async def collect() -> None:
            async for chunk in provider.stream(req, config):
                collected.append(chunk)

        _run(collect())
        # 非空 content delta 都应被 yield
        assert "Hello" in collected
        assert " " in collected
        assert "World" in collected

    def test_stream_sets_last_stream_result_text(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """纯文本流式结束后 last_stream_result 应为完整文本。"""
        chunks = [
            _FakeChunk(_FakeDelta(content="abc")),
            _FakeChunk(_FakeDelta(content="def")),
            _FakeChunk(_FakeDelta(), usage=_FakeUsage()),
        ]
        _install_fake_openai_module(monkeypatch, chunks)

        provider = OpenAIProvider()
        req = ModelRequest(input="测试")  # 无 output_schema，纯文本路径
        config = _make_model_config()

        async def drain() -> None:
            async for _ in provider.stream(req, config):
                pass

        _run(drain())
        assert provider.last_stream_result == "abcdef"

    def test_stream_sets_last_stream_result_tool_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """含 tool_call delta 时，last_stream_result 应为 dict（含 kind=tool_call）。"""
        # 模拟单个 tool_call 的 delta 流：先 name，再 arguments 分片
        chunks = [
            _FakeChunk(
                _FakeDelta(
                    tool_calls=[
                        _FakeToolCallDelta(
                            index=0,
                            function=_FakeFunction(name="file_read", arguments=""),
                        )
                    ]
                )
            ),
            _FakeChunk(
                _FakeDelta(
                    tool_calls=[
                        _FakeToolCallDelta(
                            index=0,
                            function=_FakeFunction(
                                name="", arguments='{"path":"src'
                            ),
                        )
                    ]
                )
            ),
            _FakeChunk(
                _FakeDelta(
                    tool_calls=[
                        _FakeToolCallDelta(
                            index=0,
                            function=_FakeFunction(name="", arguments='/main.py"}'),
                        )
                    ]
                )
            ),
            _FakeChunk(_FakeDelta(), usage=_FakeUsage()),
        ]
        _install_fake_openai_module(monkeypatch, chunks)

        provider = OpenAIProvider()
        req = ModelRequest(
            input="读取文件",
            tools=[{"name": "file_read", "description": "读文件", "parameters": {}}],
        )
        config = _make_model_config()

        async def drain() -> None:
            async for _ in provider.stream(req, config):
                pass

        _run(drain())
        result = provider.last_stream_result
        assert isinstance(result, dict)
        assert result.get("kind") == "tool_call"
        assert result.get("tool_name") == "file_read"

    def test_stream_sets_last_usage(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """流式结束后 last_usage 应从最后 chunk 的 usage 提取。"""
        chunks = [
            _FakeChunk(_FakeDelta(content="ok")),
            _FakeChunk(
                _FakeDelta(),
                usage=_FakeUsage(
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                ),
            ),
        ]
        _install_fake_openai_module(monkeypatch, chunks)

        provider = OpenAIProvider()
        req = ModelRequest(input="测试")
        config = _make_model_config()

        async def drain() -> None:
            async for _ in provider.stream(req, config):
                pass

        _run(drain())
        assert provider.last_usage is not None
        assert provider.last_usage["total_tokens"] == 150
        assert provider.last_usage["input_tokens"] == 100
        assert provider.last_usage["output_tokens"] == 50

    def test_stream_passes_stream_options(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """stream() 应传 stream=True 与 stream_options={'include_usage': True}。"""
        chunks = [_FakeChunk(_FakeDelta(content="ok"), usage=_FakeUsage())]
        completions = _install_fake_openai_module(monkeypatch, chunks)

        provider = OpenAIProvider()
        req = ModelRequest(input="测试")
        config = _make_model_config()

        async def drain() -> None:
            async for _ in provider.stream(req, config):
                pass

        _run(drain())
        assert completions.last_kwargs.get("stream") is True
        assert completions.last_kwargs.get("stream_options") == {"include_usage": True}


# ============================================================
# ModelClient.stream_request() 测试
# ============================================================


class _FakeStreamableProvider:
    """伪 Provider：实现 stream() 与 last_stream_result / last_usage。"""

    name = "fake_stream"

    def __init__(
        self,
        chunks: list[str],
        result: Any,
        usage: dict[str, Any] | None = None,
    ) -> None:
        self._chunks = list(chunks)
        self._result = result
        self.last_stream_result: Any = result
        self.last_usage: dict[str, Any] | None = usage

    async def complete(self, req: ModelRequest, config: ModelConfig) -> Any:
        return self._result

    async def stream(self, req: ModelRequest, config: ModelConfig):  # type: ignore[no-untyped-def]
        for chunk in self._chunks:
            yield chunk


class _FakeNonStreamableProvider:
    """伪 Provider：仅实现 complete()，不支持 stream()。"""

    name = "fake_no_stream"

    def __init__(self, result: Any) -> None:
        self._result = result
        self.last_usage: dict[str, Any] | None = None

    async def complete(self, req: ModelRequest, config: ModelConfig) -> Any:
        return self._result


class TestModelClientStreamRequest:
    """ModelClient.stream_request() 流式请求测试。"""

    def test_stream_request_calls_on_token(self) -> None:
        """provider 支持 stream() 时，on_token 回调应被每个 chunk 调用。"""
        chunks = ["Hello", " ", "World"]
        provider = _FakeStreamableProvider(
            chunks=chunks,
            result={"kind": "stop", "reason": "完成"},
            usage={"input_tokens": 1, "output_tokens": 2, "total_tokens": 3},
        )
        registry = ProviderRegistry()
        registry.register("fake_stream", provider)
        config = AppConfig(
            primary_model=ModelConfig(
                provider="fake_stream",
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
        received: list[str] = []
        resp = _run(client.stream_request(req, on_token=received.append))
        assert received == chunks
        assert resp.is_valid

    def test_stream_request_returns_model_response(self) -> None:
        """stream_request 应返回 ModelResponse，含 content 与 usage。"""
        usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
        provider = _FakeStreamableProvider(
            chunks=["t1"],
            result={"kind": "stop", "reason": "完成"},
            usage=usage,
        )
        registry = ProviderRegistry()
        registry.register("fake_stream", provider)
        config = AppConfig(
            primary_model=ModelConfig(
                provider="fake_stream",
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
        resp = _run(client.stream_request(req))
        assert resp.is_valid
        assert isinstance(resp.content, dict)
        assert resp.content.get("kind") == "stop"
        assert resp.usage == usage

    def test_stream_request_fallback_when_no_stream(self) -> None:
        """provider 不支持 stream() 时应 fallback 到阻塞 request()。"""
        provider = _FakeNonStreamableProvider(
            result={"kind": "stop", "reason": "完成"},
        )
        registry = ProviderRegistry()
        registry.register("fake_no_stream", provider)
        config = AppConfig(
            primary_model=ModelConfig(
                provider="fake_no_stream",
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
        on_token_calls: list[str] = []
        resp = _run(client.stream_request(req, on_token=on_token_calls.append))
        # fallback 路径不调用 on_token
        assert on_token_calls == []
        assert resp.is_valid
        assert isinstance(resp.content, dict)


# ============================================================
# ModelDecider token_callback 测试
# ============================================================


class _StreamableStubModelClient:
    """桩 ModelClient：同时实现 request() 与 stream_request()。

    记录 stream_request 调用与 on_token 调用，便于断言。
    """

    def __init__(self, response: ModelResponse, chunks: list[str]) -> None:
        self._response = response
        self._chunks = list(chunks)
        self.stream_called = False
        self.request_called = False
        self.token_calls: list[str] = []

    async def request(self, req: ModelRequest) -> ModelResponse:
        self.request_called = True
        return self._response

    async def stream_request(
        self,
        req: ModelRequest,
        *,
        on_token: Any = None,
    ) -> ModelResponse:
        self.stream_called = True
        if on_token is not None:
            for chunk in self._chunks:
                self.token_calls.append(chunk)
                on_token(chunk)
        return self._response

    @property
    def config(self) -> Any:
        return None


class _RequestOnlyStubModelClient:
    """桩 ModelClient：仅实现 request()。"""

    def __init__(self, response: ModelResponse) -> None:
        self._response = response
        self.request_called = False

    async def request(self, req: ModelRequest) -> ModelResponse:
        self.request_called = True
        return self._response

    @property
    def config(self) -> Any:
        return None


def _make_decider_contract() -> Any:
    """构造测试用 TaskContract。"""
    from src.contract.types import (
        AcceptanceCriteria,
        Budget,
        EscalationPolicy,
        TaskContract,
    )

    return TaskContract(
        contract_id="test-token-stream",
        intent="测试任务",
        scope=[],
        acceptance_criteria=[
            AcceptanceCriteria(description="完成", verifier="manual"),
        ],
        budget=Budget(max_steps=10),
        escalation=EscalationPolicy(on_tool_failure="retry"),
    )


class TestModelDeciderTokenCallback:
    """ModelDecider 注入 token_callback 后应走流式路径。"""

    def test_set_token_callback_method_exists(self) -> None:
        """ModelDecider 应暴露 set_token_callback 方法。"""
        client = _RequestOnlyStubModelClient(
            ModelResponse(content={"kind": "stop", "reason": "完成"}, is_valid=True)
        )
        decider = ModelDecider(client, [])  # type: ignore[arg-type]
        assert hasattr(decider, "set_token_callback")
        assert callable(decider.set_token_callback)

    def test_decide_with_token_callback_uses_stream(self) -> None:
        """注入 token_callback 后 decide() 应调用 stream_request。"""
        response = ModelResponse(
            content={"kind": "stop", "reason": "完成"},
            is_valid=True,
        )
        client = _StreamableStubModelClient(response, chunks=["t1", "t2"])
        decider = ModelDecider(client, [])  # type: ignore[arg-type]

        received: list[str] = []
        decider.set_token_callback(received.append)
        action = _run(decider.decide(_make_decider_contract(), []))

        assert client.stream_called is True
        assert client.request_called is False
        assert received == ["t1", "t2"]
        assert action.kind == "stop"

    def test_decide_without_token_callback_uses_request(self) -> None:
        """未注入 token_callback 时 decide() 应走原阻塞 request() 路径。"""
        response = ModelResponse(
            content={"kind": "stop", "reason": "完成"},
            is_valid=True,
        )
        client = _StreamableStubModelClient(response, chunks=["t1"])
        decider = ModelDecider(client, [])  # type: ignore[arg-type]
        # 不调用 set_token_callback
        action = _run(decider.decide(_make_decider_contract(), []))

        assert client.stream_called is False
        assert client.request_called is True
        assert action.kind == "stop"


# ============================================================
# RichRenderer TOKEN_STREAMED 渲染测试
# ============================================================


def _make_console() -> Console:
    """构造捕获输出的 Console（纯文本，无颜色，固定宽度）。"""
    return Console(
        file=io.StringIO(),
        force_terminal=False,
        no_color=True,
        width=120,
        highlight=False,
    )


def _capture(display: Display) -> str:
    """读取 Display 内部 Console 已输出的文本。"""
    return display.console.file.getvalue()  # type: ignore[union-attr]


def _make_event(
    event_type: EventType,
    sequence: int = 1,
    payload: dict | None = None,
) -> Event:
    """构造测试用事件。"""
    return Event(
        event_id=f"evt-{sequence}",
        run_id="run-001",
        session_id="s-001",
        event_type=event_type,
        sequence=sequence,
        timestamp="2026-07-09T00:00:00+00:00",
        payload=payload or {},
    )


class TestRichRendererTokenStreamed:
    """RichRenderer 对 TOKEN_STREAMED 事件的渲染。"""

    def test_render_token_streamed_appends_text(self) -> None:
        """TOKEN_STREAMED 应输出 text 且不换行（end='')."""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        renderer = RichRenderer(bus, display=display)
        renderer.render_now(
            _make_event(
                EventType.TOKEN_STREAMED,
                payload={"text": "Hello"},
            )
        )
        out = _capture(display)
        assert "Hello" in out

    def test_render_multiple_token_chunks_concatenated(self) -> None:
        """连续多个 TOKEN_STREAMED 事件应拼接输出。"""
        console = _make_console()
        display = Display(console=console)
        bus = EventBus()
        renderer = RichRenderer(bus, display=display)
        for i, chunk in enumerate(["A", "B", "C"], start=1):
            renderer.render_now(
                _make_event(
                    EventType.TOKEN_STREAMED,
                    sequence=i,
                    payload={"text": chunk},
                )
            )
        out = _capture(display)
        assert "ABC" in out

    def test_token_streamed_in_default_rendered_types(self) -> None:
        """TOKEN_STREAMED 应在 DEFAULT_RENDERED_TYPES 集合中。"""
        from src.cli.display import DEFAULT_RENDERED_TYPES

        assert EventType.TOKEN_STREAMED in DEFAULT_RENDERED_TYPES

    def test_format_token_streamed_returns_text(self) -> None:
        """RichEventFormatter._format_token_streamed 应返回 Text。"""
        formatter = RichEventFormatter()
        event = _make_event(
            EventType.TOKEN_STREAMED,
            payload={"text": "chunk"},
        )
        renderable = formatter.format(event)
        # 应为 rich.text.Text 实例
        from rich.text import Text

        assert isinstance(renderable, Text)


# ============================================================
# TaskRunner _make_event_callback 映射测试
# ============================================================


class TestRunnerTokenMapping:
    """TaskRunner._make_event_callback 应把 'token' 映射到 TOKEN_STREAMED。"""

    def test_make_event_callback_maps_token(self) -> None:
        """'token' 事件类型应映射到 EventType.TOKEN_STREAMED。"""
        from src.cli.runner import DefaultTaskRunner

        # 构造最小可用 runner：decider 与 tool_registry 用最小桩
        class _MinimalDecider:
            def set_project_context(self, ctx: Any) -> None: ...

        class _MinimalToolRegistry:
            def get_schemas(self) -> list[dict[str, Any]]:
                return []

        # 绕过 __init__ 以避免触发重依赖构造
        runner = DefaultTaskRunner.__new__(DefaultTaskRunner)
        bus = EventBus()
        ctx = RunContext.new_run("s-token-test")

        callback = runner._make_event_callback(bus, ctx)
        # callback 是闭包，调用 "token" 事件应成功发布到 bus
        callback("token", {"text": "hi"})
        # 从 bus 订阅一次取事件
        received: list[Event] = []

        def consumer(event: Event) -> None:
            received.append(event)

        unsub = bus.subscribe(consumer)
        callback("token", {"text": "second"})
        unsub()
        assert any(
            e.event_type == EventType.TOKEN_STREAMED for e in received
        )
