"""实战 6：心跳触发器。

分层整理已经拆成 scripts/02-05 四个文件脚本。
心跳本体不再写抽取逻辑，只负责：
1. 确保 raw 文件存在；
2. 对比 checkpoint，判断有没有新 raw 事件；
3. 有新事件时触发四层整理步骤；
4. 写回 heartbeat_state.json。
"""

# 启用延迟注解评估，便于在类型注解中引用尚未定义的类型
from __future__ import annotations

# 导入 asyncio，用于异步执行心跳流程
import asyncio
# 导入 json，用于读写状态文件
import json
# 导入 subprocess，用于调用其它脚本
import subprocess
# 导入 sys，用于取当前 Python 解释器路径
import sys
# 导入 Path 类，用于跨平台路径操作
from pathlib import Path
# 导入 Any 类型，表示任意类型
from typing import Any

# 从 Agently 导入 TriggerFlow 与运行时数据类，用于编排心跳流程
from agently import TriggerFlow, TriggerFlowRuntimeData

# 课程根目录：脚本所在目录的上一级
LESSON_DIR = Path(__file__).resolve().parents[1]
# 演示运行根目录
DEMO_ROOT = LESSON_DIR / ".demo_runs" / "file_memory_layers"
# 记忆文件存放目录
MEMORY_DIR = DEMO_ROOT / "memory"
# raw 事件流文件路径
RAW_PATH = MEMORY_DIR / "raw_events.jsonl"
# 心跳状态 checkpoint 文件路径
STATE_PATH = DEMO_ROOT / "heartbeat_state.json"

# 分层整理要执行的四个脚本，按顺序运行
STEP_SCRIPTS = [
    "scripts/02_collect_raw.py",
    "scripts/03_extract_consolidated.py",
    "scripts/04_promote_semantic.py",
    "scripts/05_build_working_memory.py",
]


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


def read_state() -> dict[str, Any]:
    """读取心跳 checkpoint 状态，不存在则返回初始状态。"""
    # 状态文件不存在：返回初始空状态
    if not STATE_PATH.is_file():
        return {"processed_event_ids": []}
    # 读取并解析状态 JSON
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def write_state(state: dict[str, Any]) -> None:
    """把心跳状态写回 checkpoint 文件。"""
    # 确保父目录存在
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    # 写入状态 JSON，indent=2 便于人工查看
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def adaptive_interval_seconds(new_count: int) -> int:
    """根据新事件数量自适应下一次心跳间隔（秒）。"""
    # 新事件 >= 10：高频，1 分钟一次
    if new_count >= 10:
        return 60
    # 新事件 >= 1：中频，5 分钟一次
    if new_count >= 1:
        return 300
    # 无新事件：低频，15 分钟一次
    return 900


def run_step(script: str) -> None:
    """用当前 Python 解释器执行某个分层整理脚本。"""
    # check=True 表示脚本非零退出时抛错
    subprocess.run([sys.executable, script], cwd=LESSON_DIR, check=True)


async def ensure_raw_file(data: TriggerFlowRuntimeData) -> dict[str, Any]:
    """心跳第一步：确保 raw 文件存在并加载事件 id 列表。"""
    # 如果 raw 文件不存在，先运行 02 脚本生成
    if not RAW_PATH.is_file():
        run_step(STEP_SCRIPTS[0])
    # 读取 raw 事件
    raw_events = read_jsonl(RAW_PATH)
    # 把 raw 事件 id 列表存入流程状态，emit=False 表示不对外广播
    await data.async_set_state("raw_event_ids", [event["event_id"] for event in raw_events], emit=False)
    # 返回本步骤产出
    return {"raw_event_count": len(raw_events)}


async def scan_checkpoint(data: TriggerFlowRuntimeData) -> dict[str, Any]:
    """心跳第二步：对比 checkpoint，找出尚未处理的新事件 id。"""
    # 取出上一步存入的 raw 事件 id 列表
    raw_event_ids = list(data.get_state("raw_event_ids", []) or [])
    # 读取 checkpoint 状态
    state = read_state()
    # 取已处理事件 id 集合
    processed = set(state.get("processed_event_ids", []))
    # 新事件 = raw 中存在但未处理过的
    new_event_ids = [event_id for event_id in raw_event_ids if event_id not in processed]
    # 把上一次完整状态存入流程状态，便于后续步骤使用
    await data.async_set_state("previous_state", state, emit=False)
    # 把新事件 id 列表存入流程状态
    await data.async_set_state("new_event_ids", new_event_ids, emit=False)
    # 返回新事件数量
    return {"new_event_count": len(new_event_ids)}


