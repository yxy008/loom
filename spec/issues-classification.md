# Issue 分类报告

> 依据 `AGENTS.md` 第 1 节 Issue 分类体系对当前已知 issue 进行分类。
> 分类日期：2026-07-11

---

## 分类概览

| 类别 | 数量 | issue 列表 |
|------|------|------------|
| 局部 Bug (`type:bug`) | 4 | #1, #2, #3, #4 |
| 设计变更 (`type:design-change`) | 1 | #5 |
| 公共接口/兼容影响 (`type:interface-change`) | 1 | #6 |
| 多 issue 同根因 (`type:shared-root-cause`) | 1 | #7（根因）关联 #8, #9, #10 |
| 治理/流程 (`type:governance`) | 2 | #11, #12 |

---

## 详细分类

### 局部 Bug (`type:bug`)

#### #1: decider.py 中 `response.content` 类型错误

- **文件**: [src/agent/decider.py](file:///d:/aiagent/harness/src/agent/decider.py)
- **描述**: `_parse_action` 要求 `dict` 类型参数，但 `response.content` 为 `Any`，编译报错。需添加类型守卫，提取 `content` 并断言为 `dict`。
- **根因**: ModelResponse 的 content 字段类型为 Any，未做运行时类型收窄。
- **修复建议**: 在 `decide()` 方法中添加 `isinstance(content, dict)` 校验，非 dict 时降级为 fail。
- **严重程度**: 高（编译阻断）

#### #2: `todo_write` 工具因字段名不匹配失败

- **文件**: [src/tools/todo_write.py](file:///d:/aiagent/harness/src/tools/todo_write.py)
- **描述**: 模型调用 `todo_write` 时使用 `title` 字段名，但工具要求 `content` 字段，导致参数校验失败。
- **根因**: 模型输出与工具 schema 定义不一致。
- **修复建议**: 在 decider 的 prompt 中明确 `todo_write` 的必填字段为 `content`，或在工具参数 schema 中增加 `title` 别名兼容。
- **严重程度**: 中

#### #3: `AgentLoop` 缺少 `_tool_schemas` 属性

- **文件**: [src/agent/loop.py](file:///d:/aiagent/harness/src/agent/loop.py)
- **描述**: `_get_tool_required_params` 方法直接访问 `self._tool_schemas`，但 `AgentLoop` 没有该属性，应改为从 `self.decider._tool_schemas` 获取。
- **根因**: 代码重构后 `_tool_schemas` 移到了 `Decider` 层，但 `AgentLoop` 的引用未同步更新。
- **修复建议**: 将 `_get_tool_required_params` 中的 `self._tool_schemas` 改为 `self.decider._tool_schemas`。
- **严重程度**: 高（运行时崩溃）

#### #4: 模型输出 `kind=stop` 而非 `tool_call`

- **文件**: [src/agent/decider.py](file:///d:/aiagent/harness/src/agent/decider.py), [src/agent/loop.py](file:///d:/aiagent/harness/src/agent/loop.py)
- **描述**: 模型在需要调用工具时输出 `kind=stop` 但 `reason` 描述"调用工具 xxx"，导致工具调用被跳过。
- **根因**: 模型格式输出不稳定，需要代码层自动修正。
- **修复建议**: 在 `_parse_action` 中添加自动修正：当 `kind=stop` 且 `reason` 含"调用工具 xxx"时，自动转为 `tool_call`。
- **严重程度**: 高（影响任务执行）

---

### 设计变更 (`type:design-change`)

#### #5: 过早完成检测与驳回机制

- **文件**: [src/agent/loop.py](file:///d:/aiagent/harness/src/agent/loop.py)
- **描述**: 模型在验收未通过时声明 `stop`，AgentLoop 需要驳回并回 PLAN 继续执行。当前实现允许最多 3 次过早 stop，但判定逻辑需要优化。
- **设计目标**: 模型声明 `stop` 后由 `_verify_completion()` 核对契约验收标准，未通过时构造反馈 Observation 回 PLAN。
- **实现锚点**: `loop.py` 中 `premature_stop_count` 计数 + `_MAX_PREMATURE_STOPS = 3`。
- **影响范围**: 仅 `loop.py` 内部逻辑，不改变外部接口。

---

### 公共接口/兼容影响 (`type:interface-change`)

#### #6: PolicyGate 构造函数签名与测试不匹配

- **文件**: [src/security/policy.py](file:///d:/aiagent/harness/src/security/policy.py), `test_security_policy.py`
- **描述**: `PolicyGate` 构造函数签名变更后，`test_security_policy.py` 中的测试未同步更新，导致 14 个测试因 `RuntimeError` 失败。
- **根因**: PolicyGate 的 `__init__` 参数或默认值发生变更，但测试仍使用旧签名。
- **影响范围**: `test_security_policy.py` 全部 14 个测试失败。
- **修复建议**: 对齐 PolicyGate 构造函数与测试契约，或更新测试代码。
- **严重程度**: 高

---

### 多 issue 同根因 (`type:shared-root-cause`)

#### #7: SubAgent 类导入断裂（根因）

- **根因文件**: [src/subagent/types.py](file:///d:/aiagent/harness/src/subagent/types.py)
- **描述**: `SubAgent` 类实际定义在 `subagent/subagent.py` 中，但多个文件从 `subagent/types.py` 导入 `SubAgent`，导致 `ImportError`。
- **影响范围**:
  - #8: `test_orchestrator_*.py` 4 个测试文件无法导入（~50 个测试无法收集）
  - #9: `test_e2e_multi_agent.py` 无法导入（~37 个测试无法收集）
  - #10: `src/orchestrator/orchestrator.py` 运行时导入异常
- **修复建议**: 统一导入路径：要么在 `subagent/types.py` 中 re-export `SubAgent`，要么在所有引用处改为 `from src.subagent.subagent import SubAgent`。
- **严重程度**: 严重（多模块不可用）

---

### 治理/流程 (`type:governance`)

#### #11: 缺少 Spec 治理结构

- **描述**: 项目缺少统一的 spec 状态台账、issue 分类规范、分支命名规范、PR 对账清单。
- **修复**: 已创建 `AGENTS.md` 和更新 `spec/README.md`，建立四状态台账。

#### #12: 缺少工程化基础设施

- **描述**: 项目无 Git 版本控制、无 CI/CD、无依赖锁定、无代码格式化配置。
- **建议**: 初始化 Git 仓库、搭建基础 CI、锁定依赖版本。

---

## 关联关系图

```
#7 SubAgent 类导入断裂（根因）
  ├── #8 test_orchestrator_*.py 无法导入
  ├── #9 test_e2e_multi_agent.py 无法导入
  └── #10 src/orchestrator/orchestrator.py 运行时异常

#6 PolicyGate 签名不匹配（独立接口问题）
  └── test_security_policy.py 14 个测试失败

#4 模型输出格式问题（独立 bug）
  ├── decider.py _parse_action 需加自动修正
  └── loop.py 需加 stop 驳回机制

#1, #2, #3 编译/运行时 bug（独立修复）
```

---

## 修复优先级建议

| 优先级 | Issue | 建议分支 | 说明 |
|--------|-------|----------|------|
| P0 | #7 SubAgent 导入断裂 | `fix/007-subagent-import-path` | 阻断多模块 |
| P0 | #1 response.content 类型 | `fix/001-response-content-type` | 编译阻断 |
| P0 | #3 AgentLoop 属性缺失 | `fix/003-loop-tool-schemas` | 运行时崩溃 |
| P1 | #6 PolicyGate 签名 | `feat/006-policygate-signature` | 接口变更 |
| P1 | #4 stop→tool_call 修正 | `fix/004-stop-to-tool-call` | 影响任务执行 |
| P2 | #2 todo_write 字段名 | `fix/002-todo-write-field` | 用户体验 |
| P3 | #11, #12 治理/工程化 | `chore/011-governance-setup` | 长期收益 |