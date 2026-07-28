"""ModelRequest / ModelResponse 数据结构测试用例。

覆盖 src/model/types.py：
- 默认值是否符合设计（容器字段使用空集合而非 None）
- 自定义值是否被正确保留
- 字段语义是否对齐 Agently 的 info / input / instruct / output 链式调用
"""

from __future__ import annotations

from src.model.types import ModelRequest, ModelResponse


# ============================================================
# ModelRequest 默认值测试
# ============================================================


def test_model_request_defaults() -> None:
    """ModelRequest 仅给定 input 时，其余字段应使用空容器而非 None。"""
    req = ModelRequest(input="帮我修这段代码")
    assert req.input == "帮我修这段代码"
    # 容器字段必须是独立实例，不能共享或为 None
    assert req.instructions == []
    assert req.info == {}
    assert req.tools == []
    assert req.output_schema is None
    assert req.model_role == "primary"


def test_model_request_default_fields_are_independent() -> None:
    """两个 ModelRequest 实例的默认 list/dict 不应共享底层对象。"""
    req_a = ModelRequest(input="a")
    req_b = ModelRequest(input="b")
    req_a.instructions.append("规则1")
    req_a.info["k"] = "v"
    # 修改 a 不应影响 b 的默认字段
    assert req_b.instructions == []
    assert req_b.info == {}


# ============================================================
# ModelRequest 自定义值测试
# ============================================================


def test_model_request_custom_values() -> None:
    """ModelRequest 应保留所有自定义字段，包括 schema 和 tools。"""
    schema = {"决策": "str", "参数": "dict"}
    tools = [{"name": "shell", "schema": {}}]
    req = ModelRequest(
        input="运行测试",
        instructions=["先做静态检查", "再做单元测试"],
        info={"project": "loom", "step": 2},
        output_schema=schema,
        tools=tools,
        model_role="secondary",
    )
    assert req.input == "运行测试"
    assert req.instructions == ["先做静态检查", "再做单元测试"]
    assert req.info == {"project": "loom", "step": 2}
    assert req.output_schema is schema
    assert req.tools is tools
    assert req.model_role == "secondary"


def test_model_request_supports_structured_output() -> None:
    """output_schema 字段应能承载结构化输出 schema（对齐 spec 的结构化决策场景）。"""
    req = ModelRequest(
        input="决定下一步",
        output_schema={
            "action": "str",
            "tool_name": "str",
            "args": "dict",
            "stop": "bool",
        },
    )
    assert req.output_schema is not None
    assert "action" in req.output_schema
    assert "stop" in req.output_schema


def test_model_request_supports_function_calling() -> None:
    """tools 字段应能承载 Function Calling 工具定义。"""
    req = ModelRequest(
        input="读取 config 文件",
        tools=[
            {
                "name": "read_file",
                "description": "读取文件内容",
                "parameters": {"path": "str"},
            }
        ],
    )
    assert len(req.tools) == 1
    assert req.tools[0]["name"] == "read_file"


# ============================================================
# ModelResponse 默认值测试
# ============================================================


def test_model_response_defaults() -> None:
    """ModelResponse 仅给定 content 时，默认应为有效响应。"""
    resp = ModelResponse(content={"action": "done"})
    assert resp.content == {"action": "done"}
    assert resp.is_valid is True
    assert resp.error is None
    assert resp.raw is None


# ============================================================
# ModelResponse 自定义值测试
# ============================================================


def test_model_response_success() -> None:
    """成功响应应同时携带 content 与 raw。"""
    raw = {"action": "done", "_meta": {"tokens": 10}}
    resp = ModelResponse(content={"action": "done"}, is_valid=True, raw=raw)
    assert resp.is_valid is True
    assert resp.error is None
    assert resp.raw is raw


def test_model_response_failure() -> None:
    """失败响应应标记 is_valid=False 并附带错误信息，不应抛异常。"""
    resp = ModelResponse(
        content=None,
        is_valid=False,
        error="transient_model_parse_failed: invalid structure",
    )
    assert resp.is_valid is False
    assert resp.content is None
    assert resp.error is not None
    assert "transient_model_parse_failed" in resp.error
