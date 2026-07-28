"""实战 3：raw -> consolidated episodic memory。

输入：
- memory/raw_events.jsonl

输出：
- memory/consolidated_sessions.jsonl：每个会话一条摘要
- memory/candidate_memories.jsonl：从会话中抽取出的候选记忆
- memory/event_index.jsonl：后续晋升用的事件证据索引
"""

# 启用延迟注解评估，便于在类型注解中引用尚未定义的类型
from __future__ import annotations

# 导入 asyncio，用于异步执行模型调用
import asyncio
# 导入 defaultdict，方便按 key 自动创建列表
from collections import defaultdict
# 导入 Awaitable / Callable 类型，用于回调签名标注
from collections.abc import Awaitable, Callable
# 导入 json 模块，用于序列化和反序列化 JSON 数据
import json
# 导入 os 模块，用于读取环境变量
import os
# 导入 Path 类，用于跨平台路径操作
from pathlib import Path
# 导入 Any / TypeVar 类型，分别用于任意类型和泛型占位
from typing import Any, TypeVar

# 导入 Agently 框架，用于调用模型做记忆抽取
from agently import Agently

# 泛型类型变量 T，用于重试函数的返回类型
T = TypeVar("T")

# 课程根目录：脚本所在目录的上一级
LESSON_DIR = Path(__file__).resolve().parents[1]
# 记忆文件存放目录
MEMORY_DIR = LESSON_DIR / ".demo_runs" / "file_memory_layers" / "memory"
# raw 事件流文件路径（输入）
RAW_PATH = MEMORY_DIR / "raw_events.jsonl"
# 会话级摘要文件路径（输出）
CONSOLIDATED_PATH = MEMORY_DIR / "consolidated_sessions.jsonl"
# 候选记忆文件路径（输出）
CANDIDATES_PATH = MEMORY_DIR / "candidate_memories.jsonl"
# 事件证据索引文件路径（输出，供后续晋升使用）
EVENT_INDEX_PATH = MEMORY_DIR / "event_index.jsonl"


def print_json(data: Any) -> None:
    """以格式化的 JSON 方式打印数据，便于人工阅读。"""
    # 使用 ensure_ascii=False 保留中文，indent=2 缩进两空格，default=str 兜底处理非序列化对象
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """读取 JSONL 文件并解析为 dict 列表。"""
    # 按行解析，跳过空行
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    """把行数据列表写入 JSONL 文件。"""
    # 确保父目录存在
    path.parent.mkdir(parents=True, exist_ok=True)
    # 每行一个 JSON 对象，最后补一个换行符
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def configure_model() -> None:
    """加载 .env 并配置 Agently 的 OpenAI 兼容端点（DeepSeek）。"""
    # 尝试导入 dotenv，缺失时把 load_dotenv 置为 None
    try:
        from dotenv import load_dotenv
    except ImportError:
        load_dotenv = None
    # 如果 dotenv 可用，从课程根目录向上逐级查找 .env 文件并加载
    if load_dotenv is not None:
        for directory in (LESSON_DIR, *LESSON_DIR.parents):
            env_path = directory / ".env"
            if env_path.is_file():
                # override=False 表示不覆盖已存在的环境变量
                load_dotenv(env_path, override=False)
                break

    # 读取 DeepSeek API Key
    api_key = os.getenv("DEEPSEEK_API_KEY")
    # 没有则抛错，提示用户配置
    if not api_key:
        raise RuntimeError("需要 DEEPSEEK_API_KEY（放在课程根目录 .env 或 shell 导出）。")
    # 设置 Agently 使用 OpenAI 兼容协议连接 DeepSeek
    Agently.set_settings(
        "OpenAICompatible",
        {
            # base_url 默认指向 DeepSeek 官方接口
            "base_url": os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
            # API Key
            "api_key": api_key,
            # 模型名，默认 deepseek-chat
            "model": os.getenv("DEEPSEEK_DEFAULT_MODEL", "deepseek-chat"),
        },
    )


