# 实现层修复方案：确定性失败与瞬时性失败分流

> 关联 spec: `spec/retry-escalation/spec.md`
> 状态: design（待评审后进入 implementation）
> 本文档只描述"怎么做"，不包含最终代码改动。代码改动在 spec 评审通过后另行执行。

---

## 1. 设计总览

### 1.1 目标
区分两类工具失败：
- **确定性失败**（参数校验、唯一性校验、文件不存在等）：同 action 重跑必然失败
- **瞬时性失败**（网络 503、超时等）：同 action 重跑可能成功

对前者**不重试**，立即回规划让 Decider 重新决策；对后者保留同 action 重试。

### 1.2 改动范围
| 层 | 文件 | 改动性质 |
|----|------|----------|
| 信号层 | 6 类工具的 `failure_result` 调用 | 新增 `retry_kind` metadata 参数 |
| 传递层 | 无 | 沿用 `registry.py` 已有的 `**result.metadata` 透传 |
| 决策层 | `loop.py` `_execute_with_retry` | 确定性失败短路返回 |
| 决策层 | `loop.py` ACT 失败分支 | 失败回 OBSERVE 而非直接 FAILED（`fail` 策略除外） |
| 测试层 | `test_agent_loop.py` 3 处 | 调整断言 + 新增 2 个测试 |

### 1.3 不改动
- `ToolResult` / `Observation` 数据结构（沿用 `metadata: dict`）
- `ToolRegistry.execute` 转换逻辑（已透传 metadata）
- `EscalationPolicy` 结构（沿用 `on_tool_failure` / `max_tool_retries`）
- 无进展检测逻辑（`_is_progress` 保持现状，见第 7 节协同分析）

---

## 2. 信号传递路径（已验证）

### 2.1 现有透传机制
`src/tools/registry.py` L206-L215 已执行：

```python
return Observation(
    tool_name=tool_name,
    success=result.success,
    output=result.output,
    error=result.error,
    metadata={
        "exit_code": result.exit_code,
        **result.metadata,  # ToolResult.metadata 全部透传
    },
)
```

工具调用 `ToolResult.failure_result(error=..., retry_kind="deterministic")` 时，
`retry_kind` 会作为 `**metadata` 被收入 `ToolResult.metadata`，再透传到 `Observation.metadata`。

### 2.2 验证结论
- 信号通道**已存在**，无需新开字段
- `failure_result` 签名 `def failure_result(cls, error, *, output="", exit_code=1, **metadata)` 已支持任意 metadata
- 改动只是"约定一个 key 名 + 在工具侧填值 + 在 loop 侧读值"

---

## 3. `_execute_with_retry` 改造方案

### 3.1 现状（src/agent/loop.py L482-L514）
```python
async def _execute_with_retry(self, action: Action) -> tuple[Observation, int]:
    policy = self.contract.escalation
    max_retries = policy.max_tool_retries if policy.on_tool_failure == "retry" else 0
    retries = 0
    last_observation = None
    while retries <= max_retries:
        observation = await self.tool_executor.execute(action)
        last_observation = observation
        if observation.success:
            return observation, retries
        retries += 1
    return last_observation, retries - 1
```

问题：不区分失败类别，对所有失败同 action 重跑。

### 3.2 改造后伪代码
```python
async def _execute_with_retry(self, action: Action) -> tuple[Observation, int]:
    policy = self.contract.escalation
    # fail 策略：不重试，由调用方决定是否直接 FAILED
    if policy.on_tool_failure == "fail":
        observation = await self.tool_executor.execute(action)
        return observation, 0

    max_retries = policy.max_tool_retries  # retry 策略
    retries = 0
    last_observation = None
    while retries <= max_retries:
        observation = await self.tool_executor.execute(action)
        last_observation = observation
        if observation.success:
            return observation, retries

        # 读取失败类别信号
        retry_kind = observation.metadata.get("retry_kind", "transient")
        if retry_kind == "deterministic":
            # 确定性失败：同 action 重跑必然失败，立即返回
            return observation, retries
        # 瞬时性失败：继续重试
        retries += 1

    return last_observation, retries - 1
```