async def run_consolidation_steps(data: TriggerFlowRuntimeData) -> dict[str, Any]:
    """心跳第三步：有新事件时，依次运行 03-05 三个整理脚本。"""
    # 取上一步存入的新事件 id 列表
    new_event_ids = list(data.get_state("new_event_ids", []) or [])
    # 没有新事件：跳过整理，记录跳过原因
    if not new_event_ids:
        await data.async_set_state("steps_ran", [], emit=False)
        return {"skipped": True, "reason": "no_new_raw_events"}

    # 有新事件：依次运行 03-05 三个脚本（02 已在第一步或之前运行）
    for script in STEP_SCRIPTS[1:]:
        run_step(script)
    # 记录实际运行的脚本列表
    await data.async_set_state("steps_ran", STEP_SCRIPTS[1:], emit=False)
    # 返回运行情况
    return {"skipped": False, "steps_ran": STEP_SCRIPTS[1:]}


async def write_checkpoint(data: TriggerFlowRuntimeData) -> dict[str, Any]:
    """心跳第四步：更新 checkpoint 并生成心跳报告。"""
    # 取 raw 事件 id 列表
    raw_event_ids = list(data.get_state("raw_event_ids", []) or [])
    # 取本次新事件 id 列表
    new_event_ids = list(data.get_state("new_event_ids", []) or [])
    # 取上一次的完整状态
    previous_state = dict(data.get_state("previous_state", {}) or {})
    # 已处理事件 = 上次已处理 ∪ 本次新事件，排序输出
    processed = sorted(set(previous_state.get("processed_event_ids", [])) | set(new_event_ids))
    # 组装心跳报告
    report = {
        # 本次新事件数
        "new_raw_count": len(new_event_ids),
        # 累计已处理事件数
        "processed_event_count": len(processed),
        # 本次运行的脚本列表
        "steps_ran": list(data.get_state("steps_ran", []) or []),
        # 下一次心跳间隔（秒）
        "next_interval_seconds": adaptive_interval_seconds(len(new_event_ids)),
    }
    # 写回 checkpoint：已处理事件 id 与本次报告
    write_state(
        {
            # 如果没有任何新事件且 processed 为空，则用全量 raw_event_ids 兜底
            "processed_event_ids": processed or raw_event_ids,
            "last_report": report,
        }
    )
    # 把报告存入流程状态
    await data.async_set_state("heartbeat_report", report, emit=False)
    # 返回报告
    return report


def build_heartbeat_flow() -> TriggerFlow:
    """构建心跳流程：四步串联。"""
    # 创建名为 file-memory-heartbeat 的 TriggerFlow
    flow = TriggerFlow(name="file-memory-heartbeat")
    # 用 .to() 串联四步：确保 raw -> 扫描 checkpoint -> 运行整理 -> 写 checkpoint
    flow.to(ensure_raw_file, name="ensure_raw_file").to(
        scan_checkpoint, name="scan_checkpoint"
    ).to(
        run_consolidation_steps, name="run_consolidation_steps"
    ).to(
        write_checkpoint, name="write_checkpoint"
    )
    # 返回构建好的流程
    return flow


async def heartbeat_once() -> dict[str, Any]:
    """执行一次心跳：创建流程 -> 启动 -> 关闭并取报告。"""
    # 构建心跳流程
    flow = build_heartbeat_flow()
    # 创建执行实例：不使用 workspace，并发度为 1
    execution = flow.create_execution(workspace=False, concurrency=1)
    # 异步启动流程，传入初始数据 trigger=heartbeat
    await execution.async_start({"trigger": "heartbeat"})
    # 关闭执行并取出最终状态
    state = await execution.async_close()
    # 从状态中取心跳报告
    report = state.get("heartbeat_report")
    # 报告缺失则抛错
    if not isinstance(report, dict):
        raise RuntimeError("heartbeat did not produce a report")
    # 返回报告
    return report


async def main() -> None:
    """主流程：连续执行两次心跳，观察第一次跑全量、第二次跳过的差异。"""
    # 第一次心跳：会运行整理脚本
    first = await heartbeat_once()
    # 第二次心跳：没有新事件，应跳过整理
    second = await heartbeat_once()
    # 打印两次心跳报告
    print_json({"first_heartbeat": first, "second_heartbeat": second})


# 脚本直接运行入口
if __name__ == "__main__":
    # 使用 asyncio 运行 main
    asyncio.run(main())
