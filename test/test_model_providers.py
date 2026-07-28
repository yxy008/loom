"""模型 Provider 多模型适配测试用例。

覆盖 src/model/providers/ 模块：
- ProviderRegistry：注册 / 查找 / 注销 / 大小写
- default_registry：内置 4 个 Provider
- AgentlyProvider：链式调用与结果返回
- OpenAIProvider：消息构造 / 响应解析 / SDK 缺失
- AnthropicProvider：system 提示 / 响应解析 / SDK 缺失
- OpenAICompatibleProvider：URL 构造 / payload / HTTP mock / 错误处理
- ModelClient 多 Provider 集成：registry 注入 / 未知 Provider / 副模型路由
"""

from __future__ import annotations

import asyncio
import json
from io import BytesIO
from typing import Any
from urllib.error import HTTPError, URLError

import pytest

from src.config.settings import AppConfig, ModelConfig, RetryConfig
from src.model.client import ModelClient
from src.model.providers import (
    AgentlyProvider,
    AnthropicProvider,
    ModelProvider,
    OpenAICompatibleProvider,
    OpenAIProvider,
    ProviderRegistry,
    default_registry,
)
from src.model.types import ModelRequest, ModelResponse


# ============================================================
# 辅助工厂
# ============================================================


def _make_model_config(
    *,
    provider: str = "agently",
    name: str = "primary",
    base_url: str = "https://api.test.com/v1",
    api_key: str = "test-key",
    model: str = "test-model",
) -> ModelConfig:
    """构造测试用 ModelConfig。"""
    return ModelConfig(
        provider=provider,
        name=name,
        base_url=base_url,
        api_key=api_key,
        model=model,
    )


def _make_app_config(
    *,
    provider: str = "agently",
    max_attempts: int = 2,
    base_delay: float = 0.0,
) -> AppConfig:
    """构造测试用 AppConfig。"""
    return AppConfig(
        primary_model=_make_model_config(provider=provider),
        retry=RetryConfig(max_attempts=max_attempts, base_delay=base_delay),
    )


def _run(coro: Any) -> Any:
    """用 asyncio.run 执行协程。"""
    return asyncio.run(coro)


# ============================================================
# ProviderRegistry 测试
# ============================================================


class TestProviderRegistry:
    """ProviderRegistry 注册与查找测试。"""

    def test_register_and_get(self) -> None:
        """注册后应能按名称查找。"""
        registry = ProviderRegistry()
        provider = AgentlyProvider()
        registry.register("agently", provider)
        assert registry.get("agently") is provider

    def test_register_overwrites(self) -> None:
        """同名注册应覆盖旧实例。"""
        registry = ProviderRegistry()
        p1 = AgentlyProvider()
        p2 = AgentlyProvider()
        registry.register("agently", p1)
        registry.register("agently", p2)
        assert registry.get("agently") is p2

    def test_get_unknown_raises(self) -> None:
        """未注册的 Provider 应抛出 KeyError。"""
        registry = ProviderRegistry()
        with pytest.raises(KeyError, match="未注册"):
            registry.get("nonexistent")

    def test_has(self) -> None:
        """has 方法判断是否已注册。"""
        registry = ProviderRegistry()
        registry.register("agently", AgentlyProvider())
        assert registry.has("agently") is True
        assert registry.has("Agently") is True  # 大小写不敏感
        assert registry.has("openai") is False

    def test_unregister(self) -> None:
        """注销 Provider。"""
        registry = ProviderRegistry()
        registry.register("agently", AgentlyProvider())
        registry.unregister("agently")
        assert registry.has("agently") is False

    def test_unregister_nonexistent_safe(self) -> None:
        """注销不存在的 Provider 不抛异常。"""
        registry = ProviderRegistry()
        registry.unregister("nonexistent")  # 不抛异常

    def test_registered(self) -> None:
        """registered 返回已注册名称列表。"""
        registry = ProviderRegistry()
        registry.register("agently", AgentlyProvider())
        registry.register("openai", OpenAIProvider())
        names = registry.registered()
        assert "agently" in names
        assert "openai" in names

    def test_clear(self) -> None:
        """clear 清空所有 Provider。"""
        registry = ProviderRegistry()
        registry.register("agently", AgentlyProvider())
        registry.clear()
        assert registry.registered() == []

    def test_case_insensitive(self) -> None:
        """名称大小写不敏感。"""
        registry = ProviderRegistry()
        registry.register("OpenAI", OpenAIProvider())
        assert registry.has("openai") is True
        assert registry.get("OPENAI") is not None


