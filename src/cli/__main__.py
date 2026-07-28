"""CLI 入口模块：支持 loom 命令与 python -m src.cli 启动。

把入口函数放在 src 包内，避免 pip install -e . 后 loom.exe 找不到 main 模块。

使用方式：
    # 已 pip install -e .
    loom

    # 模块方式启动
    python -m src.cli

    # 直接运行入口脚本（兼容）
    python main.py

命令行参数（类似 claude code）：
    loom                      进入交互式 REPL
    loom --once "任务"        单次执行任务
    loom -r                   列出可恢复的会话，选择后恢复
    loom -r <session_id>      恢复指定会话
    loom -c                   继续最近的会话
    loom -l                   列出所有会话检查点
    loom -m <model_name>      覆盖模型名（如 gpt-4o）
    loom -p <provider>        覆盖 Provider（openai/anthropic/http/agently）
    loom --no-stream          禁用流式输出
    loom --max-steps 20       限制最大步数
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from src.agent.decider import ModelDecider
from src.agent.plan_mode import PlanManager
from src.cli.app import CLIApp
from src.cli.display import Display
from src.cli.runner import DefaultTaskRunner
from src.config.settings import AppConfig, load_config, load_env
from src.context.project_context import ProjectContext
from src.contract.builder import ContractBuilder
from src.mcp import MCPClient, load_mcp_config
from src.model.client import ModelClient
from src.session.checkpoint import CheckpointManager
from src.skills.loader import SkillsLoader
from src.tools.ask_user_tool import AskUserTool
from src.tools.edit import FileEditTool, FileMultiEditTool
from src.tools.file import FileReadTool, FileWriteTool
from src.tools.finish_task import FinishTaskTool, GiveUpTool
from src.tools.registry import ToolRegistry
from src.tools.search import GlobTool, GrepTool
from src.tools.shell import ShellTool
from src.tools.skill_list_tool import SkillListTool
from src.tools.skill_tool import SkillTool
from src.tools.task_tool import TaskTool
from src.tools.todo_list import TodoListTool
from src.tools.todo_write import TodoWriteTool
from src.tools.web_fetch import WebFetchTool
from src.tools.web_search import WebSearchTool


# 默认检查点存储目录
DEFAULT_CHECKPOINT_DIR = ".checkpoints"
# 默认 Skills 加载目录
DEFAULT_SKILLS_DIR = os.path.join(".loom", "skills")
# 默认 MCP 配置文件路径
DEFAULT_MCP_CONFIG = os.path.join(".loom", "mcp.json")

# 项目级上下文文件名（优先 LOOM.md，兼容 CLAUDE.md）
# 启动时会检测这些文件是否存在，缺失时提示用户可创建
CONTEXT_FILE_NAMES = ("LOOM.md", "CLAUDE.md")


def build_tool_registry(
    skills_loader: SkillsLoader | None = None,
    *,
    model_client: ModelClient | None = None,
    input_callback: Any = None,
) -> ToolRegistry:
    """构造默认的工具注册表，注册所有内置工具。

    Args:
        skills_loader: 已加载好 Skills 的 SkillsLoader 实例。None 时创建
            空 loader，此时 skill / skill_list 工具仍可调用但无 skill 可用。
        model_client: 模型调用客户端，注入到 TaskTool 供子代理使用。
            None 时 TaskTool 调用会返回失败结果。
        input_callback: 用户输入回调，注入到 AskUserTool 供模型向用户提问。
            None 时 AskUserTool 在非交互模式下返回失败结果。
            类型为 Callable[[str], str]（接受提示文本，返回用户输入）。

    Returns:
        注册好内置工具的 ToolRegistry。
    """
    if skills_loader is None:
        skills_loader = _build_default_skills_loader()

    registry = ToolRegistry()
    registry.register(FileReadTool())
    registry.register(FileWriteTool())
    registry.register(FileEditTool())
    registry.register(FileMultiEditTool())
    registry.register(GrepTool())
    registry.register(GlobTool())
    registry.register(ShellTool())
    registry.register(TodoWriteTool())
    registry.register(TodoListTool())
    registry.register(SkillTool(loader=skills_loader))
    registry.register(SkillListTool(loader=skills_loader))
    registry.register(WebSearchTool())
    registry.register(WebFetchTool())
    # Task 工具：让模型能委派子任务给独立子代理（需注入 ModelClient）
    registry.register(TaskTool(model_client=model_client))
    # AskUser 工具：让模型向用户提问（需注入 input_callback）
    registry.register(AskUserTool(input_callback=input_callback))
    # finish_task / give_up：让模型通过 native function calling 声明完成/放弃
    registry.register(FinishTaskTool())
    registry.register(GiveUpTool())
    # MCP 工具：加载 MCP 配置并创建客户端（仅注册未连接，连接在 app 启动时进行，
    # 因为 asyncio 子进程必须绑定到 app 的事件循环）
    mcp_client = _build_mcp_client()
    if mcp_client is not None:
        registry.mcp_client = mcp_client
    return registry


def _build_mcp_client() -> MCPClient | None:
    """加载 MCP 配置并创建 MCPClient（注册未连接的 stdio 服务器）。

    从默认配置文件 .loom/mcp.json 加载服务器配置，逐个注册到 MCPClient。
    实际连接在 CLIApp.run() 启动时进行（需在 app 的事件循环内建立子进程）。

    配置文件不存在或为空时返回 None，不影响启动。
    单个服务器注册失败（如重名）只跳过，不阻断。

    Returns:
        已注册（未连接）服务器的 MCPClient，无配置时返回 None。
    """
    configs = load_mcp_config(DEFAULT_MCP_CONFIG)
    if not configs:
        return None
    client = MCPClient()
    for config in configs:
        try:
            client.register_stdio(config)
        except Exception:  # noqa: BLE001
            # 单个服务器注册失败（如重名）只跳过，不阻断整体启动
            continue
    if len(client) == 0:
        return None
    return client


def _build_default_skills_loader() -> SkillsLoader:
    """构造默认的 SkillsLoader，从 .loom/skills 目录加载 skills。

    目录不存在或加载失败时返回空 loader，不抛异常。

    Returns:
        已加载默认目录 skills 的 SkillsLoader。
    """
    loader = SkillsLoader()
    if os.path.isdir(DEFAULT_SKILLS_DIR):
        try:
            loader.load_from_dir(DEFAULT_SKILLS_DIR)
        except FileNotFoundError:
            # 目录在 isdir 检查后被删除等边界场景，忽略
            pass
    return loader


def build_components(
    project_id: str,
    *,
    model_name: str | None = None,
    provider: str | None = None,
    max_steps: int | None = None,
) -> CLIApp:
    """构造 CLI 运行所需的所有组件。

    Args:
        project_id: 项目标识，用于生成 session_id。
        model_name: 覆盖模型名（如 gpt-4o）。None 时使用配置默认值。
        provider: 覆盖 Provider（openai/anthropic/http/agently）。None 时使用配置默认值。
        max_steps: 覆盖最大步数。None 时使用默认值。

    Returns:
        构造好的 CLIApp 实例（内部已注入 DefaultTaskRunner）。

    Raises:
        RuntimeError: 当配置加载失败（如缺少 API Key）时。
    """
    # 1. 加载环境变量与配置
    load_env()
    config: AppConfig = load_config()

    # 1.1 应用命令行覆盖（模型名 / Provider / 最大步数）
    if model_name is not None:
        config.primary_model.model = model_name
    if provider is not None:
        config.primary_model.provider = provider
    if max_steps is not None:
        config.primary_model.max_retries = max_steps

    # 2. 构造 ModelClient
    model_client = ModelClient(config)

    # 3. 构造 ToolRegistry（注入 model_client 给 TaskTool，注入 input 给 AskUserTool）
    tool_registry = build_tool_registry(
        model_client=model_client,
        input_callback=input,
    )

    # 4. 构造 ModelDecider
    decider = ModelDecider(
        model_client=model_client,
        tool_schemas=tool_registry.get_schemas(),
    )

    # 5. 构造 ContractBuilder（启用模型增强推导）
    contract_builder = ContractBuilder(model_client=model_client)

    # 6. 构造 CheckpointManager（用于会话恢复）
    checkpoint_manager = CheckpointManager(base_dir=Path(DEFAULT_CHECKPOINT_DIR))

    # 6.1 构造 ProjectContext（项目级上下文，读取 LOOM.md 注入系统提示）
    project_context = ProjectContext(project_dir=".")

    # 7. 构造 DefaultTaskRunner（注入 project_context）
    runner = DefaultTaskRunner(
        decider=decider,
        tool_registry=tool_registry,
        contract_builder=contract_builder,
        project_id=project_id,
        model_client=model_client,
        checkpoint_manager=checkpoint_manager,
        project_context=project_context,
    )

    # 8. 构造 CLIApp（注入 Display 走 Rich 渲染路径）
    display = Display()
    # Plan 模式管理器：不启用 enable()。
    # 启用 enable() 会导致 loop.py 在 needs_plan() 为 True 时直接 break 退出
    # （因为无人调用 set_plan()/approve()），任务必然失败。
    # decider.py 的系统提示已通过 todo_write 引导模型自行分解任务，
    # 无需 PlanManager 状态机干预。保留注入供未来交互式场景使用。
    plan_manager = PlanManager()
    app = CLIApp(
        runner=runner,
        project_id=project_id,
        display=display,
        plan_manager=plan_manager,
    )

    return app


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。

    支持类似 claude code 的命令行参数：
    - -r / --resume [ID]：恢复历史会话
    - -c / --continue：继续最近的会话
    - -l / --list-sessions：列出所有会话检查点
    - -m / --model NAME：覆盖模型名
    - -p / --provider NAME：覆盖 Provider
    - --no-stream：禁用流式输出
    - --max-steps N：限制最大步数

    Args:
        argv: 命令行参数列表，None 时使用 sys.argv。

    Returns:
        解析后的 Namespace。
    """
    parser = argparse.ArgumentParser(
        prog="loom",
        description=(
            "编码 Agent Loom CLI：类似 Claude Code 的交互式编码 Agent。"
            "不传参数时进入交互式 REPL。"
        ),
    )

    # 执行模式
    parser.add_argument(
        "--once",
        metavar="TASK",
        help="单次执行模式：直接执行指定任务，不进入 REPL",
    )

    # 会话恢复（类似 claude -r）
    parser.add_argument(
        "-r",
        "--resume",
        nargs="?",
        const="",
        metavar="SESSION_ID",
        help="恢复历史会话。不带参数时列出可恢复会话，带 ID 时直接恢复",
    )
    parser.add_argument(
        "-c",
        "--continue",
        action="store_true",
        dest="continue_last",
        help="继续最近的会话",
    )
    parser.add_argument(
        "-l",
        "--list-sessions",
        action="store_true",
        dest="list_sessions",
        help="列出所有会话检查点",
    )

    # 模型覆盖
    parser.add_argument(
        "-m",
        "--model",
        metavar="NAME",
        dest="model_name",
        help="覆盖模型名（如 gpt-4o / deepseek-chat）",
    )
    parser.add_argument(
        "-p",
        "--provider",
        metavar="NAME",
        choices=["agently", "openai", "anthropic", "http"],
        help="覆盖 Provider（agently/openai/anthropic/http）",
    )

    # 执行控制
    parser.add_argument(
        "--no-stream",
        action="store_true",
        dest="no_stream",
        help="禁用流式输出（只输出最终结果）",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        metavar="N",
        dest="max_steps",
        help="限制最大执行步数",
    )

    # 项目标识
    parser.add_argument(
        "--project",
        default="loom",
        help="项目标识，影响 session_id 前缀（默认：loom）",
    )

    return parser.parse_args(argv)