### 3.3 改动要点
1. `fail` 策略保持原语义（不重试），但显式分离出来便于阅读
2. 确定性失败在第 1 次执行后立即返回（`retries=0`），不进入重试循环
3. 瞬时性失败按 `max_tool_retries` 重试，行为不变
4. 返回值 `(observation, retries)` 语义不变，调用方按原方式读取

### 3.4 边界情况
- `on_tool_failure="escalate"`：当前实现按 `max_retries=0` 处理（等价于 fail），
  本方案保持一致。若 spec 后续定义 escalate 语义，再单独处理
- 工具未标注 `retry_kind`：按 `"transient"` 默认值处理，向后兼容
- `observation.metadata` 为空 dict：`.get("retry_kind", "transient")` 返回默认值，安全

---

## 4. ACT 失败分支改造方案

### 4.1 现状（src/agent/loop.py L399-L409）
```python
current_observation = observation
if observation.success:
    state = AgentState.OBSERVE
else:
    # 工具失败且重试耗尽，进入 FAILED
    state = AgentState.FAILED
    error_msg = observation.error or observation.output
    failure_reason = f"工具失败且重试耗尽：{observation.tool_name} - {error_msg}"
```

问题：任何工具失败（含确定性失败、瞬时性失败重试耗尽）都直接 FAILED，
不把失败 Observation 喂回 Decider。

### 4.2 改造后伪代码
```python
current_observation = observation
if observation.success:
    state = AgentState.OBSERVE
else:
    # fail 策略：工具失败立即 FAILED（保留原语义）
    if self.contract.escalation.on_tool_failure == "fail":
        state = AgentState.FAILED
        error_msg = observation.error or observation.output
        failure_reason = f"工具失败（fail 策略）：{observation.tool_name} - {error_msg}"
    else:
        # retry 策略：失败回 OBSERVE，让 Decider 基于失败信息重新决策
        # 失败 Observation 会经过无进展检测，避免无限循环
        state = AgentState.OBSERVE
```

### 4.3 改动要点
1. `fail` 策略行为不变（直接 FAILED）
2. `retry` 策略下，无论确定性失败还是重试耗尽，都回 OBSERVE
3. 回 OBSERVE 而非直接 PLAN 的原因：
   - 复用现有的 `observations.append(current_observation)` 逻辑（L416）
   - 复用现有的无进展检测（L417-L421）
   - 复用现有的 REFLECT → PLAN 流转（L432-L435）
4. Decider 在下一轮 PLAN 调用 `decide(contract, observations)` 时，能看到失败 Observation
   （含 `metadata.retry_kind`、`metadata.exit_code` 等）

### 4.4 trace 与流式输出
失败回规划时，trace 应记录"失败回规划"事件，便于调试。建议在 ACT 失败分支追加：

```python
trace.append({
    "phase": "tool_failure_replan",
    "step": steps,
    "tool_name": observation.tool_name,
    "retry_kind": observation.metadata.get("retry_kind", "transient"),
    "retries": retries,
})
self._emit("tool_failure_replan", {
    "step": steps,
    "tool_name": observation.tool_name or "",
    "retry_kind": observation.metadata.get("retry_kind", "transient"),
    "error": observation.error or "",
})
```

---

## 5. 工具层标注清单

### 5.1 确定性失败标注（`retry_kind="deterministic"`）

以下工具的所有 `failure_result` 调用都应标注 `retry_kind="deterministic"`：