def is_transient_model_error(error: Exception) -> bool:
    """判断异常是否属于可重试的瞬时模型错误。"""
    # 把异常转字符串便于关键字匹配
    message = str(error)
    # 命中以下任意关键字都视为可重试
    return (
        "503" in message
        or "Service is too busy" in message
        or "service_unavailable" in message
        or "Expected response header Content-Type" in message
        or "transient_model_parse_failed" in message
    )


async def run_model_request_with_retry(call: Callable[[], Awaitable[T]], *, attempts: int = 4) -> T:
    """带重试的异步模型调用包装器，仅对瞬时错误重试。"""
    # attempts 表示最大尝试次数
    for attempt in range(1, attempts + 1):
        try:
            # 尝试执行调用
            return await call()
        except Exception as error:
            # 达到最大次数 或 非瞬时错误：直接抛出
            if attempt >= attempts or not is_transient_model_error(error):
                raise
            # 简单的线性退避：2 * 当前次数 秒
            await asyncio.sleep(2 * attempt)
    # 理论上不会到达，保险起见抛错
    raise RuntimeError("unreachable retry state")


async def extract_session_memories(session_events: list[dict[str, Any]]) -> dict[str, Any]:
    """对单个会话的事件流做记忆抽取，返回摘要与候选记忆。"""
    # 构造给模型的输入 payload：只保留必要字段
    payload = [
        {
            "event_id": event["event_id"],
            "role": event["role"],
            "text": event["text"],
            # 如果事件带 tool 字段，则附带 tool 与 status
            **({"tool": event["tool"], "status": event["status"]} if event.get("tool") else {}),
        }
        for event in session_events
    ]

    # 内部函数：实际发起一次模型请求
    async def request() -> dict[str, Any]:
        # 创建 Agently agent
        agent = Agently.create_agent()
        # 链式调用：传入对话事件流 -> 提示抽取 -> 指令约束 -> 输出 schema -> 异步启动
        result = await (
            agent
            .info({"对话事件流": payload})
            .input("对这段对话事件流做记忆抽取。")
            .instruct(
                [
                    # episode_summary：三句话以内概括本次会话
                    "episode_summary：三句话以内，概括这次会话做了什么、失败过什么、怎么修正的。",
                    # memory_items：只抽取后续仍可复用的信息，分三类
                    "memory_items：只抽取以后任务还会用得上的信息，分三类：",
                    # user_preference：用户长期有效的偏好或要求
                    "user_preference = 用户长期有效的偏好或要求；",
                    # fact：可复用的客观事实
                    "fact = 可复用的客观事实；",
                    # lesson：从失败与修正里总结出来的做法
                    "lesson = 从失败与修正里总结出来的做法。",
                    # 不要抽取寒暄、闲聊、口误、一次性问答
                    "寒暄、闲聊、口误、只对当次有效的问答不要抽。",
                    # statement 要写成脱离上下文也能看懂的句子
                    "statement 写成脱离本次对话也能读懂的一句话。",
                    # supported_event_ids 必须来自给定事件
                    "supported_event_ids 只能取给定事件里的 event_id。",
                    # durable 仅当用户显式要求长期生效才为 true
                    "durable：用户明确表示这条要求以后一直有效才是 true。",
                ]
            )
            .output(
                {
                    # 摘要字段
                    "episode_summary": ("str",),
                    # 候选记忆列表
                    "memory_items": [
                        {
                            # 类型：user_preference / fact / lesson
                            "type": ("str", "user_preference | fact | lesson"),
                            # 一句话陈述
                            "statement": ("str",),
                            # 支撑该条记忆的事件 id 列表
                            "supported_event_ids": [("str",)],
                            # 是否需要长期生效
                            "durable": ("bool", "用户是否显式要求长期生效"),
                        }
                    ],
                }
            )
            .async_start()
        )
        # 校验返回结构，缺失关键字段则视为瞬时解析失败，触发重试
        if not isinstance(result, dict) or "episode_summary" not in result or "memory_items" not in result:
            raise RuntimeError("transient_model_parse_failed: memory extraction returned invalid structure")
        return result

    # 用重试包装器执行请求
    return await run_model_request_with_retry(request)