def _list_sessions() -> int:
    """列出所有可恢复的会话检查点。

    Returns:
        退出码（0 表示有会话，1 表示无会话）。
    """
    manager = CheckpointManager(base_dir=Path(DEFAULT_CHECKPOINT_DIR))
    checkpoints = manager.list_checkpoints()
    if not checkpoints:
        print("暂无可恢复的会话检查点")
        print(f"（检查点目录：{DEFAULT_CHECKPOINT_DIR}/）")
        return 1

    print(f"[可恢复的会话检查点] 共 {len(checkpoints)} 个\n")
    for index, cp in enumerate(checkpoints, start=1):
        label = cp.label or "(无标签)"
        session_id = cp.session_id
        ts = cp.timestamp[:19].replace("T", " ")
        # 截取任务意图
        intent = ""
        session_state = cp.session_state or {}
        meta = session_state.get("meta", {}) if isinstance(session_state, dict) else {}
        intent = str(meta.get("task_intent", ""))[:50]
        print(f"  {index}. [{label}] {session_id}")
        print(f"     时间: {ts}")
        if intent:
            print(f"     意图: {intent}")
        print()
    return 0


def _resume_session(session_id: str, project_id: str) -> int:
    """恢复指定会话。

    Args:
        session_id: 会话 ID。为空字符串时列出可恢复会话供选择。
        project_id: 项目标识。

    Returns:
        退出码。
    """
    if not session_id:
        # 未指定 ID，列出可恢复会话
        return _list_sessions()

    manager = CheckpointManager(base_dir=Path(DEFAULT_CHECKPOINT_DIR))
    # 按 session_id 查找检查点
    checkpoints = manager.list_checkpoints(session_id=session_id)
    if not checkpoints:
        print(f"[恢复失败] 未找到会话 {session_id} 的检查点")
        print(f"（可用 -l 查看所有会话）")
        return 1

    # 取最新的检查点
    cp = checkpoints[0]
    print(f"[恢复会话] {cp.session_id}")
    print(f"  检查点: {cp.checkpoint_id}")
    print(f"  时间:   {cp.timestamp[:19].replace('T', ' ')}")
    if cp.label:
        print(f"  标签:   {cp.label}")
    print()

    # 构造 app 并进入恢复模式
    app = build_components(project_id=project_id)
    # 把恢复的 session_id 注入 runner（如果 runner 支持）
    runner = getattr(app, "_runner", None)
    set_resume = getattr(runner, "set_resume_session", None)
    if callable(set_resume):
        set_resume(cp.session_id, cp.checkpoint_id)
        print("已恢复会话上下文，继续输入任务即可在原会话基础上执行")
        print()
    else:
        print("[警告] 当前 runner 不支持会话恢复，将以新会话启动")

    asyncio.run(app.run())
    return 0


