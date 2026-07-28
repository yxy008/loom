# Spec: 重试与升级策略 —— 确定性失败与瞬时性失败分流

## 元数据

- **spec\_id**: retry-escalation-deterministic-vs-transient
- **状态**: implemented
- **类型**: 行为规范补丁（针对现有"重试与升级策略"的细化）
- **关联 spec**: `.trae/specs/plan-coding-agent-harness/spec.md` Requirement "主 Agent Loop 闭环"
- **关联 SubTask**: `tasks.md` SubTask 5.4 "实现重试与升级策略（工具失败重试、预算耗尽升级）"
- **创建时间**: 2026-07-08
- **作者**: spec 治理补丁

***

## 1. 背景与问题

### 1.1 现象

执行 `file_edit(old_string='ma', ...)` 时，因 `old_string` 在文件中出现 4 次触发唯一性校验失败，
AgentLoop 在 `_execute_with_retry` 中用**同一个 action** 重试 N 次（结果必然相同），
重试耗尽后直接进入 `AgentState.FAILED`，任务以"工具失败且重试耗尽"终止。

### 1.2 根因

`src/agent/loop.py` `_execute_with_retry` 把"重试"实现为"同 action 静默重跑"，
重试过程中 Decider 不参与，重试耗尽后不把失败 Observation 喂回 Decider。

这种实现只适用于**瞬时性失败**（网络 503、超时、文件锁等，同 action 重跑可能成功），
对**确定性失败**（参数校验、前置条件、唯一性校验、文件不存在等，同 action 重跑必然失败）无效。

### 1.3 spec 偏离确认

现有 spec `.trae/specs/plan-coding-agent-harness/spec.md` 已有高层原则：

> **Scenario: 基于观察调整行动**
>
> - WHEN Agent 执行测试后收到失败结果
> - THEN 下一步行动根据失败信息决定修改哪段代码，**而不是继续原计划**

该 Scenario 已隐含"失败应回规划让 Decider 重新决策"，但"重试与升级策略"在 spec 中**只点了能力名，
未展开 Scenario**（阶段二描述 L23 不是可验收的 Requirement）。本补丁补齐这一缺口。

***

## 2. 契约：失败分类信号

### 2.1 信号定义

工具在返回 `ToolResult.failure_result(...)` 时，**SHALL** 通过 `metadata` 字段标注失败类别：

| metadata key | 取值                | 语义                                                | 重试策略                                      |
| ------------ | ----------------- | ------------------------------------------------- | ----------------------------------------- |
| `retry_kind` | `"transient"`     | 瞬时性失败：同 action 重跑可能成功（网络 503、超时、资源临时占用）           | 按 `max_tool_retries` 同 action 重跑          |
| `retry_kind` | `"deterministic"` | 确定性失败：同 action 重跑必然失败（参数校验、前置条件、唯一性校验、文件不存在、权限拒绝） | **不重跑**，立即将失败 Observation 喂回 Decider 重新决策 |
| `retry_kind` | 未标注               | 默认按 `"transient"` 处理（向后兼容）                        | 同 action 重跑                               |

### 2.2 信号传递路径

