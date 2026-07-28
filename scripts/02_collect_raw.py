"""实战 2：收集 raw episodic memory。

输入：materials/simulated_long_conversation.jsonl
输出：.demo_runs/file_memory_layers/memory/raw_events.jsonl

raw 层只做一件事：把事件流完整保存下来，不总结、不判断价值。
"""

# 启用延迟注解评估，便于在类型注解中引用尚未定义的类型
from __future__ import annotations

# 导入 json 模块，用于序列化和反序列化 JSON 数据
import json
# 导入 shutil 模块，用于删除整个目录树
import shutil
# 导入 Path 类，用于跨平台路径操作
from pathlib import Path
# 导入 Any 类型，表示任意类型
from typing import Any

# 课程根目录：脚本所在目录的上一级
LESSON_DIR = Path(__file__).resolve().parents[1]
# 本次实战的演示运行根目录
DEMO_ROOT = LESSON_DIR / ".demo_runs" / "file_memory_layers"
# 记忆文件存放目录
MEMORY_DIR = DEMO_ROOT / "memory"
# raw 事件流文件路径
RAW_PATH = MEMORY_DIR / "raw_events.jsonl"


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


def main() -> None:
    """主流程：清空旧目录 -> 读材料 -> 写 raw 文件 -> 打印阶段结果。"""
    # 如果旧的演示目录存在，先整体删除，保证干净环境
    if DEMO_ROOT.exists():
        shutil.rmtree(DEMO_ROOT)
    # 创建记忆目录，parents=True 表示父目录也一并创建
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)

    # 读取仿真事件流
    events = read_material_events()
    # 原样写入 raw 文件，不做任何加工
    write_jsonl(RAW_PATH, events)

    # 打印 raw 阶段的产出信息
    print_json(
        {
            # 当前阶段名称
            "stage": "raw",
            # 输出文件相对课程根目录的路径
            "output": str(RAW_PATH.relative_to(LESSON_DIR)),
            # 写入的事件总数
            "event_count": len(events),
            # 去重后出现过的所有 session_id，排序输出
            "sessions": sorted({event["session_id"] for event in events}),
        }
    )


# 脚本直接运行入口
if __name__ == "__main__":
    main()