def _continue_last_session(project_id: str) -> int:
    """继续最近的会话。

    Args:
        project_id: 项目标识。

    Returns:
        退出码。
    """
    manager = CheckpointManager(base_dir=Path(DEFAULT_CHECKPOINT_DIR))
    checkpoints = manager.list_checkpoints()
    if not checkpoints:
        print("[继续失败] 暂无历史会话检查点")
        print(f"（检查点目录：{DEFAULT_CHECKPOINT_DIR}/）")
        return 1

    # 取最新的检查点
    cp = checkpoints[0]
    print(f"[继续最近会话] {cp.session_id}")
    print(f"  检查点: {cp.checkpoint_id}")
    print(f"  时间:   {cp.timestamp[:19].replace('T', ' ')}")
    print()

    app = build_components(project_id=project_id)
    runner = getattr(app, "_runner", None)
    set_resume = getattr(runner, "set_resume_session", None)
    if callable(set_resume):
        set_resume(cp.session_id, cp.checkpoint_id)
        print("已恢复最近会话上下文，继续输入任务即可")
        print()
    else:
        print("[警告] 当前 runner 不支持会话恢复，将以新会话启动")

    asyncio.run(app.run())
    return 0


def _check_project_context() -> None:
    """检测项目根目录是否存在项目级上下文文件（LOOM.md / CLAUDE.md）。

    如果都不存在，输出提示告知用户可以创建 LOOM.md 来注入项目规范。
    该检测只输出提示，不阻断启动，也不自动创建文件。
    """
    for name in CONTEXT_FILE_NAMES:
        if os.path.isfile(name):
            return
    # 两个文件都不存在，输出提示
    print(
        "[提示] 未检测到项目级上下文文件（LOOM.md / CLAUDE.md）。\n"
        "  在项目根目录创建 LOOM.md 可让 Agent 始终看到项目规范、"
        "架构约定、编码规范等长期有效的信息（类似 Claude Code 的 CLAUDE.md）。\n"
        "  可在 REPL 中输入 /context 查看当前项目上下文状态。"
    )
    print()