| 文件 | 行号（近似） | 失败场景 | 标注 |
|------|-------------|----------|------|
| `src/tools/edit.py` | L81, L88, L94, L104, L110, L119, L128, L142 | 文件不存在/非文件/old_string 空/编码错误/读取失败/old_string 不存在/不唯一/写回失败 | `retry_kind="deterministic"` |
| `src/tools/edit.py` (FileMultiEditTool) | L207, L213, L223, L229, L240, L248, L254, L262, L269, L284 | 同上批量场景 | `retry_kind="deterministic"` |
| `src/tools/file.py` | L57, L63, L72, L79, L138, L147 | 文件不存在/读取失败/编码错误/写入失败 | `retry_kind="deterministic"` |
| `src/tools/search.py` | L80, L95, L207 | 参数校验/路径无效/搜索失败 | `retry_kind="deterministic"` |
| `src/tools/skill_tool.py` | L72, L81 | skill 不存在/加载失败 | `retry_kind="deterministic"` |
| `src/tools/ask_user_tool.py` | L124, L140, L146, L153, L161 | 未注入 callback/输入空/用户取消 | `retry_kind="deterministic"` |
| `src/tools/task_tool.py` | L126, L163, L171, L181 | 模型未注入/调用失败/参数非法 | `retry_kind="deterministic"` |
| `src/tools/todo_write.py` | L132 | 写入失败 | `retry_kind="deterministic"` |
| `src/tools/shell.py` | L77, L94（exit_code=-1 的参数校验） | 参数校验失败 | `retry_kind="deterministic"` |

### 5.2 瞬时性失败标注（`retry_kind="transient"`）

| 文件 | 行号 | 失败场景 | 标注 |
|------|------|----------|------|
| `src/tools/web_fetch.py` | L107 | 网络错误（503、超时、连接失败） | `retry_kind="transient"` |
| `src/tools/web_search.py` | L86 | 网络错误 | `retry_kind="transient"` |

### 5.3 不标注（按默认 transient 处理）

| 文件 | 场景 | 原因 |
|------|------|------|
| `src/tools/shell.py` L112 | 命令非 0 退出码 | 命令失败可能是瞬时（网络命令）也可能是确定（语法错），保守按 transient，让 Decider 决定是否换命令 |

### 5.4 标注示例（以 edit.py L128-L133 为例）
```python
# 改造前
return ToolResult.failure_result(
    f"old_string 在文件中出现 {occurrence_count} 次，必须唯一: {path}",
    exit_code=1,
    path=str(path),
    occurrence_count=occurrence_count,
)

# 改造后
return ToolResult.failure_result(
    f"old_string 在文件中出现 {occurrence_count} 次，必须唯一: {path}",
    exit_code=1,
    path=str(path),
    occurrence_count=occurrence_count,
    retry_kind="deterministic",
    hint="enlarge_old_string_or_read_file_first",
)
```

同时按 spec Scenario "工具错误可行动" 要求，给"不唯一"错误补充 `hint`，
让 Decider 知道该扩大上下文还是先读文件。

---

## 6. 测试改写要点

### 6.1 现有测试调整

#### `test_loop_fails_when_retry_exhausted`（test_agent_loop.py L336-L360）
**当前断言**：重试耗尽后 `final_state == FAILED`，`call_count == 3`

**问题**：补丁后 retry 策略下重试耗尽应回规划，不再直接 FAILED。

**改写方向**（二选一）：
- **方案 A**：改用 `on_tool_failure="fail"` 验证直接 FAILED 语义（测试 AC-4）
- **方案 B**：保留 `on_tool_failure="retry"`，但断言改为"重试 3 次后回规划，Decider 声明 fail 才进入 FAILED"

推荐方案 A，因为该测试的本意是验证"重试耗尽 → FAILED"的兜底语义，
而补丁后这个语义只在 `fail` 策略下成立。方案 A 改动最小且语义清晰。

#### `test_loop_retries_on_tool_failure_then_succeeds`（L308-L333）
**当前断言**：重试 2 次后成功，`call_count == 2`

**补丁后**：行为不变（瞬时性失败重试）。建议在 Observation.metadata 显式标注 `retry_kind="transient"`，
使测试意图明确：

```python
Observation(tool_name="shell", success=False, output="", error="503",
            metadata={"retry_kind": "transient"}),
Observation(tool_name="shell", success=True, output="ok"),
```

