"""Hooks 管理器测试用例。

覆盖 src/hooks/manager.py 的主要功能：
- HookManager 初始化：默认配置文件不存在时为空 hooks
- load_hooks：从 JSON 加载；非法事件跳过；缺 matcher/command 跳过
- has_hooks：有/无 hooks
- run_hooks：非工具事件直接触发；pre_tool_use blocking 且非 0 退出码返回拦截 dict；
  非 blocking 不拦截；post_tool_use 不拦截
- _run_command：命令执行返回退出码；命令异常返回 1
- 用 tmp_path 创建临时 hooks.json 测试
"""

from __future__ import annotations

import json
import sys

import pytest

from src.hooks.manager import HookManager
from src.hooks.types import HookEvent


# ============================================================
# 跨平台命令构造
# ============================================================


def _success_command() -> str:
    """构造返回退出码 0 的跨平台命令。"""
    return f'"{sys.executable}" -c "pass"'


def _fail_command() -> str:
    """构造返回退出码 1 的跨平台命令。"""
    return f'"{sys.executable}" -c "import sys; sys.exit(1)"'


# ============================================================
# 初始化测试
# ============================================================


def test_init_empty_when_default_config_absent(tmp_path, monkeypatch) -> None:
    """默认配置文件不存在时应初始化为空 hooks。"""
    # 切换到无 .loom 目录的临时工作目录
    monkeypatch.chdir(tmp_path)
    manager = HookManager()

    assert manager.has_hooks(HookEvent.PRE_TOOL_USE) is False
    assert manager.has_hooks(HookEvent.SESSION_START) is False


