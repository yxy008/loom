"""实战 7：从文件记忆中唤起新任务需要的 working memory。

前置步骤：先运行 scripts/02-05，或运行 scripts/06_heartbeat_trigger.py。
本脚本不引入 Workspace，只读取已经暂存的 task_brief.json。
"""

# 启用延迟注解评估，便于在类型注解中引用尚未定义的类型
from __future__ import annotations

# 导入 json 模块，用于解析 task_brief.json
import json
# 导入 Path 类，用于跨平台路径操作
from pathlib import Path
# 导入 Any 类型，表示任意类型
from typing import Any

# 课程根目录：脚本所在目录的上一级
LESSON_DIR = Path(__file__).resolve().parents[1]
# 记忆文件存放目录
MEMORY_DIR = LESSON_DIR / ".demo_runs" / "file_memory_layers" / "memory"
# 任务记忆包文件路径（输入）
TASK_BRIEF_PATH = MEMORY_DIR / "task_brief.json"


def print_json(data: Any) -> None:
    """以格式化的 JSON 方式打印数据，便于人工阅读。"""
    # 使用 ensure_ascii=False 保留中文，indent=2 缩进两空格，default=str 兜底处理非序列化对象
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def main() -> None:
    """主流程：校验 task_brief 存在 -> 读取 -> 打印新任务唤起结果。"""
    # 校验 task_brief.json 存在，缺失则提示前置步骤
    if not TASK_BRIEF_PATH.is_file():
        raise RuntimeError(
            "缺少 task_brief.json，请先按顺序运行 scripts/02_collect_raw.py 到 "
            "scripts/05_build_working_memory.py，或直接运行 scripts/06_heartbeat_trigger.py。"
        )

    # 读取并解析任务记忆包
    task_brief = json.loads(TASK_BRIEF_PATH.read_text(encoding="utf-8"))
    # 打印新任务唤起后的结果
    print_json(
        {
            # 当前任务
            "task": task_brief["task"],
            # 稳定规则：只取规则文本
            "stable_rules": [
                rule["rule"]
                for rule in task_brief["stable_rules"]
            ],
            # 选中的会话摘要
            "selected_episodes": task_brief["selected_episodes"],
            # 源文件列表
            "source_files": task_brief["source_files"],
            # 观察结论：唤起的是整理后的规则和摘要，不再是 raw 流水
            "observation": "新任务拿到的是整理后的规则和摘要，不再是 raw 对话流水。",
        }
    )


# 脚本直接运行入口
if __name__ == "__main__":
    main()