#### `test_loop_no_retry_on_fail_policy`（L363-L381）
**无需改动**：`fail` 策略行为不变。

### 6.2 新增测试

#### `test_loop_deterministic_failure_no_retry_back_to_plan`
验证 AC-1：确定性失败只调用 1 次，回规划让 Decider 决策。

```python
def test_loop_deterministic_failure_no_retry_back_to_plan() -> None:
    """确定性失败不重试，回规划让 Decider 决策。"""
    contract = _make_contract(on_tool_failure="retry", max_tool_retries=2)

    decider = ScriptedDecider([
        Action(kind="tool_call", tool_name="file_edit", args={}),  # 第一次：失败
        Action(kind="stop", reason="完成"),                          # 第二次：换策略后完成
    ])
    executor = ScriptedToolExecutor([
        Observation(tool_name="file_edit", success=False, output="",
                    error="old_string 不唯一",
                    metadata={"retry_kind": "deterministic"}),
        # 不应有第二次调用，但 ScriptedToolExecutor 需要兜底
    ])
    _pass_all_criteria(contract)
    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    # 确定性失败只调用 1 次（不重试）
    assert executor.call_count == 1
    # 回规划后 Decider 声明 stop，进入 DONE
    assert result.final_state == AgentState.DONE
```

#### `test_loop_transient_retry_exhausted_back_to_plan`
验证 AC-3：瞬时性失败重试耗尽回规划（非直接 FAILED）。

```python
def test_loop_transient_retry_exhausted_back_to_plan() -> None:
    """瞬时性失败重试耗尽后回规划，由 Decider 决定后续。"""
    contract = _make_contract(on_tool_failure="retry", max_tool_retries=2)

    decider = ScriptedDecider([
        Action(kind="tool_call", tool_name="web_fetch", args={}),  # 重试耗尽
        Action(kind="fail", reason="网络不可用"),                    # Decider 放弃
    ])
    executor = ScriptedToolExecutor([
        Observation(tool_name="web_fetch", success=False, output="",
                    error="503", metadata={"retry_kind": "transient"}),
        Observation(tool_name="web_fetch", success=False, output="",
                    error="503", metadata={"retry_kind": "transient"}),
        Observation(tool_name="web_fetch", success=False, output="",
                    error="503", metadata={"retry_kind": "transient"}),
    ])
    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    # 重试 3 次（1 + 2），然后回规划
    assert executor.call_count == 3
    # Decider 声明 fail，进入 FAILED（而非工具层直接 FAILED）
    assert result.final_state == AgentState.FAILED
    assert "网络不可用" in (result.failure_reason or "")
```

### 6.3 测试改造原则
- 现有测试若断言"retry 耗尽 → 直接 FAILED"，需改为 `fail` 策略或调整断言
- 新增测试显式在 `Observation.metadata` 标注 `retry_kind`，避免依赖默认值
- `ScriptedToolExecutor` 无需改动，它已经按队列返回 Observation

---

## 7. 无进展检测的协同分析

### 7.1 现状
`_is_progress`（L520-L549）判定规则：
- 失败的 observation → 返回 False（无进展）
- 成功但输出与前一次完全相同 → 返回 False（无进展）
- 其他 → 返回 True

`no_progress` 累加到 `max_no_progress_steps` 时触发无进展策略（replan/escalate/fail）。

### 7.2 与本补丁的协同
- 确定性失败回规划后，若 Decider 反复用同一错误 action：
  - 每次失败 observation 让 `no_progress += 1`
  - 累计到阈值后触发 `on_no_progress` 策略
  - **不会无限循环**
- 若 Decider 换策略但新工具也失败：
  - `no_progress` 持续累加，最终触发无进展策略
  - 行为正确
- 若 Decider 换策略后成功：
  - `no_progress` 清零（L419）
  - 任务继续

### 7.3 结论
现有无进展检测机制**能正确兜底**确定性失败回规划场景，无需修改。
但需在新增测试中验证"确定性失败 + Decider 反复失败 → 无进展触发"的完整链路。

