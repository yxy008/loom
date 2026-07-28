# Spec: Agent Loom 运行时行为规范 —— PLAN-ACT-OBSERVE-REFLECT 闭环

## 元数据

- **spec_id**: agent-harness-behavior-pla-orc
- **状态**: implemented
- **类型**: 行为规范（对应原始 spec 阶段二 Requirement "主 Agent Loop 闭环"）
- **关联原始 spec**: `.trae/specs/plan-coding-agent-harness/spec.md` 阶段二
- **关联 SubTask**: `.trae/specs/plan-coding-agent-harness/tasks.md` Task 4-5
- **创建时间**: 2026-07-06
- **最后更新**: 2026-07-11
- **作者**: spec 治理整理

---

## 1. 背景与目标

### 1.1 现状

原始 spec `.trae/specs/plan-coding-agent-harness/spec.md` 的阶段二定义了"编排与行动 Loop"的顶层需求：
- 主 Agent Loop：实现"推理-决策-行动-观察"闭环（T1），基于 ReAct/Plan-Execute 模式
- 任务契约对象：意图、范围、验收证据、预算、升级条件外部化
- 预算与停止控制：step/time/cost budget、no-progress 检测、重试与升级策略
- 状态机：定义任务生命周期状态流转

这些需求已在 `src/agent/` 模块中实现，但原始 spec 仅为顶层规划，缺少细化的行为契约。

### 1.2 目标

本 spec 将原始阶段二的需求细化为可验证的行为契约，覆盖：
- AgentLoop 状态机（PLAN-ACT-OBSERVE-REFLECT 闭环）
- Decider 决策契约（模型输出到 Action 的结构化转换）
- 工具执行与重试策略
- 预算控制与无进展检测
- 过早完成检测与驳回机制

### 1.3 非目标

- 不覆盖具体工具的实现行为（属工具层 spec）
- 不覆盖多 Agent 编排（属 orchestrator 层 spec）
- 不覆盖 IDE 集成（属 ide-integration spec）

---

## 2. 契约

### 2.1 状态机定义

AgentLoop 状态机定义在 `src/agent/state.py`，状态转移如下：

```
PLAN ──(tool_call)──→ ACT ──(success)──→ OBSERVE ──→ REFLECT ──→ PLAN
  │                     │                                              │
  │                     └──(fail)──────→ OBSERVE ──→ REFLECT ──→ PLAN  │
  │                                                                     │
  └──(stop)──→ 验收 ──(通过)──→ DONE                                     │
  └──(fail)──→ FAILED                                                    │
                                                                          │
  └──(预算耗尽)──→ FAILED                                                │
  └──(无进展超限)──→ FAILED 或 replan                                     │
```

### 2.2 Decider 决策契约

模型输出必须通过 `_parse_action` 解析，合法输出格式：

```json
{
  "kind": "tool_call | stop | fail",
  "tool_name": "工具名称（tool_call 时必填）",
  "args": { "参数名": "参数值" },
  "reason": "决策理由"
}
```

自动修正规则：
- `kind=stop` 但 `reason` 含"调用工具 xxx" → 自动转为 `tool_call`
- 模型 response 非 dict 结构 → 降级为 `fail`

### 2.3 工具执行与重试

见 `spec/retry-escalation/spec.md`，本 spec 引用其行为：

- 确定性失败（`retry_kind=deterministic`）：不重试，直接回 PLAN
- 瞬时性失败（`retry_kind=transient` 或未标注）：按 `max_tool_retries` 重试
- 重试耗尽：回 PLAN（而非直接 FAILED），除非 `on_tool_failure="fail"`

### 2.4 预算控制

AgentLoop 每步开始前检查 4 项预算指标：

| 指标 | 配置字段 | 触发行为 |
|------|----------|----------|
| 步数 | `Budget.max_steps` | FAILED |
| 时间 | `Budget.max_time_seconds` | FAILED |
| Token | `Budget.max_cost_tokens` | FAILED |
| 无进展步数 | `Budget.max_no_progress_steps` | replan/escalate/fail |

### 2.5 过早完成检测

模型声明 `stop` 时，AgentLoop 执行 `_verify_completion()`：
- 验收未通过 → 构造反馈 Observation，回到 PLAN 继续执行
- 最多允许 `_MAX_PREMATURE_STOPS = 3` 次过早 stop
- 超限后进入 FAILED

---

## 3. 验收标准

### AC-1: 状态机闭环

- 给定一个需要多步工具调用的任务
- 当 AgentLoop 运行时
- 则 trace 中至少包含一次 PLAN-ACT-OBSERVE-REFLECT 完整闭环
- 状态转移符合 2.1 节定义