# ============================================================
# default_registry 测试
# ============================================================


class TestDefaultRegistry:
    """默认注册表测试。"""

    def test_contains_four_providers(self) -> None:
        """默认注册表应包含 4 个内置 Provider。"""
        registry = default_registry()
        assert registry.has("agently") is True
        assert registry.has("openai") is True
        assert registry.has("anthropic") is True
        assert registry.has("http") is True

    def test_provider_names(self) -> None:
        """各 Provider 的 name 属性正确。"""
        registry = default_registry()
        assert registry.get("agently").name == "agently"
        assert registry.get("openai").name == "openai"
        assert registry.get("anthropic").name == "anthropic"
        assert registry.get("http").name == "http"

    def test_default_registry_independent(self) -> None:
        """每次调用 default_registry 返回独立实例。"""
        r1 = default_registry()
        r2 = default_registry()
        assert r1 is not r2
        r1.clear()
        assert r2.has("agently") is True  # r2 不受影响


# ============================================================
# ModelProvider Protocol 测试
# ============================================================


class TestModelProviderProtocol:
    """ModelProvider Protocol 测试。"""

    def test_agently_is_model_provider(self) -> None:
        """AgentlyProvider 符合 ModelProvider Protocol。"""
        provider = AgentlyProvider()
        assert isinstance(provider, ModelProvider)

    def test_openai_is_model_provider(self) -> None:
        """OpenAIProvider 符合 ModelProvider Protocol。"""
        provider = OpenAIProvider()
        assert isinstance(provider, ModelProvider)

    def test_anthropic_is_model_provider(self) -> None:
        """AnthropicProvider 符合 ModelProvider Protocol。"""
        provider = AnthropicProvider()
        assert isinstance(provider, ModelProvider)

    def test_http_is_model_provider(self) -> None:
        """OpenAICompatibleProvider 符合 ModelProvider Protocol。"""
        provider = OpenAICompatibleProvider()
        assert isinstance(provider, ModelProvider)


# ============================================================
# AgentlyProvider 测试
# ============================================================