### 7.4 建议新增测试
```python
def test_loop_deterministic_failure_repeated_triggers_no_progress() -> None:
    """确定性失败回规划后 Decider 反复失败，应触发无进展策略而非无限循环。"""
    contract = _make_contract(
        on_tool_failure="retry", max_tool_retries=2,
        max_no_progress=3, on_no_progress="fail",
    )
    # Decider 反复用同一错误 action
    decider = ScriptedDecider([
        Action(kind="tool_call", tool_name="file_edit", args={})
    ] * 5)
    executor = ScriptedToolExecutor([
        Observation(tool_name="file_edit", success=False, output="",
                    error="不唯一", metadata={"retry_kind": "deterministic"})
    ] * 5)
    loop = AgentLoop(contract, decider, executor)
    result = _run(loop.run())

    assert result.final_state == AgentState.FAILED
    assert "无进展" in (result.failure_reason or "") or "no_progress" in (result.failure_reason or "")
```

---

## 8. 实施顺序建议

为降低风险，建议按以下顺序提交：

1. **第一步：信号标注**（仅工具层，无行为变化）
   - 给 6 类确定性工具的 `failure_result` 加 `retry_kind="deterministic"`
   - 给 2 类网络工具加 `retry_kind="transient"`
   - 运行全量测试，应全部通过（行为未变）

2. **第二步：loop 改造**（行为变化）
   - 改造 `_execute_with_retry`：确定性失败短路返回
   - 改造 ACT 失败分支：回 OBSERVE 而非 FAILED
   - 调整 `test_loop_fails_when_retry_exhausted`
   - 新增 2 个测试
   - 运行全量测试

3. **第三步：无进展协同测试**
   - 新增"确定性失败反复触发无进展"测试
   - 运行全量测试

4. **第四步：hint 补全**
   - 给 `file_edit` 的"不唯一"错误补 `hint`
   - 其他确定性失败按需补 hint

每步独立可回滚，便于定位问题。

---

## 9. 风险与回滚

### 9.1 风险
| 风险 | 概率 | 影响 | 缓解 |
|------|------|------|------|
| 某工具漏标 `retry_kind`，确定性失败仍被重试 | 中 | 性能浪费，但行为同补丁前 | 第一步全量测试 + 代码审查 checklist |
| Decider 在回规划后仍重复错误，消耗步数预算 | 中 | 任务步数增加 | 无进展检测兜底（第 7 节） |
| `ScriptedToolExecutor` 队列耗尽抛异常 | 低 | 测试失败 | 测试中提供足够多的兜底 Observation |
| 回规划后 Decider 收到的上下文不足以判断失败原因 | 中 | Decider 决策质量下降 | 在 Observation.metadata 携带 `retry_kind`、`exit_code`、`hint` |

### 9.2 回滚
- 第一步（信号标注）：可直接回滚，无行为影响
- 第二步（loop 改造）：回滚 `_execute_with_retry` 和 ACT 失败分支即可
- 改动隔离在 2 个函数 + 工具层 metadata 参数，回滚成本可控

---

## 10. 完成定义对照

| spec AC | 本方案覆盖节 | 验证方式 |
|---------|-------------|----------|
| AC-1 确定性失败不重试 | 第 3 节 | `test_loop_deterministic_failure_no_retry_back_to_plan` |
| AC-2 瞬时性失败重试 | 第 3 节 | `test_loop_retries_on_tool_failure_then_succeeds`（加标注） |
| AC-3 重试耗尽回规划 | 第 4 节 | `test_loop_transient_retry_exhausted_back_to_plan` |
| AC-4 fail 策略保留原语义 | 第 4 节 | `test_loop_no_retry_on_fail_policy`（无需改） |
| AC-5 默认值向后兼容 | 第 3.3 节边界 | 现有 `shell` 命令退出码失败测试 |
| AC-6 确定性工具标注覆盖 | 第 5 节 | 代码审查 checklist + pyright |