信号通过现有字段透传，**不改变** **`ToolResult`** **/** **`Observation`** **的结构**：

```
Tool.failure_result(error=..., retry_kind="deterministic")
  -> ToolResult.metadata["retry_kind"] = "deterministic"
  -> ToolRegistry.execute() 转换时 **result.metadata 透传
  -> Observation.metadata["retry_kind"] = "deterministic"
  -> AgentLoop._execute_with_retry() 从 observation.metadata 读取
```

实现锚点：`src/tools/registry.py` L206-L215 已执行 `**result.metadata` 透传，无需修改。

### 2.3 与现有字段的关系

- `exit_code`：保留原语义（shell 退出码 / 通用错误码），**不**重载为失败分类信号
- `error`：保留原语义（人类可读错误信息），与 `retry_kind` 正交
- `hint`：保留为可选的可行动提示（如 `"read_file_first"`），与 `retry_kind` 正交

***

## 3. 新增 Scenario

### Scenario A: 确定性失败回规划（新增）

- **WHEN** 工具执行失败，且 `Observation.metadata["retry_kind"] == "deterministic"`
  （如 `file_edit` 的 `old_string` 不唯一、`file_read` 的文件不存在、参数校验失败）
- **THEN** 系统**不**对同一 action 进行重试，而是：
  1. 将该失败 Observation 加入观察历史
  2. 立即回到 PLAN 阶段，让 Decider 基于失败信息重新决策
  3. Decider 可选择换工具、换参数、先读取再编辑、或声明 fail
- **不**因单次确定性失败直接进入 `AgentState.FAILED`

### Scenario B: 瞬时性失败重试（新增，明确既有行为）

- **WHEN** 工具执行失败，且 `Observation.metadata["retry_kind"] == "transient"` 或未标注
  （如 `web_fetch` 的 503、`shell` 的网络命令超时）
- **THEN** 系统按 `EscalationPolicy.max_tool_retries` 对**同一 action** 重试
- 重试耗尽仍失败时，将失败 Observation 喂回 Decider 进入 PLAN（而非直接 FAILED）

### Scenario C: 重试耗尽不再直接 FAILED（修正既有行为）

- **WHEN** 瞬时性失败重试耗尽，或确定性失败已回规划但 Decider 多轮仍无法恢复
- **THEN** 系统**不**在工具层直接 `state = FAILED`，而是：
  - 将最终失败 Observation 喂回 Decider
  - 由 Decider 决定是否声明 `kind="fail"`，或由预算控制 / 无进展检测触发 FAILED
  - 仅当 `EscalationPolicy.on_tool_failure == "fail"` 时，工具失败才立即 FAILED（保留原语义）

***

## 4. 验收标准

### AC-1: 确定性失败不重试

- 给定 `file_edit` 的 `old_string` 不唯一（确定性失败）
- 当 AgentLoop 执行该 action
- 则 `tool_executor.execute` 对该 action **只调用 1 次**
- 且循环未进入 FAILED，而是进入 PLAN 重新决策

### AC-2: 瞬时性失败重试

- 给定 `shell` 工具返回 `retry_kind="transient"` 的失败
- 当 `EscalationPolicy.on_tool_failure="retry"`, `max_tool_retries=2`
- 则 `tool_executor.execute` 对该 action 调用 3 次（1 + 2 重试）
- 重试期间 Decider 不参与

### AC-3: 重试耗尽回规划

- 给定瞬时性失败重试耗尽
- 当最后一次重试返回失败 Observation
- 则该 Observation 被加入观察历史，状态机进入 PLAN（而非直接 FAILED）
- Decider 收到含 `retry_kind` 与累计重试次数的上下文

### AC-4: fail 策略保留原语义

- 给定 `EscalationPolicy.on_tool_failure="fail"`
- 当工具失败（无论 `retry_kind`）
- 则不重试、不回规划，直接 `AgentState.FAILED`

### AC-5: 默认值向后兼容

- 给定工具未标注 `retry_kind`（如现有 `shell` 工具的非 0 退出码）
- 当该工具失败
- 则按 `"transient"` 处理（同 action 重试），行为与补丁前一致

### AC-6: 确定性工具标注覆盖

- `file_edit` / `file_multi_edit` / `file_read` / `file_write` / `grep` / `glob`
  的所有 `failure_result` 调用**SHALL**标注 `retry_kind="deterministic"`
- `web_fetch` / `web_search` 的网络类失败**SHALL**标注 `retry_kind="transient"`
- `shell` 的参数校验失败标注 `"deterministic"`；命令非 0 退出码默认不标注（按 transient）

***

## 5. 实现锚点

### 5.1 核心改动点

| 文件                                         | 位置                              | 改动                                                            |
| ------------------------------------------ | ------------------------------- | ------------------------------------------------------------- |
| `src/agent/loop.py`                        | `_execute_with_retry` L482-L514 | 读取 `observation.metadata.get("retry_kind")`，确定性失败立即返回不重试      |
| `src/agent/loop.py`                        | ACT 阶段失败分支 L400-L409            | 重试耗尽不再直接 `state=FAILED`，改为回 PLAN（除非 `on_tool_failure="fail"`） |
| `src/tools/edit.py`                        | 所有 `failure_result` 调用          | 添加 `retry_kind="deterministic"`                               |
| `src/tools/file.py`                        | 所有 `failure_result` 调用          | 添加 `retry_kind="deterministic"`                               |
| `src/tools/search.py`                      | 所有 `failure_result` 调用          | 添加 `retry_kind="deterministic"`                               |
| `src/tools/web_fetch.py` / `web_search.py` | 网络类失败                           | 添加 `retry_kind="transient"`                                   |
| `src/tools/shell.py`                       | 参数校验失败（exit\_code=-1）           | 添加 `retry_kind="deterministic"`；命令退出码失败不标注                    |

### 5.2 不改动点

- `ToolResult` / `Observation` 数据结构（沿用现有 `metadata` 字段）
- `ToolRegistry.execute` 的转换逻辑（已透传 metadata）
- `EscalationPolicy` 结构（沿用 `on_tool_failure` / `max_tool_retries`）

***

## 6. 兼容影响

### 6.1 向后兼容

- 未标注 `retry_kind` 的工具按 `"transient"` 处理，行为与补丁前一致
- `on_tool_failure="fail"` 策略行为不变
- `ToolResult` / `Observation` 结构不变，序列化兼容

### 6.2 行为变化

- 确定性失败不再触发无意义重试（性能提升，避免重试预算浪费）
- 确定性失败不再直接 FAILED，给 Decider 修正机会（任务成功率提升）
- 瞬时性失败重试耗尽后不再直接 FAILED，回规划让 Decider 决策（行为变化，需测试覆盖）

### 6.3 测试影响

以下现有测试需调整（它们固化了补丁前的行为）：

| 测试                                                | 文件位置                                | 调整方向                                                                 |
| ------------------------------------------------- | ----------------------------------- | -------------------------------------------------------------------- |
| `test_loop_fails_when_retry_exhausted`            | `test/test_agent_loop.py` L336-L360 | 改为：重试耗尽后期望进入 PLAN 而非 FAILED；或改用 `on_tool_failure="fail"` 验证直接 FAILED |
| `test_loop_no_retry_on_fail_policy`               | `test/test_agent_loop.py` L363-L381 | 行为不变，无需改                                                             |
| `test_loop_retries_on_tool_failure_then_succeeds` | `test/test_agent_loop.py` L308-L333 | 行为不变（瞬时性失败重试），可在 Observation.metadata 显式标 `retry_kind="transient"`   |

新增测试：

- `test_loop_deterministic_failure_no_retry_back_to_plan`：确定性失败只调用 1 次，回 PLAN
- `test_loop_transient_retry_exhausted_back_to_plan`：瞬时失败重试耗尽回 PLAN（非直接 FAILED）

### 6.4 风险

- 确定性失败回规划后，若 Decider 始终重复同一错误 action，会触发"无进展检测"（现有机制 L94-L96），
  最终由无进展策略（`on_no_progress`）处理，不会无限循环
- 需确认无进展检测对"确定性失败 + 回规划"场景的有效性（见实现层设计文档第 6 节）

***

## 7. 完成定义（Definition of Done）

- [x] 本 spec 经评审确认
- [x] `src/agent/loop.py` `_execute_with_retry` 按 AC-1/AC-2 改造（L487-L531）
- [x] ACT 阶段失败分支按 AC-3/AC-4 改造（L399-L414）
- [x] 确定性工具的 `failure_result` 标注 `retry_kind="deterministic"`（10 个工具文件共 42 处）
- [x] 网络工具的网络失败标注 `retry_kind="transient"`（web_fetch / web_search）
- [x] 3 个现有测试按 6.3 节调整
- [x] 2 个新增测试编写并通过（deterministic_no_retry_back_to_plan / repeated_triggers_no_progress_escalation）
- [x] file_edit / file_multi_edit 的"不唯一"错误补 `hint="expand_context_to_be_unique"`
- [x] pyright 静态检查通过（0 errors）
- [x] pytest 全量通过（1616 passed）

