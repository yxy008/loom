"""ModelClient 与重试逻辑测试用例。

覆盖 src/model/client.py：
- is_transient_error：瞬态错误标记匹配逻辑
- run_with_retry：成功、重试后成功、非瞬态错误直接抛出、达到上限抛出
- ModelClient.request：成功路径返回 is_valid=True；失败路径返回 is_valid=False

设计原则：
- 不调用真实模型，通过 monkeypatch 替换 Agently.create_agent 与 configure_agently
- 异步测试用 asyncio.run 包裹，避免引入 pytest-asyncio 依赖
- 时间相关 sleep 被 monkeypatch 跳过，保证测试快速且确定性
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from src.config.settings import AppConfig, ModelConfig, RetryConfig
from src.model.client import ModelClient, is_transient_error, run_with_retry
from src.model.types import ModelRequest, ModelResponse


async def _noop_sleep(_delay: float = 0) -> None:
    """测试用 no-op sleep，替代 asyncio.sleep 避免等待。"""
    return None


# ============================================================
# 测试夹具
# ============================================================


def _make_config(
    *,
    max_attempts: int = 4,
    base_delay: float = 2.0,
) -> AppConfig:
    """构造用于测试的 AppConfig，不触发 configure_agently。"""
    primary = ModelConfig(
        name="primary",
        base_url="https://api.test.com/v1",
        api_key="test-key",
        model="test-model",
    )
    return AppConfig(
        primary_model=primary,
        retry=RetryConfig(
            max_attempts=max_attempts,
            base_delay=base_delay,
        ),
    )


# ============================================================
# is_transient_error 测试
# ============================================================


def test_is_transient_error_matches_markers() -> None:
    """命中任一瞬态错误标记应返回 True。"""
    config = _make_config()
    assert is_transient_error(RuntimeError("HTTP 503 error"), config.retry) is True
    assert is_transient_error(RuntimeError("Service is too busy"), config.retry) is True
    assert (
        is_transient_error(RuntimeError("service_unavailable"), config.retry) is True
    )
    assert (
        is_transient_error(
            RuntimeError("Expected response header Content-Type"), config.retry
        )
        is True
    )
    assert (
        is_transient_error(
            RuntimeError("transient_model_parse_failed: bad output"), config.retry
        )
        is True
    )


def test_is_transient_error_does_not_match_normal_errors() -> None:
    """非瞬态错误标记的异常应返回 False。"""
    config = _make_config()
    assert is_transient_error(ValueError("invalid argument"), config.retry) is False
    assert is_transient_error(RuntimeError("auth failed"), config.retry) is False
    assert is_transient_error(KeyError("missing"), config.retry) is False


# ============================================================
# run_with_retry 测试
# ============================================================


def _run(coro: Any) -> Any:
    """用 asyncio.run 执行协程，避免引入 pytest-asyncio。"""
    return asyncio.run(coro)


def test_run_with_retry_returns_on_first_success() -> None:
    """首次调用成功时应直接返回结果，不进行重试。"""
    config = _make_config()
    call_count = 0

    async def call() -> str:
        nonlocal call_count
        call_count += 1
        return "ok"

    result = _run(run_with_retry(call, config.retry))
    assert result == "ok"
    assert call_count == 1


def test_run_with_retry_recovers_after_transient_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """瞬态错误应触发重试，最终成功后返回结果。"""
    # 跳过 sleep，避免测试变慢
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)

    config = _make_config(max_attempts=4)
    attempts = 0

    async def call() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RuntimeError("503 Service is too busy")
        return "recovered"

    result = _run(run_with_retry(call, config.retry))
    assert result == "recovered"
    assert attempts == 3


def test_run_with_retry_raises_immediately_on_non_transient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非瞬态错误应立即抛出，不触发重试。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)

    config = _make_config(max_attempts=4)
    attempts = 0

    async def call() -> str:
        nonlocal attempts
        attempts += 1
        raise ValueError("invalid argument")

    with pytest.raises(ValueError, match="invalid argument"):
        _run(run_with_retry(call, config.retry))
    assert attempts == 1


def test_run_with_retry_exhausts_attempts_on_persistent_transient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """持续瞬态错误应重试到 max_attempts，最后一次抛出原始异常。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)

    config = _make_config(max_attempts=3)
    attempts = 0

    async def call() -> str:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("503 Service is too busy")

    with pytest.raises(RuntimeError, match="503"):
        _run(run_with_retry(call, config.retry))
    assert attempts == 3


# ============================================================
# ModelClient 测试
# ============================================================


