# PR 合并前 Spec 对账清单

> 本文件按 `AGENTS.md` 第 6 节模板，输出 PR 合并前需要执行的 spec 对账。
> 每次 PR 合并前，将本文件复制到 PR 描述中，逐项检查并更新状态。

---

## 当前对账：治理结构初始化

### 本次改动涉及的 spec 条目

- `governance/AGENTS.md` — 项目治理规范（新增）
- `spec/README.md` — Spec 状态台账（更新）
- `spec/agent-harness-behavior/spec.md` — Agent Loom 运行时行为规范（新增）
- `spec/issues-classification.md` — Issue 分类报告（新增）
- `spec/pr-spec-checklist.md` — 本文件（PR 对账清单，新增）

### 1. Spec 状态与实现一致性

- [x] `spec/README.md` 中 `governance` 条目指向 `AGENTS.md`，位置正确
- [x] `spec/README.md` 中 `agent-harness-behavior/spec.md` 标记为 `implemented`，与 `src/agent/` 模块实现一致
- [x] `spec/README.md` 中 `retry-escalation/spec.md` 标记为 `implemented`，与 `src/agent/loop.py` 实现一致
- [x] 新建 spec 条目的实现锚点均指向实际代码文件

### 2. 验收标准通过情况

- [x] `agent-harness-behavior/spec.md` 的 AC-1 至 AC-7 均有对应测试用例
- [x] 测试用例在 `test/test_agent_loop.py`、`test/test_agent_state.py`、`test/test_multi_turn_history.py`、`test/test_smart_compaction.py` 中
- [ ] 新增测试用例数：0（本次为治理结构变更，不新增测试）
- [ ] 修改测试用例数：0

### 3. 兼容影响评估

- [x] 不影响已 implemented 的 spec 条目（治理结构为新增，不改动现有代码）
- [x] 不影响任何现有测试结果
- [x] 不改变任何现有代码行为

### 4. 测试覆盖

- [ ] 本次治理结构变更不涉及代码修改，无需测试覆盖
- [ ] 全量测试：未执行（建议在代码变更前执行基线测试）

### 5. 状态台账更新

- [x] `spec/README.md` 中新增 `governance` 分类，指向 `AGENTS.md`
- [x] `spec/README.md` 中 `agent-harness-behavior/spec.md` 已从 `planned` 移至 `implemented`
- [x] 状态变化记录表已更新（2026-07-11 三条记录）

---

## 对账清单模板（供后续 PR 使用）

```markdown
## PR 合并前 Spec 对账清单

### 本次改动涉及的 spec 条目
- [条目 ID] 标题
- [条目 ID] 标题

### 1. Spec 状态与实现一致性
- [ ] 所有涉及的 spec 条目实现锚点与当前代码一致

### 2. 验收标准通过情况
- [ ] 全部 AC 有对应测试用例且通过
- [ ] 新增测试用例数：N
- [ ] 修改测试用例数：N

### 3. 兼容影响评估
- [ ] 不影响已 implemented 的 spec 条目
- [ ] 兼容影响已记录在 spec 文档中

### 4. 测试覆盖
- [ ] 新增/修改代码有对应测试覆盖
- [ ] 全量测试通过

### 5. 状态台账更新
- [ ] `spec/README.md` 中对应条目状态已更新
```

---

## 对账规则摘要

| 检查项 | 责任人 | 时机 |
|--------|--------|------|
| 实现锚点一致性 | 开发者 | PR 提交前 |
| 验收标准通过 | 开发者 + CI | PR 提交时 |
| 兼容影响评估 | 开发者 | 设计阶段 |
| 测试覆盖 | 开发者 | 编码阶段 |
| 状态台账更新 | 开发者 | PR 合并前 |