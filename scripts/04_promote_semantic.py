"""实战 4：candidate memories -> semantic / policy memory。

输入：
- memory/candidate_memories.jsonl
- memory/consolidated_sessions.jsonl
- memory/event_index.jsonl

输出：
- memory/semantic_rules.jsonl：已晋升的稳定规则
- memory/kept_candidates.jsonl：证据还不够的候选
- memory/promotion_report.json：本次晋升报告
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

# 导入 Agently 框架，用于调用模型做候选合并
from agently import Agently

# 泛型类型变量 T，用于重试函数的返回类型
T = TypeVar("T")

# 课程根目录：脚本所在目录的上一级
LESSON_DIR = Path(__file__).resolve().parents[1]
# 记忆文件存放目录
MEMORY_DIR = LESSON_DIR / ".demo_runs" / "file_memory_layers" / "memory"
# 候选记忆文件路径（输入）
CANDIDATES_PATH = MEMORY_DIR / "candidate_memories.jsonl"
# 会话级摘要文件路径（输入）
CONSOLIDATED_PATH = MEMORY_DIR / "consolidated_sessions.jsonl"
# 事件证据索引文件路径（输入）
EVENT_INDEX_PATH = MEMORY_DIR / "event_index.jsonl"
# 已晋升的语义规则文件路径（输出）
SEMANTIC_PATH = MEMORY_DIR / "semantic_rules.jsonl"
# 暂留候选文件路径（证据不足，输出）
KEPT_PATH = MEMORY_DIR / "kept_candidates.jsonl"
# 本次晋升报告文件路径（输出）
REPORT_PATH = MEMORY_DIR / "promotion_report.json"

# 候选 type 到语义规则 kind 的映射表
SEMANTIC_KIND_BY_TYPE = {
    # 用户偏好 -> 用户偏好规则
    "user_preference": "user_preference_rule",
    # 教训 -> 项目规则
    "lesson": "project_rule",
    # 事实 -> 稳定事实
    "fact": "stable_fact",
}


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


async def merge_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """调用模型把同义候选记忆合并为一条。"""
    # 内部函数：实际发起一次模型请求
    async def request() -> dict[str, Any]:
        # 创建 Agently agent
        agent = Agently.create_agent()
        # 链式调用：传入候选记忆 -> 提示合并 -> 指令约束 -> 输出 schema -> 异步启动
        result = await (
            agent
            .info(
                {
                    # 把候选记忆的 id / type / statement 列表传给模型
                    "候选记忆": [
                        {
                            "candidate_id": candidate["candidate_id"],
                            "type": candidate["type"],
                            "statement": candidate["statement"],
                        }
                        for candidate in candidates
                    ]
                }
            )
            .input("判断候选记忆里哪些说的是同一件事，把同义的合并成一条。")
            .instruct(
                [
                    # 同一偏好/做法/事实的不同表述要合并
                    "同一个偏好、同一条做法、同一个事实的不同表述要合并；",
                    # 合并后的 statement 是规则，不是原句拼接
                    "合并后的 statement 是一条规则，不是原句拼接；",
                    # member_ids 列出被合并进来的 candidate_id
                    "member_ids 列出被合并进来的 candidate_id；",
                    # 独立候选也要输出，member_ids 只放它自己
                    "独立的候选也要输出，member_ids 只放它自己；",
                    # 不要发明候选里没有的内容
                    "不要发明候选里没有的内容。",
                ]
            )
            .output(
                {
                    # 合并后的记忆列表
                    "merged_memories": [
                        {
                            # 合并后的陈述
                            "statement": ("str",),
                            # 类型
                            "type": ("str", "user_preference | fact | lesson"),
                            # 被合并的 candidate_id 列表
                            "member_ids": [("str",)],
                        }
                    ]
                }
            )
            .async_start()
        )
        # 校验返回结构，缺失字段则视为瞬时解析失败，触发重试
        if not isinstance(result, dict) or not isinstance(result.get("merged_memories"), list):
            raise RuntimeError("transient_model_parse_failed: merge returned invalid structure")
        return result

    # 用重试包装器执行请求
    result = await run_model_request_with_retry(request)
    # 返回合并后的记忆列表
    return result["merged_memories"]


def promotion_reason(
    merged_type: str,
    members: list[dict[str, Any]],
    supporting_event_ids: list[str],
    event_by_id: dict[str, dict[str, Any]],
) -> str | None:
    """根据证据强度判断是否晋升，返回晋升理由或 None（暂留）。"""
    # 收集所有成员出现的 session 集合
    supporting_sessions = {member["session_id"] for member in members}
    # 检查支撑事件中是否有失败的工具调用
    failure_backed = any(
        event_by_id[event_id].get("status") == "failed"
        for event_id in supporting_event_ids
        if event_id in event_by_id
    )
    # 检查是否为用户显式要求长期生效的偏好
    explicit_durable = merged_type == "user_preference" and any(member.get("durable") for member in members)
    # 跨会话出现 >= 2 次：可晋升，理由为反复出现
    if len(supporting_sessions) >= 2:
        return "repeated_across_sessions"
    # 有工具失败证据：可晋升，理由为失败教训
    if failure_backed:
        return "tool_failure_evidence"
    # 用户显式要求长期生效：可晋升，理由为显式用户指令
    if explicit_durable:
        return "explicit_user_instruction"
    # 证据不足，返回 None 表示暂留
    return None


async def main() -> None:
    """主流程：配置模型 -> 读输入 -> 按项目合并候选 -> 判断晋升 -> 写产物。"""
    # 配置模型
    configure_model()
    # 校验三个输入文件存在
    for path in (CANDIDATES_PATH, CONSOLIDATED_PATH, EVENT_INDEX_PATH):
        if not path.is_file():
            raise RuntimeError(f"缺少 {path.name}，请先运行 scripts/03_extract_consolidated.py。")

    # 读取候选记忆
    candidates = read_jsonl(CANDIDATES_PATH)
    # 读取会话级摘要
    consolidated = read_jsonl(CONSOLIDATED_PATH)
    # 把事件索引按 event_id 建 dict，便于 O(1) 查找
    event_by_id = {event["event_id"]: event for event in read_jsonl(EVENT_INDEX_PATH)}
    # 把会话摘要按 session_id 建 dict
    episode_by_session = {row["session_id"]: row for row in consolidated}

    # 已晋升的语义规则行
    semantic_rows: list[dict[str, Any]] = []
    # 暂留候选行
    kept_rows: list[dict[str, Any]] = []
    # 按项目分组候选
    candidates_by_project: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for candidate in candidates:
        candidates_by_project[candidate["project_id"]].append(candidate)

    # 规则序号，从 1 开始
    rule_index = 1
    # 按项目逐组合并候选并判断晋升
    for project_id, project_candidates in candidates_by_project.items():
        # 调用模型合并同义候选
        merged_memories = await merge_candidates(project_candidates)
        # 按 candidate_id 建立查找表
        candidate_by_id = {candidate["candidate_id"]: candidate for candidate in project_candidates}
        # 遍历每条合并后的记忆
        for merged in merged_memories:
            # 取出被合并的成员候选
            members = [
                candidate_by_id[member_id]
                for member_id in (merged.get("member_ids") or [])
                if member_id in candidate_by_id
            ]
            # 成员为空则跳过
            if not members:
                continue
            # 汇总所有成员的支撑事件 id，去重并排序
            supporting_event_ids = sorted(
                {event_id for member in members for event_id in member["supported_event_ids"]}
            )
            # 汇总所有成员出现的 session_id，去重并排序
            supporting_sessions = sorted({member["session_id"] for member in members})
            # 判断是否可晋升及晋升理由
            reason = promotion_reason(str(merged.get("type")), members, supporting_event_ids, event_by_id)
            # 无理由：证据不足，写入暂留候选
            if reason is None:
                kept_rows.append(
                    {
                        "project_id": project_id,
                        "statement": merged["statement"],
                        "member_ids": merged.get("member_ids", []),
                        "reason": "not_enough_evidence",
                    }
                )
                continue

            # 写入晋升后的语义规则
            semantic_rows.append(
                {
                    # 规则 id，三位数字补零
                    "rule_id": f"rule_{rule_index:03d}",
                    "project_id": project_id,
                    # 规则种类，取自映射表，缺省 project_rule
                    "kind": SEMANTIC_KIND_BY_TYPE.get(str(merged.get("type")), "project_rule"),
                    # 规则陈述
                    "rule": merged["statement"],
                    # 晋升理由
                    "promotion_reason": reason,
                    # 支撑事件 id 列表
                    "supporting_event_ids": supporting_event_ids,
                    # 支撑会话 id 列表
                    "supporting_sessions": supporting_sessions,
                    # 派生来源：每个支撑会话的摘要
                    "derived_from": [
                        {
                            "session_id": session_id,
                            "summary": episode_by_session.get(session_id, {}).get("summary", ""),
                        }
                        for session_id in supporting_sessions
                    ],
                }
            )
            # 规则序号自增
            rule_index += 1

    # 生成晋升报告
    report = {
        # 晋升规则数
        "semantic_count": len(semantic_rows),
        # 暂留候选数
        "kept_count": len(kept_rows),
        # 规则明细列表
        "rules": [
            {
                "rule_id": row["rule_id"],
                "project_id": row["project_id"],
                "kind": row["kind"],
                "reason": row["promotion_reason"],
                "rule": row["rule"],
            }
            for row in semantic_rows
        ],
    }

    # 写三个产物文件
    write_jsonl(SEMANTIC_PATH, semantic_rows)
    write_jsonl(KEPT_PATH, kept_rows)
    # 报告是单个 JSON 文件，用 indent=2 格式化
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # 打印 semantic 阶段的产出信息
    print_json(
        {
            # 当前阶段
            "stage": "semantic",
            # 输出文件列表
            "outputs": [
                str(SEMANTIC_PATH.relative_to(LESSON_DIR)),
                str(KEPT_PATH.relative_to(LESSON_DIR)),
                str(REPORT_PATH.relative_to(LESSON_DIR)),
            ],
            # 晋升规则数
            "semantic_count": len(semantic_rows),
            # 暂留候选数
            "kept_count": len(kept_rows),
        }
    )


# 脚本直接运行入口
if __name__ == "__main__":
    # 使用 asyncio 运行 main
    asyncio.run(main())