### AC-2: Decider 结构化输出

- 给定模型返回合法结构化输出
- 当 `_parse_action` 解析时
- 则返回 Action 对象，kind 为 `tool_call` / `stop` / `fail` 之一
- 非法 kind 值抛 `ValueError`

### AC-3: 自动修正 stop→tool_call

- 给定模型输出 `kind=stop` 但 `reason` 含"调用工具 xxx"
- 当 `_parse_action` 解析时
- 则自动修正为 `kind=tool_call`，tool_name 为 reason 中提到的工具

### AC-4: 预算耗尽

- 给定 `Budget(max_steps=1)`
- 当 AgentLoop 执行超过 1 步
- 则进入 FAILED，failure_reason 含预算描述

### AC-5: 过早 stop 驳回

- 给定模型连续输出 `kind=stop` 但验收未通过
- 当 AgentLoop 运行
- 则前 3 次被驳回回 PLAN，第 4 次进入 FAILED

### AC-6: 多轮对话历史

- 给定一个需要多步决策的任务
- 当 Decider 跨步调用时
- 则 ContextWindow 中的消息序列包含：初始 user 消息 + 每步 assistant 决策 + 每步工具结果

### AC-7: 上下文压缩优先级

- 给定 ContextWindow 包含不同 category 的消息
- 当字符预算不足时
- 则 `file_content` 类消息最先丢弃，`reasoning` 类最后丢弃

---

## 4. 实现锚点

### 4.1 核心改动点

| 文件 | 位置 | 职责 |
|------|------|------|
| `src/agent/loop.py` | `run()` L131- | 主状态机循环 |
| `src/agent/loop.py` | `_execute_with_retry()` | 工具执行与重试 |
| `src/agent/loop.py` | `_verify_completion()` | 验收检查 |
| `src/agent/decider.py` | `decide()` L182- | 决策入口 |
| `src/agent/decider.py` | `_parse_action()` | 解析模型输出 |
| `src/agent/decider.py` | `_update_conversation_history()` | 多轮对话管理 |
| `src/agent/state.py` | `AgentState` | 状态枚举 |
| `src/agent/types.py` | `Action`, `Observation` | 数据结构 |
| `src/context/window.py` | `ContextWindow` | 消息窗口管理 |
| `src/context/compactor.py` | `ContextCompactor` | 上下文压缩 |
| `src/contract/types.py` | `Budget` | 预算配置 |

### 4.2 不改动点

- `ToolResult` / `Observation` 数据结构（沿用现有 `metadata` 字段）
- `Action` 数据结构（沿用现有 `kind/tool_name/args/reason` 字段）
- `EscalationPolicy` 结构（沿用 `on_tool_failure` / `max_tool_retries`）

---

## 5. 兼容影响

### 5.1 向后兼容

- 本 spec 整理的是已实现行为，不引入新行为
- 所有验收标准均有对应测试用例覆盖
- 现有测试无需调整

### 5.2 行为约束

- Decider 的自动修正（stop→tool_call）是隐式行为，模型可能感知不到
- 过早 stop 驳回机制可能让模型觉得"明明说完成了还被驳回"
- 这些行为在 `decider.py` 和 `loop.py` 中有明确注释

### 5.3 测试影响

本 spec 对应的测试用例（均通过）：

| 测试文件 | 测试函数 | 对应 AC |
|----------|----------|---------|
| `test_agent_loop.py` | `test_loop_basic_plan_act_observe` | AC-1 |
| `test_agent_loop.py` | `test_loop_decider_output` | AC-2 |
| `test_agent_loop.py` | `test_loop_premature_stop` | AC-5 |
| `test_agent_loop.py` | `test_loop_budget_exhausted` | AC-4 |
| `test_multi_turn_history.py` | `test_multi_turn_conversation` | AC-6 |
| `test_smart_compaction.py` | `test_compaction_priority` | AC-7 |
| `test_agent_state.py` | `test_state_transitions` | AC-1 |

---

## 6. 完成定义（Definition of Done）

- [x] 本 spec 经评审确认
- [x] `src/agent/loop.py` 状态机实现完整（PLAN-ACT-OBSERVE-REFLECT）
- [x] `src/agent/decider.py` 结构化输出解析与自动修正
- [x] 预算控制：步数、时间、Token、无进展检测
- [x] 过早 stop 驳回（_MAX_PREMATURE_STOPS = 3）
- [x] 多轮对话历史管理（ContextWindow）
- [x] 上下文压缩优先级（file_content 最先丢，reasoning 最后丢）
- [x] 全部对应测试通过
- [x] pyright 静态检查通过（0 errors）