def test_init_loads_config_when_exists(tmp_path) -> None:
    """配置文件存在时应加载 hooks。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "pre_tool_use",
                        "matcher": "file_write",
                        "command": _success_command(),
                        "blocking": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    manager = HookManager(config_path=str(config_path))

    assert manager.has_hooks(HookEvent.PRE_TOOL_USE) is True


# ============================================================
# load_hooks 测试
# ============================================================


def test_load_hooks_parses_valid_config(tmp_path) -> None:
    """应能解析合法的 hooks 配置。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "pre_tool_use",
                        "matcher": "file_write",
                        "command": "echo w",
                    },
                    {
                        "event": "post_tool_use",
                        "matcher": "*",
                        "command": "echo d",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    manager = HookManager()
    manager.load_hooks(str(config_path))

    assert manager.has_hooks(HookEvent.PRE_TOOL_USE) is True
    assert manager.has_hooks(HookEvent.POST_TOOL_USE) is True


def test_load_hooks_skips_invalid_event(tmp_path) -> None:
    """非法事件类型应被跳过。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "invalid_event",
                        "matcher": "*",
                        "command": "echo",
                    },
                    {
                        "event": "pre_tool_use",
                        "matcher": "*",
                        "command": "echo",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    manager = HookManager()
    manager.load_hooks(str(config_path))

    # 非法事件被跳过，合法事件保留
    assert manager.has_hooks(HookEvent.PRE_TOOL_USE) is True


def test_load_hooks_skips_missing_matcher(tmp_path) -> None:
    """缺 matcher 的条目应被跳过。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "pre_tool_use",
                        "command": "echo",
                    },
                    {
                        "event": "post_tool_use",
                        "matcher": "*",
                        "command": "echo",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    manager = HookManager()
    manager.load_hooks(str(config_path))

    assert manager.has_hooks(HookEvent.PRE_TOOL_USE) is False
    assert manager.has_hooks(HookEvent.POST_TOOL_USE) is True


def test_load_hooks_skips_missing_command(tmp_path) -> None:
    """缺 command 的条目应被跳过。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "pre_tool_use",
                        "matcher": "*",
                    },
                    {
                        "event": "session_start",
                        "matcher": "*",
                        "command": "echo",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    manager = HookManager()
    manager.load_hooks(str(config_path))

    assert manager.has_hooks(HookEvent.PRE_TOOL_USE) is False
    assert manager.has_hooks(HookEvent.SESSION_START) is True


def test_load_hooks_handles_invalid_json(tmp_path) -> None:
    """非法 JSON 应保持空 hooks 而非抛异常。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text("{非法 JSON", encoding="utf-8")

    manager = HookManager()
    manager.load_hooks(str(config_path))

    assert manager.has_hooks(HookEvent.PRE_TOOL_USE) is False


def test_load_hooks_blocking_defaults_true(tmp_path) -> None:
    """缺 blocking 字段时默认为 True。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "pre_tool_use",
                        "matcher": "*",
                        "command": "echo",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    manager = HookManager(config_path=str(config_path))
    # 通过 run_hooks 行为间接验证（blocking=True 时非 0 退出码会拦截）
    # 这里只验证加载成功
    assert manager.has_hooks(HookEvent.PRE_TOOL_USE) is True


# ============================================================
# has_hooks 测试
# ============================================================


def test_has_hooks_false_for_all_when_empty() -> None:
    """空管理器对所有事件返回 False。"""
    manager = HookManager(config_path="不存在的路径.json")

    for event in HookEvent:
        assert manager.has_hooks(event) is False


# ============================================================
# _run_command 测试
# ============================================================


@pytest.mark.asyncio
async def test_run_command_returns_zero_on_success() -> None:
    """成功命令应返回退出码 0。"""
    exit_code = await HookManager._run_command(_success_command(), {})

    assert exit_code == 0


@pytest.mark.asyncio
async def test_run_command_returns_nonzero_on_failure() -> None:
    """失败命令应返回非 0 退出码。"""
    exit_code = await HookManager._run_command(_fail_command(), {})

    assert exit_code == 1


@pytest.mark.asyncio
async def test_run_command_returns_one_on_os_error(monkeypatch) -> None:
    """命令执行抛 OSError 时应返回 1。"""
    import asyncio

    async def _raise_oserror(*args, **kwargs):
        raise OSError("模拟失败")

    monkeypatch.setattr(asyncio, "create_subprocess_shell", _raise_oserror)

    exit_code = await HookManager._run_command("any", {})

    assert exit_code == 1


@pytest.mark.asyncio
async def test_run_command_passes_context_as_env() -> None:
    """_run_command 应把 context 以 HOOK_CONTEXT 环境变量传入。"""
    # 用 Python 命令读取环境变量并输出
    check_command = (
        f'"{sys.executable}" -c "'
        "import os; v=os.environ.get('HOOK_CONTEXT',''); "
        "import sys; sys.exit(0 if '标记值' in v else 1)"
        '"'
    )
    exit_code = await HookManager._run_command(
        check_command, {"tool_name": "标记值"}
    )

    assert exit_code == 0


# ============================================================
# run_hooks 测试
# ============================================================


@pytest.mark.asyncio
async def test_run_hooks_returns_none_when_no_hooks() -> None:
    """无 hooks 时 run_hooks 应返回 None。"""
    manager = HookManager(config_path="不存在.json")

    result = await manager.run_hooks(
        HookEvent.PRE_TOOL_USE, {"tool_name": "file_write"}
    )

    assert result is None


@pytest.mark.asyncio
async def test_run_hooks_non_tool_event_triggers_without_tool_name(tmp_path) -> None:
    """非工具事件（如 SESSION_START）不依赖 tool_name，直接触发。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "session_start",
                        "matcher": "*",
                        "command": _success_command(),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    manager = HookManager(config_path=str(config_path))

    # 非工具事件无需 tool_name，应正常执行返回 None
    result = await manager.run_hooks(HookEvent.SESSION_START, {})

    assert result is None


@pytest.mark.asyncio
async def test_run_hooks_pre_tool_use_blocking_intercepts_on_failure(tmp_path) -> None:
    """pre_tool_use blocking 且命令非 0 退出码时应返回拦截 dict。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "pre_tool_use",
                        "matcher": "file_write",
                        "command": _fail_command(),
                        "blocking": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    manager = HookManager(config_path=str(config_path))

    result = await manager.run_hooks(
        HookEvent.PRE_TOOL_USE, {"tool_name": "file_write", "args": {}}
    )

    assert result is not None
    assert "reason" in result
    assert result["exit_code"] == 1
    assert result["command"] == _fail_command()
    assert result["matcher"] == "file_write"


@pytest.mark.asyncio
async def test_run_hooks_pre_tool_use_blocking_passes_on_success(tmp_path) -> None:
    """pre_tool_use blocking 但命令退出码 0 时不应拦截。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "pre_tool_use",
                        "matcher": "file_write",
                        "command": _success_command(),
                        "blocking": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    manager = HookManager(config_path=str(config_path))

    result = await manager.run_hooks(
        HookEvent.PRE_TOOL_USE, {"tool_name": "file_write"}
    )

    assert result is None


@pytest.mark.asyncio
async def test_run_hooks_pre_tool_use_non_blocking_no_intercept(tmp_path) -> None:
    """pre_tool_use 非 blocking 时即使命令失败也不拦截。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "pre_tool_use",
                        "matcher": "file_write",
                        "command": _fail_command(),
                        "blocking": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    manager = HookManager(config_path=str(config_path))

    result = await manager.run_hooks(
        HookEvent.PRE_TOOL_USE, {"tool_name": "file_write"}
    )

    assert result is None


@pytest.mark.asyncio
async def test_run_hooks_post_tool_use_no_intercept(tmp_path) -> None:
    """post_tool_use 即使 blocking 且失败也不拦截。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "post_tool_use",
                        "matcher": "*",
                        "command": _fail_command(),
                        "blocking": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    manager = HookManager(config_path=str(config_path))

    result = await manager.run_hooks(
        HookEvent.POST_TOOL_USE, {"tool_name": "file_write"}
    )

    assert result is None


@pytest.mark.asyncio
async def test_run_hooks_tool_event_skips_non_matching_tool(tmp_path) -> None:
    """工具事件中 matcher 不匹配 tool_name 时应跳过该 hook。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "pre_tool_use",
                        "matcher": "file_write",
                        "command": _fail_command(),
                        "blocking": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    manager = HookManager(config_path=str(config_path))

    # tool_name 为 file_read，不匹配 file_write，应跳过
    result = await manager.run_hooks(
        HookEvent.PRE_TOOL_USE, {"tool_name": "file_read"}
    )

    assert result is None


@pytest.mark.asyncio
async def test_run_hooks_wildcard_matches_any_tool(tmp_path) -> None:
    """matcher='*' 应匹配任意工具名。"""
    config_path = tmp_path / "hooks.json"
    config_path.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "event": "pre_tool_use",
                        "matcher": "*",
                        "command": _fail_command(),
                        "blocking": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    manager = HookManager(config_path=str(config_path))

    result = await manager.run_hooks(
        HookEvent.PRE_TOOL_USE, {"tool_name": "any_tool"}
    )

    assert result is not None
    assert result["matcher"] == "*"
