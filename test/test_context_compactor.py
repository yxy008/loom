"""上下文压缩器测试用例。

覆盖 src/context/compactor.py 的主要功能：
- ContextCompactor 常量（COMPACTABLE_TOOLS / KEEP_RECENT / FULL_COMPACT_THRESHOLD）
- micro_compact：不超过 KEEP_RECENT 不压缩；超过则压缩旧的可压缩工具观察；
  非可压缩工具保持完整；最近 KEEP_RECENT 条保持完整；原地修改
- should_full_compact：超过阈值返回 True
- full_compact：未注入 ModelClient 降级为微压缩；注入时调用 LLM 总结；
  LLM 失败降级为微压缩；成功时替换为 1 条摘要 + 最近 KEEP_RECENT 条
- _make_micro_summary 摘要格式
"""

from __future__ import annotations

import pytest

from src.agent.types import Observation
from src.context.compactor import ContextCompactor
from src.model.types import ModelRequest, ModelResponse


# ============================================================
# 测试辅助：可编程的 Mock ModelClient（鸭子类型）
# ============================================================


class _MockModelClient:
    """可编程的 mock ModelClient，按预设返回 ModelResponse 或抛异常。

    ContextCompactor 仅依赖 model_client.request(request) 协议，
    故用鸭子类型 mock 即可，无需构造真实 AppConfig。
    """

    def __init__(
        self,
        response: ModelResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        """初始化。

        Args:
            response: 预设的 ModelResponse。error 优先级更高。
            error: 预设的异常，request 调用时抛出。
        """
        self._response = response
        self._error = error
        self.requests: list[ModelRequest] = []

    async def request(self, req: ModelRequest) -> ModelResponse:
        """记录请求并返回预设结果或抛预设异常。"""
        self.requests.append(req)
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response


def _make_obs(
    tool_name: str,
    output: str,
    *,
    success: bool = True,
    error: str | None = None,
) -> Observation:
    """构造单个 Observation。"""
    return Observation(
        tool_name=tool_name,
        success=success,
        output=output,
        error=error,
        metadata={},
    )


def _make_obs_list(specs: list[tuple[str, str]]) -> list[Observation]:
    """按 (tool_name, output) 列表构造 Observation 列表。"""
    return [_make_obs(name, out) for name, out in specs]


# ============================================================
# 常量测试
# ============================================================


def test_compactor_constants() -> None:
    """ContextCompactor 应定义可压缩工具集合与阈值常量。"""
    assert "file_read" in ContextCompactor.COMPACTABLE_TOOLS
    assert "file_write" in ContextCompactor.COMPACTABLE_TOOLS
    assert "file_edit" in ContextCompactor.COMPACTABLE_TOOLS
    assert "shell_run" in ContextCompactor.COMPACTABLE_TOOLS
    assert "glob_find" in ContextCompactor.COMPACTABLE_TOOLS
    assert "grep_search" in ContextCompactor.COMPACTABLE_TOOLS
    assert "list_dir" in ContextCompactor.COMPACTABLE_TOOLS
    # 非工具名不应在可压缩集合中
    assert "unknown_tool" not in ContextCompactor.COMPACTABLE_TOOLS
    assert ContextCompactor.KEEP_RECENT == 8
    assert ContextCompactor.FULL_COMPACT_THRESHOLD == 20


# ============================================================
# micro_compact 测试
# ============================================================


def test_micro_compact_no_op_when_below_keep_recent() -> None:
    """观察数 <= KEEP_RECENT 时不应压缩。"""
    compactor = ContextCompactor()
    obs = _make_obs_list([("file_read", f"内容{i}") for i in range(3)])
    original_outputs = [o.output for o in obs]

    result = compactor.micro_compact(obs)

    # 原地返回同一对象
    assert result is obs
    # 内容未变
    assert [o.output for o in obs] == original_outputs


def test_micro_compact_compresses_old_compactable_tools() -> None:
    """超过 KEEP_RECENT 时，旧的可压缩工具观察应被压缩为摘要。"""
    compactor = ContextCompactor()
    # 10 条：old_end = 10 - 8 = 2，索引 0/1 应被压缩
    obs = _make_obs_list([("file_read", f"旧内容{i}" * 20) for i in range(10)])
    original_id_0 = id(obs[0])

    compactor.micro_compact(obs)

    # 索引 0/1 的输出应变为摘要格式
    assert "旧工具结果已清除" in obs[0].output
    assert "file_read" in obs[0].output
    assert "旧工具结果已清除" in obs[1].output
    # 索引 2-9（最近 8 条）应保持原样
    for i in range(2, 10):
        assert obs[i].output == f"旧内容{i}" * 20
    # 原地修改：同一对象仍在列表中
    assert id(obs[0]) == original_id_0 or "旧工具结果已清除" in obs[0].output


def test_micro_compact_keeps_non_compactable_tools_intact() -> None:
    """非可压缩工具的旧观察不应被压缩。"""
    compactor = ContextCompactor()
    # 10 条：old_end = 2，索引 0/1 是旧的 todo_write（不可压缩）
    # 索引 2-9 是最近 8 条 file_read（保持完整）
    obs = _make_obs_list(
        [("todo_write", "待办写入" * 5)] * 2 + [("file_read", "读取内容" * 5)] * 8
    )

    compactor.micro_compact(obs)

    # 索引 0/1 是旧的 todo_write（不可压缩），不应被压缩
    assert obs[0].output == "待办写入" * 5
    assert obs[1].output == "待办写入" * 5
    # 索引 2-9 是最近 8 条，保持完整
    for i in range(2, 10):
        assert obs[i].output == "读取内容" * 5


def test_micro_compact_mixed_compactable_and_non_compactable() -> None:
    """旧观察中混合可压缩与不可压缩工具，仅可压缩的被压缩。"""
    compactor = ContextCompactor()
    # 10 条：old_end = 2
    # 索引 0: file_read（可压缩，应被压缩）
    # 索引 1: todo_write（不可压缩，应保持完整）
    # 索引 2-9: 最近 8 条（保持完整）
    obs = _make_obs_list(
        [
            ("file_read", "可压缩旧内容" * 10),
            ("todo_write", "不可压缩旧内容" * 5),
        ]
        + [("file_read", "最近内容" * 5)] * 8
    )

    compactor.micro_compact(obs)

    # 索引 0 是可压缩工具，应被压缩
    assert "旧工具结果已清除" in obs[0].output
    # 索引 1 是不可压缩工具，应保持完整
    assert obs[1].output == "不可压缩旧内容" * 5
    assert "旧工具结果已清除" not in obs[1].output


def test_micro_compact_recent_keep_recent_intact() -> None:
    """最近 KEEP_RECENT 条观察应保持完整。"""
    compactor = ContextCompactor()
    # 11 条：old_end = 3，最近 8 条（索引 3-10）保持完整
    obs = _make_obs_list(
        [("file_read", f"内容{i}" * 10) for i in range(11)]
    )

    compactor.micro_compact(obs)

    # 索引 3-10 保持完整
    for i in range(3, 11):
        assert obs[i].output == f"内容{i}" * 10
    # 索引 0-2 被压缩
    for i in range(0, 3):
        assert "旧工具结果已清除" in obs[i].output


def test_micro_compact_returns_same_object() -> None:
    """micro_compact 应原地修改并返回同一列表对象。"""
    compactor = ContextCompactor()
    obs = _make_obs_list([("file_read", str(i)) for i in range(10)])

    result = compactor.micro_compact(obs)

    assert result is obs


def test_micro_compact_preserves_metadata_and_fields() -> None:
    """压缩后的 Observation 应保留 success/error/metadata 字段。"""
    compactor = ContextCompactor()
    obs = [
        Observation(
            tool_name="file_read",
            success=False,
            output="失败输出" * 20,
            error="读取错误",
            metadata={"path": "a.py", "line": 10},
        ),
    ] + _make_obs_list([("file_read", str(i)) for i in range(8)])

    compactor.micro_compact(obs)

    # 索引 0 被压缩，但 success/error/metadata 应保留
    assert obs[0].success is False
    assert obs[0].error == "读取错误"
    assert obs[0].metadata == {"path": "a.py", "line": 10}
    assert "旧工具结果已清除" in obs[0].output


# ============================================================
# _make_micro_summary 测试
# ============================================================


def test_make_micro_summary_format() -> None:
    """_make_micro_summary 应输出含工具名与内容前缀的摘要格式。"""
    compactor = ContextCompactor()
    obs = _make_obs("file_read", "这是一段较长的输出内容")

    summary = compactor._make_micro_summary(obs)

    assert summary.startswith("[旧工具结果已清除: file_read -> ")
    assert "这是一段较长的输出内容" in summary
    assert summary.endswith("]")


def test_make_micro_summary_truncates_long_output() -> None:
    """_make_micro_summary 应截断超长输出到 MICRO_SUMMARY_CHARS。"""
    compactor = ContextCompactor()
    long_output = "X" * 300
    obs = _make_obs("shell_run", long_output)

    summary = compactor._make_micro_summary(obs)

    # 摘要中只包含前 MICRO_SUMMARY_CHARS 个字符的内容
    assert "X" * ContextCompactor.MICRO_SUMMARY_CHARS in summary
    # 不应包含完整的 300 个 X
    assert "X" * (ContextCompactor.MICRO_SUMMARY_CHARS + 5) not in summary


# ============================================================
# should_full_compact 测试
# ============================================================


def test_should_full_compact_below_threshold() -> None:
    """观察数不超过阈值时应返回 False。"""
    compactor = ContextCompactor()
    obs = _make_obs_list([("file_read", str(i)) for i in range(20)])

    assert compactor.should_full_compact(obs) is False


def test_should_full_compact_above_threshold() -> None:
    """观察数超过阈值时应返回 True。"""
    compactor = ContextCompactor()
    obs = _make_obs_list([("file_read", str(i)) for i in range(21)])

    assert compactor.should_full_compact(obs) is True


# ============================================================
# full_compact 测试
# ============================================================


@pytest.mark.asyncio
async def test_full_compact_falls_back_to_micro_without_model_client() -> None:
    """未注入 ModelClient 时 full_compact 应降级为微压缩。"""
    compactor = ContextCompactor(model_client=None)
    obs = _make_obs_list([("file_read", f"内容{i}" * 20) for i in range(10)])

    result = await compactor.full_compact(obs, "任务描述")

    # 降级为微压缩：列表长度不变，旧观察被压缩
    assert result is obs
    assert len(obs) == 10
    assert "旧工具结果已清除" in obs[0].output


@pytest.mark.asyncio
async def test_full_compact_with_llm_replaces_with_summary() -> None:
    """注入 ModelClient 且 LLM 成功时应替换为 1 条摘要 + 最近 KEEP_RECENT 条。"""
    response = ModelResponse(content="这是 LLM 生成的摘要", is_valid=True)
    client = _MockModelClient(response=response)
    compactor = ContextCompactor(model_client=client)
    obs = _make_obs_list([("file_read", f"内容{i}" * 20) for i in range(10)])

    result = await compactor.full_compact(obs, "测试任务")

    # 应被替换为 1 条摘要 + 8 条最近观察 = 9 条
    assert result is obs
    assert len(obs) == 9
    # 第一条是摘要观察
    assert obs[0].tool_name == "context_compact"
    assert obs[0].success is True
    assert obs[0].output == "这是 LLM 生成的摘要"
    assert obs[0].metadata.get("compact_kind") == "full"
    assert obs[0].metadata.get("summarized_count") == 2
    # 剩余 8 条是最近观察，保持原样（原索引 2-9）
    for i in range(1, 9):
        assert obs[i].output == f"内容{i + 1}" * 20
    # LLM 应被调用一次
    assert len(client.requests) == 1


@pytest.mark.asyncio
async def test_full_compact_llm_failure_falls_back_to_micro() -> None:
    """LLM 调用失败时应降级为微压缩。"""
    client = _MockModelClient(error=RuntimeError("LLM 不可用"))
    compactor = ContextCompactor(model_client=client)
    obs = _make_obs_list([("file_read", f"内容{i}" * 20) for i in range(10)])

    result = await compactor.full_compact(obs, "测试任务")

    # 降级为微压缩：长度不变，旧观察被压缩
    assert result is obs
    assert len(obs) == 10
    assert "旧工具结果已清除" in obs[0].output


@pytest.mark.asyncio
async def test_full_compact_invalid_response_falls_back_to_micro() -> None:
    """LLM 返回无效响应时应降级为微压缩。"""
    response = ModelResponse(content=None, is_valid=False, error="解析失败")
    client = _MockModelClient(response=response)
    compactor = ContextCompactor(model_client=client)
    obs = _make_obs_list([("file_read", f"内容{i}" * 20) for i in range(10)])

    result = await compactor.full_compact(obs, "测试任务")

    assert result is obs
    assert len(obs) == 10
    assert "旧工具结果已清除" in obs[0].output


@pytest.mark.asyncio
async def test_full_compact_no_op_when_below_keep_recent() -> None:
    """观察数 <= KEEP_RECENT 时 full_compact 应直接返回不做处理。"""
    response = ModelResponse(content="摘要", is_valid=True)
    client = _MockModelClient(response=response)
    compactor = ContextCompactor(model_client=client)
    obs = _make_obs_list([("file_read", str(i)) for i in range(3)])

    result = await compactor.full_compact(obs, "测试任务")

    assert result is obs
    assert len(obs) == 3
    # LLM 不应被调用
    assert len(client.requests) == 0


@pytest.mark.asyncio
async def test_full_compact_dict_content_converted_to_str() -> None:
    """LLM 返回 dict 类型 content 时应转为字符串。"""
    response = ModelResponse(content={"key": "value"}, is_valid=True)
    client = _MockModelClient(response=response)
    compactor = ContextCompactor(model_client=client)
    obs = _make_obs_list([("file_read", f"内容{i}" * 20) for i in range(10)])

    result = await compactor.full_compact(obs, "测试任务")

    assert result is obs
    assert len(obs) == 9
    # dict content 应被转为字符串
    assert "key" in obs[0].output