async def main() -> None:
    """主流程：配置模型 -> 读 raw -> 按会话分组 -> 抽取记忆 -> 写三个产物文件。"""
    # 配置模型
    configure_model()
    # 校验 raw 文件存在，缺失则提示先运行 02 脚本
    if not RAW_PATH.is_file():
        raise RuntimeError("缺少 raw_events.jsonl，请先运行 scripts/02_collect_raw.py。")

    # 读取所有 raw 事件
    events = read_jsonl(RAW_PATH)
    # 按 (project_id, session_id) 分组
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        grouped[(event["project_id"], event["session_id"])].append(event)

    # 会话级摘要行
    consolidated_rows: list[dict[str, Any]] = []
    # 候选记忆行
    candidate_rows: list[dict[str, Any]] = []
    # 事件证据索引行
    event_index_rows: list[dict[str, Any]] = []

    # 把每个 raw 事件原样写入事件证据索引
    for event in events:
        event_index_rows.append(
            {
                "event_id": event["event_id"],
                "project_id": event["project_id"],
                "session_id": event["session_id"],
                "turn": event["turn"],
                "role": event["role"],
                "tool": event.get("tool"),
                "status": event.get("status"),
                "text": event["text"],
            }
        )

    # 遍历每个会话，调用模型抽取记忆
    for (project_id, session_id), session_events in grouped.items():
        # 会话内事件按 turn 升序，保证对话顺序
        session_events.sort(key=lambda event: event["turn"])
        # 调用模型抽取
        extraction = await extract_session_memories(session_events)
        # 取出 memory_items，缺省为空列表
        memory_items = list(extraction.get("memory_items") or [])
        # 写入会话级摘要行
        consolidated_rows.append(
            {
                "project_id": project_id,
                "session_id": session_id,
                "summary": extraction["episode_summary"],
                "source_event_ids": [event["event_id"] for event in session_events],
                "candidate_count": len(memory_items),
            }
        )
        # 把每条候选记忆写入候选行
        for index, item in enumerate(memory_items):
            candidate_rows.append(
                {
                    # 候选 id：会话 id 加序号
                    "candidate_id": f"{session_id}#{index}",
                    "project_id": project_id,
                    "session_id": session_id,
                    # 类型默认 fact
                    "type": str(item.get("type", "fact")),
                    # 陈述句
                    "statement": str(item.get("statement", "")),
                    # 是否长期生效
                    "durable": bool(item.get("durable")),
                    # 仅保留事件索引中真实存在的 event_id
                    "supported_event_ids": [
                        event_id
                        for event_id in (item.get("supported_event_ids") or [])
                        if any(row["event_id"] == event_id for row in event_index_rows)
                    ],
                }
            )

    # 写三个产物文件
    write_jsonl(CONSOLIDATED_PATH, consolidated_rows)
    write_jsonl(CANDIDATES_PATH, candidate_rows)
    write_jsonl(EVENT_INDEX_PATH, event_index_rows)

    # 打印 consolidated 阶段的产出信息
    print_json(
        {
            # 当前阶段
            "stage": "consolidated",
            # 输出文件列表
            "outputs": [
                str(CONSOLIDATED_PATH.relative_to(LESSON_DIR)),
                str(CANDIDATES_PATH.relative_to(LESSON_DIR)),
                str(EVENT_INDEX_PATH.relative_to(LESSON_DIR)),
            ],
            # 会话数
            "session_count": len(consolidated_rows),
            # 候选记忆数
            "candidate_count": len(candidate_rows),
        }
    )


# 脚本直接运行入口
if __name__ == "__main__":
    # 使用 asyncio 运行 main
    asyncio.run(main())
