"""实战 1：只用 raw 文件做召回，观察为什么需要记忆整理。

这个脚本故意不用 Workspace，也不用向量库：
1. 读取仿真长对话；
2. 原样写成 raw_events.jsonl；
3. 用最朴素的文件检索找相关片段；
4. 观察 raw 片段不是可直接遵守的长期记忆。
"""

# 启用延迟注解评估，便于在类型注解中引用尚未定义的类型
from __future__ import annotations

# 导入 json 模块，用于序列化和反序列化 JSON 数据
import json
# 导入 re 模块，用于正则表达式匹配（关键词切分）
import re
# 导入 shutil 模块，用于删除整个目录树
import shutil
# 导入 Path 类，用于跨平台路径操作
from pathlib import Path
# 导入 Any 类型，表示任意类型
from typing import Any

# 课程根目录：脚本所在目录的上一级
LESSON_DIR = Path(__file__).resolve().parents[1]
# 本次实战的演示运行根目录
DEMO_ROOT = LESSON_DIR / ".demo_runs" / "raw_only_context"
# raw 事件流文件路径
RAW_PATH = DEMO_ROOT / "raw_events.jsonl"
# 用于检索演示的新任务描述
NEW_TASK = "给一家三口规划上海两天家庭游，最终路线要可执行。"


def print_json(data: Any) -> None:
    """以格式化的 JSON 方式打印数据，便于人工阅读。"""
    # 使用 ensure_ascii=False 保留中文，indent=2 缩进两空格，default=str 兜底处理非序列化对象
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def read_material_events() -> list[dict[str, Any]]:
    """从 materials 目录读取仿真长对话事件流。"""
    # 仿真长对话文件路径
    trace_path = LESSON_DIR / "materials" / "simulated_long_conversation.jsonl"
    # 按行读取并解析为 dict 列表，跳过空行
    return [
        json.loads(line)
        for line in trace_path.read_text(encoding="utf-8").splitlines()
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


def score_raw_event(event: dict[str, Any], query: str) -> int:
    """演示用的朴素文本检索：只数关键词重叠，不理解语义。"""
    # 取事件文本，缺失时为空字符串
    text = str(event.get("text", ""))
    # 用正则切分查询：连续两个汉字 或 英文/数字串
    query_tokens = set(re.findall(r"[一-鿿]{2}|[a-zA-Z0-9]+", query))
    # 统计查询词在事件文本中出现的个数，作为分数
    return sum(1 for token in query_tokens if token in text)


def main() -> None:
    """主流程：写 raw 文件 -> 朴素检索 -> 打印观察结论。"""
    # 如果旧的演示目录存在，先整体删除，保证干净环境
    if DEMO_ROOT.exists():
        shutil.rmtree(DEMO_ROOT)

    # 读取仿真事件流
    events = read_material_events()
    # 原样写入 raw 文件
    write_jsonl(RAW_PATH, events)

    # 只保留 travel-agent 项目的对话事件
    travel_events = [event for event in events if event["project_id"] == "travel-agent"]
    # 按分数降序排序，分数相同时按 turn 升序（更早的对话优先）
    ranked = sorted(
        travel_events,
        key=lambda event: (score_raw_event(event, NEW_TASK), -int(event["turn"])),
        reverse=True,
    )

    # 打印本次实战的观察结果
    print_json(
        {
            # raw 文件相对课程根目录的路径
            "raw_file": str(RAW_PATH.relative_to(LESSON_DIR)),
            # 总事件数量
            "raw_event_count": len(events),
            # 当前要处理的新任务
            "new_task": NEW_TASK,
            # 取前 5 条最相关的 raw 片段作为召回结果
            "raw_recall_items": [
                {
                    "event_id": event["event_id"],
                    "session_id": event["session_id"],
                    "role": event["role"],
                    "text": event["text"],
                }
                for event in ranked[:5]
            ],
            # 观察结论：raw 检索拿到的是历史流水片段，不是可直接遵守的长期规则
            "observation": "raw 检索拿到的是历史流水片段，不是可直接遵守的长期规则。",
        }
    )


# 脚本直接运行入口
if __name__ == "__main__":
    main()
