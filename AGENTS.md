# AGENTS.md — Loom 项目治理规范

> 本文档定义 Loom 项目的 issue 分类、分支命名、测试要求、spec 对账规则和完成定义。
> 所有贡献者（含 AI Agent）在修改代码前必须阅读并遵守本规范。

---

## 1. Issue 分类体系

所有 issue 按以下 5 类划分，标记为 `type:<标签>`：

| 类别 | 标签 | 定义 | 示例 |
|------|------|------|------|
| 局部 Bug | `type:bug` | 单个功能模块内的行为偏离，不涉及接口变更 | 工具参数校验漏掉边界条件 |
| 设计变更 | `type:design-change` | 模块内部实现方式变更，不改变外部接口契约 | 重写 `_execute_with_retry` 的重试策略 |
| 公共接口/兼容影响 | `type:interface-change` | 修改了对外暴露的 API、协议、数据格式 | 修改 `Observation.metadata` 结构 |
| 多 issue 同根因 | `type:shared-root-cause` | 多个 issue 表象不同但根因相同 | 多个测试失败都因 `PolicyGate` 构造函数签名变更 |
| 治理/流程 | `type:governance` | 非代码变更，涉及文档、流程、规范 | 更新 spec 状态台账 |

### 1.1 分类规则

- 新 issue 必须指定 `type` 标签，未分类的 issue 不被纳入排期
- 发现多 issue 同根因时，需在根因 issue 上标记 `type:shared-root-cause`，其他关联 issue 标记 `related-to:<根因 issue ID>`
- 分类有歧义时，优先使用更严格的类别（如 `interface-change` 优于 `design-change`）

---

## 2. 分支命名规范

### 2.1 分支命名格式

```
<type>/<issue-id>-<简短描述>
```

| 段 | 取值 | 说明 |
|----|------|------|
| `type` | `fix` / `feat` / `refactor` / `docs` / `chore` | 对应 issue 类型 |
| `issue-id` | 数字 ID | 关联的 issue 编号 |
| 简短描述 | kebab-case 英文 | 3-5 个词概括改动 |

### 2.2 分支类型映射

| Issue 类型 | 分支前缀 | 说明 |
|-----------|----------|------|
| `type:bug` | `fix/` | 修复性改动 |
| `type:design-change` | `refactor/` | 重构性改动 |
| `type:interface-change` | `feat/` | 功能/接口变更 |
| `type:shared-root-cause` | 按根因 issue 类型 | 跟随根因 issue 的分支类型 |
| `type:governance` | `docs/` 或 `chore/` | 文档或流程变更 |

### 2.3 示例

```
fix/142-file-edit-unique-check
refactor/156-retry-strategy-rewrite
feat/171-add-tool-metadata-schema
docs/180-update-spec-ledger
```

---

## 3. 测试要求

### 3.1 最低覆盖标准

- **局部 Bug 修复**：至少新增 1 个测试用例，覆盖修复场景
- **设计变更**：涉及逻辑变更的，必须通过全量测试（`pytest test/ -v`）
- **接口变更**：必须通过全量测试 + pyright 静态检查（`pyright src/`）

### 3.2 测试分类

所有测试文件放在 `test/` 目录下，使用 pytest 框架：

| 测试类型 | 命名规范 | 运行方式 |
|----------|----------|----------|
| 单元测试 | `test_<模块名>.py` | `pytest test/test_<模块名>.py -v` |
| 集成测试 | `test_e2e_*.py` | `pytest test/test_e2e_*.py -v` |
| 验收测试 | `test_acceptance_*.py` | `pytest test/test_acceptance_*.py -v` |

### 3.3 测试原则

1. **TDD 红绿灯**：先写测试（Red），再写代码（Green），最后重构（Refactor）
2. **确定性测试**：避免依赖外部网络/API 的测试，必须 mock
3. **失败可读性**：断言信息应清晰说明期望值与实际值

---

## 4. Spec 对账规则

### 4.1 对账时机

以下情况必须执行 spec 对账：

1. PR 合并前
2. 接口变更时
3. 修复与 spec 不符的行为时

### 4.2 对账清单

每次对账检查以下 5 项：

| 序号 | 检查项 | 说明 |
|------|--------|------|
| 1 | spec 状态与实现一致 | spec 中 `implemented` 条目的实现锚点与当前代码匹配 |
| 2 | 验收标准全部通过 | spec 中定义的 AC 有对应的测试用例且全部通过 |
| 3 | 兼容影响已评估 | 改动是否影响已 implemented 的 spec 条目 |
| 4 | 测试覆盖变更 | 新增/修改的代码有对应测试覆盖 |
| 5 | 状态台账已更新 | `spec/README.md` 中对应条目状态已更新 |

### 4.3 对账输出

对账结果输出为 `PR 合并前 Spec 对账清单`（见第 6 节模板），附加在 PR 描述中。

---

## 5. 完成定义（Definition of Done）

### 5.1 通用 DoD

- [ ] 代码通过 `pyright src/` 静态检查（0 errors）
- [ ] 全量测试通过：`pytest test/ -v`（0 failed）
- [ ] spec 对账清单已更新
- [ ] `spec/README.md` 状态台账已更新
- [ ] 分支命名符合规范

### 5.2 局部 Bug 修复 DoD

- [ ] 通用 DoD 全部满足
- [ ] 新增至少 1 个测试覆盖修复场景
- [ ] 修复不改变已有测试的结果

### 5.3 设计变更 DoD

- [ ] 通用 DoD 全部满足
- [ ] 设计文档（`fix-design.md` 或 spec 中的实现锚点）已更新
- [ ] 变更的兼容影响已评估并记录在 spec 中

### 5.4 接口变更 DoD

- [ ] 通用 DoD 全部满足
- [ ] 接口变更已通知所有依赖方
- [ ] 降级/向后兼容策略已评估
- [ ] 变更记录在 `spec/README.md` 的兼容影响节

---

## 6. PR 合并前 Spec 对账清单模板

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

> 本文件位于项目根目录，所有 AI Agent 在首次执行任务前必须读取。
> 版本：1.0 | 最后更新：2026-07-11