def test_model_client_request_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功调用应返回 is_valid=True 的 ModelResponse，并携带 raw。"""
    config = _make_config()

    # 替换 configure_agently，避免触发真实配置
    monkeypatch.setattr(
        "src.model.client.configure_agently", lambda *_: None
    )

    # 构造 mock agent，模拟 Agently 链式调用
    class _MockChain:
        def __init__(self) -> None:
            self._info: dict[str, Any] = {}
            self._instructions: list[str] = []
            self._output_schema: dict[str, Any] | None = None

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
            return {"action": "run_tests", "stop": False}

    class _MockAgently:
        @staticmethod
        def create_agent() -> _MockChain:
            return _MockChain()

    # patch agently 模块在 client.py 内的导入位置
    import sys

    monkeypatch.setitem(sys.modules, "agently", type("M", (), {"Agently": _MockAgently}))

    client = ModelClient(config)
    req = ModelRequest(
        input="决定下一步",
        instructions=["优先选择最小步骤"],
        info={"project": "loom"},
        output_schema={"action": "str", "stop": "bool"},
    )
    resp = _run(client.request(req))

    assert isinstance(resp, ModelResponse)
    assert resp.is_valid is True
    assert resp.error is None
    assert resp.content == {"action": "run_tests", "stop": False}
    assert resp.raw == {"action": "run_tests", "stop": False}


def test_model_client_request_returns_invalid_on_validation_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型返回结构不合规时应触发瞬态错误标记，最终返回 is_valid=False。"""
    config = _make_config(max_attempts=2)
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    monkeypatch.setattr("src.model.client.configure_agently", lambda *_: None)

    class _MockChain:
        def info(self, data: dict[str, Any]) -> "_MockChain":
            return self

        def instruct(self, items: list[str]) -> "_MockChain":
            return self

        def output(self, schema: dict[str, Any]) -> "_MockChain":
            return self

        def input(self, text: str) -> "_MockChain":
            return self

        async def async_start(self) -> dict[str, Any]:
            # 缺少 'stop' 字段，应被 _validate_result 判为无效
            return {"action": "run_tests"}

    class _MockAgently:
        @staticmethod
        def create_agent() -> _MockChain:
            return _MockChain()

    import sys

    monkeypatch.setitem(sys.modules, "agently", type("M", (), {"Agently": _MockAgently}))

    client = ModelClient(config)
    req = ModelRequest(
        input="决定下一步",
        output_schema={"action": "str", "stop": "bool"},
    )
    resp = _run(client.request(req))

    assert resp.is_valid is False
    assert resp.content is None
    assert resp.error is not None
    # 错误信息应含瞬态错误标记，表明是结构校验失败
    assert "transient_model_parse_failed" in resp.error


def test_model_client_request_returns_invalid_on_agently_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Agently 抛出非瞬态错误时，应被捕获并返回 is_valid=False。"""
    config = _make_config()
    monkeypatch.setattr("src.model.client.configure_agently", lambda *_: None)

    class _MockChain:
        def info(self, data: dict[str, Any]) -> "_MockChain":
            return self

        def instruct(self, items: list[str]) -> "_MockChain":
            return self

        def output(self, schema: dict[str, Any]) -> "_MockChain":
            return self

        def input(self, text: str) -> "_MockChain":
            return self

        async def async_start(self) -> dict[str, Any]:
            raise RuntimeError("authentication failed: invalid api key")

    class _MockAgently:
        @staticmethod
        def create_agent() -> _MockChain:
            return _MockChain()

    import sys

    monkeypatch.setitem(sys.modules, "agently", type("M", (), {"Agently": _MockAgently}))

    client = ModelClient(config)
    req = ModelRequest(input="决定下一步")
    resp = _run(client.request(req))

    assert resp.is_valid is False
    assert resp.content is None
    assert resp.error is not None
    assert "authentication failed" in resp.error


def test_model_client_validate_result_without_schema() -> None:
    """未指定 output_schema 时，_validate_result 应直接通过。"""
    config = _make_config()
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr("src.model.client.configure_agently", lambda *_: None)
    try:
        client = ModelClient(config)
        req = ModelRequest(input="开放式生成")
        # 任意类型的结果都应通过校验
        assert client._validate_result("一段文本", req) is True
        assert client._validate_result({"any": "thing"}, req) is True
        assert client._validate_result([1, 2, 3], req) is True
    finally:
        monkeypatch.undo()


def test_model_client_validate_result_with_schema() -> None:
    """指定 output_schema 时，_validate_result 应检查顶层字段存在性。"""
    config = _make_config()
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr("src.model.client.configure_agently", lambda *_: None)
    try:
        client = ModelClient(config)
        req = ModelRequest(
            input="决定下一步",
            output_schema={"action": "str", "stop": "bool"},
        )
        # dict 且包含全部字段：通过
        assert client._validate_result({"action": "x", "stop": True}, req) is True
        # dict 但缺少字段：不通过
        assert client._validate_result({"action": "x"}, req) is False
        # 非 dict：不通过
        assert client._validate_result("text", req) is False
        assert client._validate_result(None, req) is False
    finally:
        monkeypatch.undo()
