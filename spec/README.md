# Spec 状态台账

本文件登记项目所有 spec 的状态与位置，便于检索与回溯。
状态分类：governance（治理规范）/ planned（已规划待实施）/ implemented（已实施）/ archived（已归档）。

## governance（治理规范）

- `AGENTS.md` — 项目治理规范：issue 分类、分支命名、测试要求、spec 对账规则、DoD
- 状态：已发布
- 位置：项目根目录 `AGENTS.md`

## planned（已规划待实施）

- `ide-integration/spec.md` — IDE 集成规范
  - 状态：planned
  - 创建时间：2026-07-06
  - 目标：把现有 CLI Agent 系统集成到 VSCode / IntelliJ IDEA / PyCharm 等 IDE 中

## implemented（已实施）

- `retry-escalation/spec.md` — 重试与升级策略：确定性失败与瞬时性失败分流
  - 实施记录：2026-07-08，pytest 1616 passed，pyright 0 errors
  - 设计文档：`retry-escalation/fix-design.md`
- `agent-harness-behavior/spec.md` — Agent Loom 运行时行为规范：PLAN-ACT-OBSERVE-REFLECT 闭环
  - 实施记录：2026-07-11，对应 src/agent/ 模块全部实现
  - 关联原始 spec：`.trae/specs/plan-coding-agent-harness/spec.md`

## archived（已归档）

（暂无）

---

## 状态变化记录

| 日期 | 条目 | 变更 |
|------|------|------|
| 2026-07-11 | 初始化 governance 目录 | 新增 AGENTS.md 治理规范 |
| 2026-07-11 | agent-harness-behavior/spec.md | 从 planned 移至 implemented |
| 2026-07-08 | retry-escalation/spec.md | 从 planned 移至 implemented |
| 2026-07-06 | ide-integration/spec.md | 新增为 planned |
| 2026-07-06 | retry-escalation/spec.md | 新增为 planned |