def main(argv: Sequence[str] | None = None) -> int:
    """主入口函数。

    Args:
        argv: 命令行参数，None 时使用 sys.argv。

    Returns:
        进程退出码（0 表示正常退出）。
    """
    args = parse_args(argv)

    # 列出会话模式（不需要加载模型配置）
    if args.list_sessions:
        return _list_sessions()

    try:
        app = build_components(
            project_id=args.project,
            model_name=args.model_name,
            provider=args.provider,
            max_steps=args.max_steps,
        )
    except RuntimeError as error:
        # 配置加载失败（如缺少 API Key），打印友好提示
        print(f"[启动失败] {error}", file=sys.stderr)
        print(
            "请检查 .env 文件或环境变量是否配置了模型 API Key。\n"
            "示例（通用前缀）：\n"
            "  MODEL_PROVIDER=openai\n"
            "  MODEL_API_KEY=sk-xxx\n"
            "  MODEL_BASE_URL=https://api.openai.com/v1\n"
            "  MODEL_NAME=gpt-4\n"
            "或使用兼容旧版：\n"
            "  DEEPSEEK_API_KEY=sk-xxx",
            file=sys.stderr,
        )
        return 1

    # 恢复会话模式
    if args.resume is not None:
        return _resume_session(args.resume, args.project)

    # 继续最近会话模式
    if args.continue_last:
        return _continue_last_session(args.project)

    # 单次执行模式
    if args.once:
        return asyncio.run(_run_once(app, args.once))

    # 交互式 REPL 模式（默认）：检测项目级上下文文件，缺失时提示
    _check_project_context()
    asyncio.run(app.run())
    return 0


async def _run_once(app: CLIApp, user_input: str) -> int:
    """单次执行模式：执行一个任务后退出。

    Args:
        app: CLIApp 实例。
        user_input: 用户任务。

    Returns:
        退出码：0 表示成功完成，1 表示失败/取消。
    """
    result = await app.run_once(user_input)
    # 输出结果摘要
    print()
    print(f"=== 任务结束 [{result.status_label()}] ===")
    if result.is_cancelled:
        print("任务已被取消")
    elif result.is_complete:
        print("任务已完成")
    elif result.failure_reason:
        print(f"失败原因：{result.failure_reason}")
    if result.summary:
        for key, value in result.summary.items():
            print(f"{key}：{value}")
    return 0 if result.is_success else 1


if __name__ == "__main__":
    sys.exit(main())
