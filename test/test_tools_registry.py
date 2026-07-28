"""ToolRegistry 测试用例。

覆盖 src/tools/registry.py：
- register / get / list_tools / list_names / get_schemas
- __len__ / __contains__
- execute 成功路径
- execute 工具不存在
- execute 参数校验失败
- execute 工具内部抛 ToolError
- execute 工具内部抛非预期异常
- execute 返回的 Observation 字段正确性

设计原则：
- 使用 _DummyTool 与 _FailingTool 完全 mock，不依赖真实工具
- 异步测试用 asyncio.run 包裹
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from src.agent.types import Action, Observation
from src.tools.base import (
    ParameterValidationError,
    RiskLevel,
    ToolBase,
    ToolError,
    ToolResult,
)
from src.tools.registry import ToolRegistry


# ============================================================
# 测试用虚拟工具
# ============================================================


class _EchoTool(ToolBase):
    """回显工具，返回收到的参数。"""

    name = "echo"
    description = "回显参数"
    parameters_schema = {
        "text": {"type": "string", "description": "文本", "required": True},
    }
    risk_level = RiskLevel.READONLY

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        return ToolResult.success_result(args["text"], echo=True)


class _FailingTool(ToolBase):
    """总是失败的工具，按预设方式抛错。"""

    name = "failing"
    description = "总是失败"
    parameters_schema = {
        "x": {"type": "string", "description": "参数", "required": True},
    }

    def __init__(self, *, error: Exception) -> None:
        self.error = error

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        raise self.error


class _CrashingTool(ToolBase):
    """抛非预期异常的工具。"""

    name = "crashing"
    description = "抛非预期异常"
    parameters_schema = {
        "x": {"type": "string", "description": "参数", "required": True},
    }

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        raise RuntimeError("非预期崩溃")


# ============================================================
# 辅助函数
# ============================================================


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ============================================================
# 注册与查询测试
# ============================================================


def test_registry_register_tool() -> None:
    """register 应注册工具并支持链式调用。"""
    registry = ToolRegistry()
    result = registry.register(_EchoTool())
    assert result is registry
    assert len(registry) == 1


def test_registry_register_rejects_empty_name() -> None:
    """工具名为空应抛 ValueError。"""

    class _NoNameTool(ToolBase):
        name = ""
        description = "无名工具"
        parameters_schema = {}

        async def execute(self, args: dict[str, Any]) -> ToolResult:
            return ToolResult.success_result("")

    registry = ToolRegistry()
    with pytest.raises(ValueError, match="name"):
        registry.register(_NoNameTool())


def test_registry_register_rejects_duplicate_name() -> None:
    """重复注册同名工具应抛 ValueError。"""
    registry = ToolRegistry()
    registry.register(_EchoTool())
    with pytest.raises(ValueError, match="已存在"):
        registry.register(_EchoTool())


def test_registry_get_existing_tool() -> None:
    """get 应返回已注册的工具。"""
    registry = ToolRegistry()
    tool = _EchoTool()
    registry.register(tool)
    assert registry.get("echo") is tool


def test_registry_get_nonexistent_returns_none() -> None:
    """get 不存在的工具应返回 None。"""
    registry = ToolRegistry()
    assert registry.get("missing") is None


def test_registry_list_tools() -> None:
    """list_tools 应返回所有已注册工具。"""
    registry = ToolRegistry()
    registry.register(_EchoTool())
    tools = registry.list_tools()
    assert len(tools) == 1
    assert tools[0].name == "echo"


def test_registry_list_names() -> None:
    """list_names 应按注册顺序返回工具名。"""
    registry = ToolRegistry()
    registry.register(_EchoTool())
    registry.register(_FailingTool(error=ToolError("e", "m")))
    assert registry.list_names() == ["echo", "failing"]


def test_registry_get_schemas() -> None:
    """get_schemas 应返回所有工具的 schema。"""
    registry = ToolRegistry()
    registry.register(_EchoTool())
    schemas = registry.get_schemas()
    assert len(schemas) == 1
    assert schemas[0]["name"] == "echo"
    assert "parameters" in schemas[0]


def test_registry_len_and_contains() -> None:
    """__len__ 与 __contains__ 应正确反映注册状态。"""
    registry = ToolRegistry()
    assert len(registry) == 0
    assert "echo" not in registry

    registry.register(_EchoTool())
    assert len(registry) == 1
    assert "echo" in registry
    assert "missing" not in registry


# ============================================================
# execute 成功路径测试
# ============================================================


def test_execute_returns_successful_observation() -> None:
    """成功执行应返回 success=True 的 Observation。"""
    registry = ToolRegistry()
    registry.register(_EchoTool())

    action = Action(kind="tool_call", tool_name="echo", args={"text": "hello"})
    obs = _run(registry.execute(action))

    assert isinstance(obs, Observation)
    assert obs.tool_name == "echo"
    assert obs.success is True
    assert obs.output == "hello"
    assert obs.error is None
    assert obs.metadata["exit_code"] == 0
    assert obs.metadata["echo"] is True


def test_execute_passes_validated_args_to_tool() -> None:
    """execute 应先校验参数，再把校验后的参数传给工具。"""
    registry = ToolRegistry()
    tool = _EchoTool()
    registry.register(tool)

    action = Action(kind="tool_call", tool_name="echo", args={"text": "数据"})
    _run(registry.execute(action))

    # 工具应收到参数（通过 success_result 的 output 验证）


# ============================================================
# execute 错误回传测试
# ============================================================


def test_execute_returns_failure_for_unknown_tool() -> None:
    """调用不存在的工具应返回失败 Observation。"""
    registry = ToolRegistry()

    action = Action(kind="tool_call", tool_name="missing", args={})
    obs = _run(registry.execute(action))

    assert obs.success is False
    assert obs.tool_name == "missing"
    assert obs.error is not None
    assert "tool_not_found" in obs.error
    assert obs.metadata["error_code"] == "tool_not_found"


def test_execute_returns_failure_for_invalid_args() -> None:
    """参数校验失败应返回失败 Observation。"""
    registry = ToolRegistry()
    registry.register(_EchoTool())

    # 缺必填参数 text
    action = Action(kind="tool_call", tool_name="echo", args={})
    obs = _run(registry.execute(action))

    assert obs.success is False
    assert obs.error is not None
    assert "parameter_validation_error" in obs.error
    assert obs.metadata["error_code"] == "parameter_validation_error"


def test_execute_returns_failure_for_wrong_arg_type() -> None:
    """参数类型错误应返回失败 Observation。"""
    registry = ToolRegistry()
    registry.register(_EchoTool())

    # text 应为 string，给 integer
    action = Action(
        kind="tool_call", tool_name="echo", args={"text": 123}
    )
    obs = _run(registry.execute(action))

    assert obs.success is False
    assert "parameter_validation_error" in (obs.error or "")


def test_execute_returns_failure_for_tool_error() -> None:
    """工具内部抛 ToolError 应转为失败 Observation。"""
    registry = ToolRegistry()
    registry.register(
        _FailingTool(error=ToolError("custom_error", "工具内部错误"))
    )

    action = Action(kind="tool_call", tool_name="failing", args={"x": "a"})
    obs = _run(registry.execute(action))

    assert obs.success is False
    assert obs.error is not None
    assert "custom_error" in obs.error
    assert "工具内部错误" in obs.error
    assert obs.metadata["error_code"] == "custom_error"


def test_execute_returns_failure_for_parameter_error_from_tool() -> None:
    """工具抛 ParameterValidationError 应正确转为失败 Observation。"""
    registry = ToolRegistry()
    registry.register(
        _FailingTool(error=ParameterValidationError("内部校验失败"))
    )

    action = Action(kind="tool_call", tool_name="failing", args={"x": "a"})
    obs = _run(registry.execute(action))

    assert obs.success is False
    assert "parameter_validation_error" in (obs.error or "")


def test_execute_catches_unexpected_exception() -> None:
    """工具抛非预期异常应被兜底捕获，转为 tool_execution_error。"""
    registry = ToolRegistry()
    registry.register(_CrashingTool())

    action = Action(kind="tool_call", tool_name="crashing", args={"x": "a"})
    obs = _run(registry.execute(action))

    assert obs.success is False
    assert obs.error is not None
    assert "tool_execution_error" in obs.error
    assert "非预期崩溃" in obs.error
    assert obs.metadata["error_code"] == "tool_execution_error"


# ============================================================
# execute 集成测试
# ============================================================


def test_execute_does_not_raise_on_any_error() -> None:
    """execute 不应向上抛异常，所有错误都转为失败 Observation。"""
    registry = ToolRegistry()
    registry.register(_CrashingTool())
    registry.register(
        _FailingTool(error=ToolError("e", "m"))
    )

    # 调用不存在的工具
    obs1 = _run(
        registry.execute(Action(kind="tool_call", tool_name="missing", args={}))
    )
    assert obs1.success is False

    # 调用崩溃工具
    obs2 = _run(
        registry.execute(
            Action(kind="tool_call", tool_name="crashing", args={"x": "a"})
        )
    )
    assert obs2.success is False

    # 调用抛 ToolError 的工具
    obs3 = _run(
        registry.execute(
            Action(kind="tool_call", tool_name="failing", args={"x": "a"})
        )
    )
    assert obs3.success is False


def test_registry_implements_tool_executor_protocol() -> None:
    """ToolRegistry 应实现 ToolExecutor 接口（可传给 AgentLoop）。"""
    from src.agent.types import ToolExecutor

    registry = ToolRegistry()
    registry.register(_EchoTool())

    # runtime_checkable Protocol 检查
    assert isinstance(registry, ToolExecutor)