class TestAgentlyProvider:
    """AgentlyProvider 测试。"""

    def test_complete_success(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """成功调用返回原始结果。"""
        # mock Agently
        class _MockChain:
            def __init__(self) -> None:
                self._info: dict[str, Any] = {}
                self._instructions: list[str] = []
                self._output_schema: dict[str, Any] | None = None
                self._input_text: str = ""

            def info(self, data: dict[str, Any]) -> "_MockChain":
                self._info = data
                return self

            def instruct(self, items: list[str]) -> "_MockChain":
                self._instructions = items
                return self

            def output(self, schema: dict[str, Any]) -> "_MockChain":
                self._output_schema = schema
                return self

            def input(self, text: str) -> "_MockChain":
                self._input_text = text
                return self

            async def async_start(self) -> dict[str, Any]:
                return {"action": "test", "stop": False}

        class _MockAgently:
            @staticmethod
            def create_agent() -> _MockChain:
                return _MockChain()

        import sys
        monkeypatch.setitem(sys.modules, "agently", type("M", (), {"Agently": _MockAgently}))

        provider = AgentlyProvider()
        req = ModelRequest(
            input="测试输入",
            instructions=["指令1"],
            info={"key": "value"},
            output_schema={"action": "str"},
        )
        config = _make_model_config(provider="agently")
        result = _run(provider.complete(req, config))
        assert result == {"action": "test", "stop": False}

    def test_complete_without_optional_fields(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """无 info/instructions/output_schema 时仍可调用。"""
        class _MockChain:
            def info(self, data): return self
            def instruct(self, items): return self
            def output(self, schema): return self
            def input(self, text): return self
            async def async_start(self): return "纯文本结果"

        class _MockAgently:
            @staticmethod
            def create_agent(): return _MockChain()

        import sys
        monkeypatch.setitem(sys.modules, "agently", type("M", (), {"Agently": _MockAgently}))

        provider = AgentlyProvider()
        req = ModelRequest(input="简单请求")
        config = _make_model_config(provider="agently")
        result = _run(provider.complete(req, config))
        assert result == "纯文本结果"


# ============================================================
# OpenAIProvider 测试
# ============================================================


class TestOpenAIProvider:
    """OpenAIProvider 测试。"""

    def test_build_messages_with_instructions(self) -> None:
        """构造消息列表含 system 指令。"""
        req = ModelRequest(
            input="用户输入",
            instructions=["指令1", "指令2"],
            info={"project": "loom"},
        )
        messages = OpenAIProvider._build_messages(req)
        # 第一条应为 system
        assert messages[0]["role"] == "system"
        assert "指令1" in messages[0]["content"]
        assert "指令2" in messages[0]["content"]
        assert "project" in messages[0]["content"]
        # 最后一条应为 user
        assert messages[-1]["role"] == "user"
        assert messages[-1]["content"] == "用户输入"

    def test_build_messages_with_schema(self) -> None:
        """含 output_schema 时追加 JSON 提示。"""
        req = ModelRequest(
            input="请求",
            output_schema={"action": "str", "stop": "bool"},
        )
        messages = OpenAIProvider._build_messages(req)
        # 应有一条 system 消息含 JSON 提示
        schema_msg = [m for m in messages if m["role"] == "system"]
        assert len(schema_msg) >= 1
        assert "JSON" in schema_msg[0]["content"] or "json" in schema_msg[0]["content"]

    def test_extract_result_dict(self) -> None:
        """解析 JSON 结果。"""
        req = ModelRequest(input="请求", output_schema={"action": "str"})

        class _MockResponse:
            class choice:
                class message:
                    content = '{"action": "run"}'
            choices = [choice]

        result = OpenAIProvider._extract_result(_MockResponse, req)
        assert result == {"action": "run"}

    def test_extract_result_text(self) -> None:
        """无 schema 时返回纯文本。"""
        req = ModelRequest(input="请求")

        class _MockResponse:
            class choice:
                class message:
                    content = "纯文本"
            choices = [choice]

        result = OpenAIProvider._extract_result(_MockResponse, req)
        assert result == "纯文本"

    def test_extract_result_invalid_json(self) -> None:
        """JSON 解析失败时构造 fallback dict。"""
        req = ModelRequest(input="请求", output_schema={"action": "str"})

        class _MockResponse:
            class choice:
                class message:
                    content = "不是合法 JSON"
            choices = [choice]

        result = OpenAIProvider._extract_result(_MockResponse, req)
        # 解析失败时构造 fallback dict，缺失的 schema 字段用空串补齐
        assert isinstance(result, dict)
        assert result.get("action") == ""


# ============================================================
# AnthropicProvider 测试
# ============================================================


class TestAnthropicProvider:
    """AnthropicProvider 测试。"""

    def test_extract_result_dict(self) -> None:
        """解析 JSON 结果。"""
        req = ModelRequest(input="请求", output_schema={"action": "str"})

        class _MockResponse:
            content = [type("Block", (), {"text": '{"action": "run"}'})()]

        result = AnthropicProvider._extract_result(_MockResponse, req)
        assert result == {"action": "run"}

    def test_extract_result_text(self) -> None:
        """无 schema 时返回纯文本。"""
        req = ModelRequest(input="请求")

        class _MockResponse:
            content = [type("Block", (), {"text": "纯文本"})()]

        result = AnthropicProvider._extract_result(_MockResponse, req)
        assert result == "纯文本"

    def test_extract_result_empty_content(self) -> None:
        """空响应应抛出 RuntimeError（可能是 API Key 无效或服务异常）。"""
        req = ModelRequest(input="请求")

        class _MockResponse:
            content = []

        with pytest.raises(RuntimeError, match="无 content"):
            AnthropicProvider._extract_result(_MockResponse, req)


# ============================================================
# OpenAICompatibleProvider 测试
# ============================================================


class TestOpenAICompatibleProvider:
    """通用 HTTP Provider 测试。"""

    def test_build_payload_basic(self) -> None:
        """构造基本 payload。"""
        req = ModelRequest(input="用户输入", instructions=["指令1"])
        config = _make_model_config(provider="http", model="qwen-plus")
        payload = OpenAICompatibleProvider._build_payload(req, config)

        assert payload["model"] == "qwen-plus"
        assert len(payload["messages"]) >= 2
        assert payload["messages"][-1]["role"] == "user"
        assert payload["messages"][-1]["content"] == "用户输入"

    def test_build_payload_with_schema(self) -> None:
        """含 output_schema 时设置 response_format。"""
        req = ModelRequest(
            input="请求",
            output_schema={"action": "str"},
        )
        config = _make_model_config(provider="http")
        payload = OpenAICompatibleProvider._build_payload(req, config)

        assert payload["response_format"] == {"type": "json_object"}

    def test_build_payload_with_tools(self) -> None:
        """含 tools 时设置 tools 字段。"""
        req = ModelRequest(
            input="请求",
            tools=[{"type": "function", "function": {"name": "shell"}}],
        )
        config = _make_model_config(provider="http")
        payload = OpenAICompatibleProvider._build_payload(req, config)

        assert "tools" in payload
        assert len(payload["tools"]) == 1

    def test_url_construction_with_v1(self) -> None:
        """base_url 含 /v1 时直接追加 /chat/completions。"""
        # 通过 mock urlopen 验证 URL
        captured_url = []

        class _MockResponse:
            def read(self) -> bytes:
                return json.dumps({
                    "choices": [{"message": {"content": "ok"}}]
                }).encode("utf-8")
            def __enter__(self): return self
            def __exit__(self, *args): pass

        def _mock_urlopen(request, timeout=None):
            captured_url.append(request.full_url)
            return _MockResponse()

        import src.model.providers.http_provider as http_module
        original_urlopen = http_module.urlopen
        http_module.urlopen = _mock_urlopen
        try:
            provider = OpenAICompatibleProvider()
            req = ModelRequest(input="测试")
            config = _make_model_config(
                provider="http",
                base_url="https://api.test.com/v1",
            )
            result = _run(provider.complete(req, config))
            assert len(captured_url) == 1
            assert captured_url[0] == "https://api.test.com/v1/chat/completions"
            assert result == "ok"
        finally:
            http_module.urlopen = original_urlopen

    def test_url_construction_without_v1(self) -> None:
        """base_url 不含 /v1 时追加 /v1/chat/completions。"""
        captured_url = []

        class _MockResponse:
            def read(self) -> bytes:
                return json.dumps({
                    "choices": [{"message": {"content": "ok"}}]
                }).encode("utf-8")
            def __enter__(self): return self
            def __exit__(self, *args): pass

        def _mock_urlopen(request, timeout=None):
            captured_url.append(request.full_url)
            return _MockResponse()

        import src.model.providers.http_provider as http_module
        original_urlopen = http_module.urlopen
        http_module.urlopen = _mock_urlopen
        try:
            provider = OpenAICompatibleProvider()
            req = ModelRequest(input="测试")
            config = _make_model_config(
                provider="http",
                base_url="https://api.test.com",
            )
            _run(provider.complete(req, config))
            assert captured_url[0] == "https://api.test.com/v1/chat/completions"
        finally:
            http_module.urlopen = original_urlopen

    def test_url_construction_with_full_path(self) -> None:
        """base_url 已含 /chat/completions 时不重复追加。"""
        captured_url = []

        class _MockResponse:
            def read(self) -> bytes:
                return json.dumps({
                    "choices": [{"message": {"content": "ok"}}]
                }).encode("utf-8")
            def __enter__(self): return self
            def __exit__(self, *args): pass

        def _mock_urlopen(request, timeout=None):
            captured_url.append(request.full_url)
            return _MockResponse()

        import src.model.providers.http_provider as http_module
        original_urlopen = http_module.urlopen
        http_module.urlopen = _mock_urlopen
        try:
            provider = OpenAICompatibleProvider()
            req = ModelRequest(input="测试")
            config = _make_model_config(
                provider="http",
                base_url="https://api.test.com/v1/chat/completions",
            )
            _run(provider.complete(req, config))
            assert captured_url[0] == "https://api.test.com/v1/chat/completions"
        finally:
            http_module.urlopen = original_urlopen

    def test_complete_returns_dict_for_schema(self) -> None:
        """含 output_schema 时返回解析后的 dict。"""
        class _MockResponse:
            def read(self) -> bytes:
                return json.dumps({
                    "choices": [{"message": {"content": '{"action": "run"}'}}]
                }).encode("utf-8")
            def __enter__(self): return self
            def __exit__(self, *args): pass

        def _mock_urlopen(request, timeout=None):
            return _MockResponse()

        import src.model.providers.http_provider as http_module
        original_urlopen = http_module.urlopen
        http_module.urlopen = _mock_urlopen
        try:
            provider = OpenAICompatibleProvider()
            req = ModelRequest(
                input="请求",
                output_schema={"action": "str"},
            )
            config = _make_model_config(provider="http")
            result = _run(provider.complete(req, config))
            assert result == {"action": "run"}
        finally:
            http_module.urlopen = original_urlopen

    def test_complete_raises_on_empty_base_url(self) -> None:
        """base_url 为空时抛 ValueError。"""
        provider = OpenAICompatibleProvider()
        req = ModelRequest(input="请求")
        config = _make_model_config(provider="http", base_url="")
        with pytest.raises(ValueError, match="base_url"):
            _run(provider.complete(req, config))

    def test_complete_raises_on_http_error(self) -> None:
        """HTTPError 转为 RuntimeError。"""
        def _mock_urlopen(request, timeout=None):
            raise HTTPError(request.full_url, 401, "Unauthorized", {}, None)

        import src.model.providers.http_provider as http_module
        original_urlopen = http_module.urlopen
        http_module.urlopen = _mock_urlopen
        try:
            provider = OpenAICompatibleProvider()
            req = ModelRequest(input="请求")
            config = _make_model_config(provider="http")
            with pytest.raises(RuntimeError, match="HTTP 401"):
                _run(provider.complete(req, config))
        finally:
            http_module.urlopen = original_urlopen

    def test_complete_raises_on_url_error(self) -> None:
        """URLError 转为 RuntimeError。"""
        def _mock_urlopen(request, timeout=None):
            raise URLError("connection refused")

        import src.model.providers.http_provider as http_module
        original_urlopen = http_module.urlopen
        http_module.urlopen = _mock_urlopen
        try:
            provider = OpenAICompatibleProvider()
            req = ModelRequest(input="请求")
            config = _make_model_config(provider="http")
            with pytest.raises(RuntimeError, match="网络错误"):
                _run(provider.complete(req, config))
        finally:
            http_module.urlopen = original_urlopen

    def test_http_post_sends_bearer_auth(self) -> None:
        """HTTP 请求应携带 Bearer 鉴权。"""
        captured_headers = {}

        class _MockResponse:
            def read(self) -> bytes:
                return json.dumps({
                    "choices": [{"message": {"content": "ok"}}]
                }).encode("utf-8")
            def __enter__(self): return self
            def __exit__(self, *args): pass

        def _mock_urlopen(request, timeout=None):
            captured_headers["Authorization"] = request.headers.get("Authorization")
            captured_headers["Content-Type"] = request.headers.get("Content-type")
            return _MockResponse()

        import src.model.providers.http_provider as http_module
        original_urlopen = http_module.urlopen
        http_module.urlopen = _mock_urlopen
        try:
            provider = OpenAICompatibleProvider()
            req = ModelRequest(input="测试")
            config = _make_model_config(provider="http", api_key="sk-test-123")
            _run(provider.complete(req, config))
            assert captured_headers["Authorization"] == "Bearer sk-test-123"
            assert "application/json" in captured_headers["Content-Type"]
        finally:
            http_module.urlopen = original_urlopen


# ============================================================
# ModelClient 多 Provider 集成测试
# ============================================================


class TestModelClientMultiProvider:
    """ModelClient 多 Provider 集成测试。"""

    def test_unknown_provider_returns_invalid(self) -> None:
        """未知 Provider 返回 is_valid=False。"""
        config = _make_app_config(provider="unknown_provider")
        # 使用空 registry
        registry = ProviderRegistry()
        # patch configure_agently 避免真实调用
        import src.model.client as client_module
        original_configure = client_module.configure_agently
        client_module.configure_agently = lambda *_: None
        try:
            client = ModelClient(config, registry=registry)
            req = ModelRequest(input="测试")
            resp = _run(client.request(req))
            assert resp.is_valid is False
            assert "未注册" in (resp.error or "")
        finally:
            client_module.configure_agently = original_configure

    def test_custom_provider_injection(self) -> None:
        """注入自定义 Provider。"""
        class _CustomProvider:
            name = "custom"

            async def complete(self, req, config):
                return {"custom_result": "ok"}

        config = _make_app_config(provider="custom")
        registry = ProviderRegistry()
        registry.register("custom", _CustomProvider())

        import src.model.client as client_module
        original_configure = client_module.configure_agently
        client_module.configure_agently = lambda *_: None
        try:
            client = ModelClient(config, registry=registry)
            req = ModelRequest(input="测试")
            resp = _run(client.request(req))
            assert resp.is_valid is True
            assert resp.content == {"custom_result": "ok"}
        finally:
            client_module.configure_agently = original_configure

    def test_secondary_model_routing(self) -> None:
        """副模型路由：model_role=secondary 时使用副模型 Provider。"""
        class _StubProvider:
            name = "stub"

            async def complete(self, req, config):
                return {"model_name": config.model, "role": config.name}

        primary_config = _make_model_config(
            provider="stub", name="primary", model="primary-model"
        )
        secondary_config = _make_model_config(
            provider="stub", name="secondary", model="secondary-model"
        )
        app_config = AppConfig(
            primary_model=primary_config,
            secondary_model=secondary_config,
            retry=RetryConfig(max_attempts=1),
        )
        registry = ProviderRegistry()
        registry.register("stub", _StubProvider())

        import src.model.client as client_module
        original_configure = client_module.configure_agently
        client_module.configure_agently = lambda *_: None
        try:
            client = ModelClient(app_config, registry=registry)

            # 主模型
            req_primary = ModelRequest(input="主任务", model_role="primary")
            resp_primary = _run(client.request(req_primary))
            assert resp_primary.content["model_name"] == "primary-model"

            # 副模型
            req_secondary = ModelRequest(input="副任务", model_role="secondary")
            resp_secondary = _run(client.request(req_secondary))
            assert resp_secondary.content["model_name"] == "secondary-model"
        finally:
            client_module.configure_agently = original_configure

    def test_default_registry_used_when_none(self) -> None:
        """registry=None 时使用默认注册表。"""
        config = _make_app_config(provider="agently")
        import src.model.client as client_module
        original_configure = client_module.configure_agently
        client_module.configure_agently = lambda *_: None
        try:
            client = ModelClient(config)
            assert client.registry.has("agently") is True
            assert client.registry.has("openai") is True
            assert client.registry.has("anthropic") is True
            assert client.registry.has("http") is True
        finally:
            client_module.configure_agently = original_configure

    def test_provider_error_returns_invalid(self) -> None:
        """Provider 抛异常时返回 is_valid=False。"""
        class _ErrorProvider:
            name = "error"

            async def complete(self, req, config):
                raise RuntimeError("provider 调用失败")

        config = _make_app_config(provider="error", max_attempts=1)
        registry = ProviderRegistry()
        registry.register("error", _ErrorProvider())

        import src.model.client as client_module
        original_configure = client_module.configure_agently
        client_module.configure_agently = lambda *_: None
        try:
            client = ModelClient(config, registry=registry)
            req = ModelRequest(input="测试")
            resp = _run(client.request(req))
            assert resp.is_valid is False
            assert "provider 调用失败" in (resp.error or "")
        finally:
            client_module.configure_agently = original_configure


# ============================================================
# 国产大模型配置示例测试
# ============================================================


class TestChineseModelConfigs:
    """国产大模型配置示例测试（验证 ModelConfig 可正确构造）。"""

    def test_qwen_config(self) -> None:
        """通义千问配置。"""
        config = ModelConfig(
            provider="http",
            name="qwen",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            api_key="sk-qwen-xxx",
            model="qwen-plus",
        )
        assert config.provider == "http"
        assert "dashscope" in config.base_url
        assert config.model == "qwen-plus"

    def test_glm_config(self) -> None:
        """智谱 GLM 配置。"""
        config = ModelConfig(
            provider="http",
            name="glm",
            base_url="https://open.bigmodel.cn/api/paas/v4",
            api_key="xxx.xxx",
            model="glm-4",
        )
        assert config.provider == "http"
        assert "bigmodel" in config.base_url

    def test_kimi_config(self) -> None:
        """月之暗面 Kimi 配置。"""
        config = ModelConfig(
            provider="http",
            name="kimi",
            base_url="https://api.moonshot.cn/v1",
            api_key="sk-kimi-xxx",
            model="moonshot-v1-8k",
        )
        assert config.provider == "http"
        assert "moonshot" in config.base_url

    def test_openai_config(self) -> None:
        """OpenAI GPT 配置。"""
        config = ModelConfig(
            provider="openai",
            name="gpt",
            base_url="https://api.openai.com/v1",
            api_key="sk-openai-xxx",
            model="gpt-4",
        )
        assert config.provider == "openai"
        assert config.model == "gpt-4"

    def test_anthropic_config(self) -> None:
        """Anthropic Claude 配置。"""
        config = ModelConfig(
            provider="anthropic",
            name="claude",
            base_url="https://api.anthropic.com",
            api_key="sk-ant-xxx",
            model="claude-3-opus",
        )
        assert config.provider == "anthropic"
        assert "claude" in config.model

    def test_local_vllm_config(self) -> None:
        """本地 vLLM 配置。"""
        config = ModelConfig(
            provider="http",
            name="vllm",
            base_url="http://localhost:8000/v1",
            api_key="EMPTY",
            model="meta-llama/Llama-3-8B-Instruct",
        )
        assert config.provider == "http"
        assert "localhost" in config.base_url
