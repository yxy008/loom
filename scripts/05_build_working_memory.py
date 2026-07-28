"""实战 5：semantic / consolidated -> working memory。

输入：
- memory/semantic_rules.jsonl
- memory/consolidated_sessions.jsonl

输出：
- memory/task_brief.json

working memory 不是新的长期存储层，而是当前任务的临时记忆包。
"""

# 启用延迟注解评估，便于在类型注解中引用尚未定义的类型
from __future__ import annotations

# 导入 json 模块，用于序列化和反序列化 JSON 数据
import json
# 导入 Path 类，用于跨平台路径操作
from pathlib import Path
# 导入 Any 类型，表示任意类型
from typing import Any

# 课程根目录：脚本所在目录的上一级
LESSON_DIR = Path(__file__).resolve().parents[1]
# 记忆文件存放目录
MEMORY_DIR = LESSON_DIR / ".demo_runs" / "file_memory_layers" / "memory"
# 语义规则文件路径（输入）
SEMANTIC_PATH = MEMORY_DIR / "semantic_rules.jsonl"
# 会话级摘要文件路径（输入）
CONSOLIDATED_PATH = MEMORY_DIR / "consolidated_sessions.jsonl"
# 任务记忆包文件路径（输出）
TASK_BRIEF_PATH = MEMORY_DIR / "task_brief.json"

# 当前要处理的新任务描述
NEW_TASK = "带5岁的女儿去上海玩两天，孩子一直想去迪士尼乐园，帮我出行程，最终路线要可执行。"
# 当前任务所属项目
PROJECT_ID = "travel-agent"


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


def score_text(text: str, query: str) -> int:
    """文件版基础召回：关键词重叠越多，越靠前。"""
    # 预置关键词列表，覆盖亲子出行常见的场景词
    keywords = ["孩子", "亲子", "路线", "检查", "远距离", "迪士尼", "环球", "兵马俑", "午休", "午睡"]
    # 文本与查询同时命中关键词，每个加 2 分（强相关）
    return sum(2 for keyword in keywords if keyword in text and keyword in query) + sum(
        # 文本命中关键词，每个加 1 分（弱相关）
        1 for keyword in keywords if keyword in text
    )


def main() -> None:
    """主流程：校验输入 -> 取规则 -> 排序会话 -> 写任务记忆包 -> 打印阶段结果。"""
    # 校验两个输入文件存在
    for path in (SEMANTIC_PATH, CONSOLIDATED_PATH):
        if not path.is_file():
            raise RuntimeError(f"缺少 {path.name}，请先运行 scripts/04_promote_semantic.py。")

    # 只保留当前项目的语义规则
    semantic_rules = [
        row for row in read_jsonl(SEMANTIC_PATH)
        if row["project_id"] == PROJECT_ID
    ]
    # 只保留当前项目的会话摘要
    consolidated = [
        row for row in read_jsonl(CONSOLIDATED_PATH)
        if row["project_id"] == PROJECT_ID
    ]

    # 对会话摘要按与新任务的相关度排序，分数高者靠前
    ranked_episodes = sorted(
        consolidated,
        key=lambda row: score_text(row["summary"], NEW_TASK),
        reverse=True,
    )

    # 组装任务记忆包
    task_brief = {
        # 当前任务
        "task": NEW_TASK,
        # 所属项目
        "project_id": PROJECT_ID,
        # 稳定规则列表：全部当前项目规则
        "stable_rules": [
            {
                "rule_id": row["rule_id"],
                "kind": row["kind"],
                "rule": row["rule"],
                "promotion_reason": row["promotion_reason"],
            }
            for row in semantic_rules
        ],
        # 选中的会话摘要：只取最相关的前 2 条
        "selected_episodes": [
            {
                "session_id": row["session_id"],
                "summary": row["summary"],
            }
            for row in ranked_episodes[:2]
        ],
        # 源文件列表，便于追溯
        "source_files": [
            str(SEMANTIC_PATH.relative_to(LESSON_DIR)),
            str(CONSOLIDATED_PATH.relative_to(LESSON_DIR)),
        ],
    }

    # 写入任务记忆包 JSON 文件
    TASK_BRIEF_PATH.write_text(
        json.dumps(task_brief, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 打印 working memory 阶段的产出信息
    print_json(
        {
            # 当前阶段
            "stage": "working_memory",
            # 输出文件路径
            "output": str(TASK_BRIEF_PATH.relative_to(LESSON_DIR)),
            # 稳定规则数
            "stable_rule_count": len(task_brief["stable_rules"]),
            # 选中会话数
            "selected_episode_count": len(task_brief["selected_episodes"]),
        }
    )


# 脚本直接运行入口
if __name__ == "__main__":
    main()
