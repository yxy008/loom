# Loom - Coding Agent

> 一个类似 Claude Code / Codex 的 Agent 运行与控制系统，基于 Loom Engineering 概念导论与 Hermes 自进化长期记忆构建。

本项目实现了一套完整的编码 Agent Loom 框架，核心目标是将"任务治理"从"模型能力"中分离出来：**抽取靠模型，治理靠代码**。模型负责理解与生成，代码负责预算、验收、风险控制与状态管理。

---

## 目录

- [项目简介](#项目简介)
- [核心特性](#核心特性)
- [系统架构](#系统架构)
- [目录结构](#目录结构)
- [环境要求](#环境要求)
- [安装与启动](#安装与启动)
- [使用方法](#使用方法)
- [使用技巧](#使用技巧)
- [测试](#测试)
- [项目状态](#项目状态)
- [设计文档](#设计文档)

---

## 项目简介

Loom 是一个 Agent 运行控制框架，它将 Agent 系统拆分为两层：

- **抽取层（靠模型）**：意图理解、规划、工具选择、代码生成
- **治理层（靠代码）**：预算控制、状态管理、独立验收、风险拦截、失败归因

这种分层让 Agent 的行为可预测、可验证、可恢复，避免"模型说完成就算完成"的黑盒模式。

### 适用场景

- 编码辅助：从自然语言需求到代码实现与测试
- 自动化任务：多步骤、需调用工具的复杂任务
- 长时运行：需要跨会话恢复与状态持久化的任务
- 多 Agent 协作：可分解为子任务并并发执行的目标

---

## 核心特性

### 1. 任务契约驱动

任务目标被外部化为可验证的 [TaskContract](src/contract/types.py)，包含意图、范围、验收标准、预算与升级策略。Agent Loop 不自行决定任务目标，而是从契约开始执行。

### 2. 四问法达标体系

依据 [Loom Engineering 概念导论](Loom_Engineering_概念导论.md)，系统对四个核心问题进行独立验收（[FourQuestionAcceptor](src/acceptance/four_question.py)）：

| 问题 | 含义 | 验收方式 |
|------|------|----------|
| T1 | 运行时闭环：观察改变行动 | 检查 trace 中 plan→act→observe→plan 闭环 |
| T2 | 环境行动接口：能改变外部环境 | 检查工具调用与成功记录 |
| T3 | 任务感知上下文：主动管理状态 | 检查 Session/Progress/Checkpoint |
| T4 | 独立控制验证：不依赖模型自觉 | 检查 CompletionGate/PolicyGate/Verifier |

### 3. 完整执行轨迹

每个运行的全部事件被记录为 [Trace](src/observability/trace.py)，支持回放、归因与版本化。失败 Trace 可固化为 EvalCase 加入回归集。

### 4. 独立验收机制

任务完成不由模型自述决定，而由 [CompletionGate](src/observability/completion_gate.py) 调用独立验收器（测试运行、状态断言）核对。模型说"完成"不算数，必须运行测试/断言通过。

### 5. 多 Agent 协作

支持目标分解、子任务分发、并发执行与结果汇聚（[Orchestrator](src/orchestrator/orchestrator.py)）。子 Agent 遵循五状态生命周期，错误隔离不影响其他子 Agent。

### 6. 跨会话恢复

通过 [Checkpoint](src/session/checkpoint.py) 与 [Handoff](src/session/checkpoint.py) 工件，任务可在中断后跨会话恢复，Progress 与 Session 状态完整保留。

### 7. 统一事件流

所有运行过程通过 [EventBus](src/events/bus.py) 发布结构化事件，CLI 实时流式渲染，便于追踪与调试。

### 8. 上下文压缩

[ContextCompactor](src/context/compactor.py) 提供两级压缩（micro_compact 摘要 + full_compact 全量），AgentLoop 在窗口超阈值时自动触发，避免 token 超限。

### 9. 项目级上下文

[ProjectContext](src/context/project_context.py) 自动加载项目根目录的 LOOM.md / CLAUDE.md，注入到系统提示开头，对标 Claude Code 的 CLAUDE.md 机制。

### 10. Hooks 扩展机制

[Hooks 系统](src/hooks/manager.py) 定义 6 类 Hook 事件（pre_tool / post_tool / pre_step / post_step / pre_run / post_run），允许外部代码在关键节点注入逻辑。

### 11. Plan 模式

[PlanMode](src/agent/plan_mode.py) 实现 5 状态机：READ_ONLY → DRAFTING → PROPOSING → APPROVED → EXECUTING。Plan 模式下 Agent 只能读取环境，计划批准后才能执行。

### 12. 权限模式

[PermissionMode](src/security/permission_mode.py) 提供 7 种模式：default / acceptEdits / plan / bypassPermissions / readonly / askUser / dangerous，与 PolicyGate 集成决定动作策略。

### 13. Web 与子任务工具

- [WebSearch](src/tools/web_search.py) / [WebFetch](src/tools/web_fetch.py)：搜索互联网与抓取 URL 内容
- [TaskTool](src/tools/task_tool.py)：启动子 Agent 异步执行子任务
- [AskUserTool](src/tools/ask_user_tool.py)：向用户提问（多问题/多选项/多选）
- [TodoWrite](src/tools/todo_write.py) / [TodoList](src/tools/todo_list.py)：维护待办列表

### 14. MCP 协议

[MCP 模块](src/mcp/) 提供 stdio Server（向 IDE 插件暴露 Agent 能力）+ 客户端配置加载与工具包装。

---

## 系统架构

```
┌─────────────────────────────────────────────────────────────┐
│                         CLI 入口层                          │
│  CLIApp (REPL) ── TaskRunner Protocol ── CancelController   │
│  /context /compact /tasks /skills /plugins                 │
│  /plan /permission /mcp                                     │
│       │                                                     │
│       ▼                                                     │
│  EventBus ◀── 统一事件流（14 种事件类型）                   │
└─────────────────────────────────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│                       调度编排层                            │
│  Orchestrator ── GoalDecomposer ── TaskDispatcher           │
│       │                  │                                  │
│       ▼                  ▼                                  │
│  ResultAggregator    SubAgent (5 状态生命周期)              │
│                      ConcurrencyController (并发控制)       │
│                      TaskTool (子任务工具)                  │
└─────────────────────────────────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│                       Agent 执行层                          │
│  AgentLoop (PLAN → ACT → OBSERVE → REFLECT)                │
│       │                  │                                  │
│       ▼                  ▼                                  │
│  Decider (决策)      ToolExecutor (工具执行)                │
│  PolicyGate (风险)   AcceptanceVerifier (验收)             │
│  PlanMode (5 状态)   PermissionMode (7 模式)               │
│  HooksManager (6 类 Hook 事件)                             │
└─────────────────────────────────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│                       基础设施层                            │
│  Contract │ Session │ Memory │ Tools │ Skills │ Model      │
│  Checkpoint│Progress│ Context│ Security │ MCP │ Config      │
│  ProjectContext │ ContextCompactor │ Hooks                 │
│  Tools: file/edit/search/shell/todo/web/task/ask_user/skill│
└─────────────────────────────────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│                       观测与验收层                          │
│  Trace │ Replayer │ Verifier │ CompletionGate              │
│  FailureAttributor │ EvalSuite │ Versioning                │
│  FourQuestionAcceptor (T1-T4 达标判定)                      │
└─────────────────────────────────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│                       服务化层                              │
│  MCP stdio Server (向 IDE 暴露 Agent 能力)                 │
│  MCP Client (外部 MCP 工具包装)                            │
│  FastAPI Server (HTTP/WebSocket 接入)                      │
└─────────────────────────────────────────────────────────────┘
```

---

## 目录结构

```
loom/
├── src/                          # 源代码
│   ├── acceptance/               # 四问法达标验收（Task 19）
│   │   └── four_question.py      # FourQuestionAcceptor
│   ├── agent/                    # Agent Loop 与状态机（Task 4-5）
│   │   ├── loop.py               # AgentLoop 主循环
│   │   ├── decider.py            # ModelDecider 决策器
│   │   ├── plan_mode.py          # PlanMode 状态机（P3-10，5 状态）
│   │   ├── state.py              # AgentState 状态机
│   │   └── types.py              # Action/Observation/Decider 协议
│   ├── cli/                      # 命令行界面（Task 14-15）
│   │   ├── __main__.py           # 入口（loom 命令）
│   │   ├── app.py                # CLIApp REPL 入口
│   │   ├── runner.py             # DefaultTaskRunner
│   │   ├── cancel.py             # CancelController 协作式取消
│   │   └── stream.py             # StreamingRenderer 流式渲染
│   ├── config/                   # 配置加载（Task 1）
│   ├── context/                  # 上下文窗口管理（Task 7）
│   │   ├── compactor.py          # ContextCompactor 两级压缩（P0-1）
│   │   ├── project_context.py    # ProjectContext 项目级上下文（P1-3）
│   │   ├── prompt.py             # PromptBuilder 系统提示组装
│   │   └── window.py             # ContextWindow 消息窗口
│   ├── contract/                 # 任务契约（Task 3）
│   │   ├── builder.py            # 契约构建器
│   │   └── types.py              # TaskContract/AcceptanceCriteria
│   ├── events/                   # 统一事件流（Task 15）
│   │   ├── bus.py                # EventBus
│   │   ├── consumers.py          # 事件消费者
│   │   └── types.py              # Event/EventType/RunContext
│   ├── hooks/                    # Hooks 扩展机制（P1-4）
│   │   ├── types.py              # HookEvent 等
│   │   └── manager.py            # HooksManager
│   ├── mcp/                      # MCP 协议（P2-9）
│   │   ├── client.py             # MCP 客户端
│   │   ├── stdio_server.py       # MCP stdio Server
│   │   ├── config_loader.py      # 配置加载
│   │   ├── tool_wrapper.py       # 工具包装
│   │   └── types.py              # MCP 数据类型
│   ├── memory/                   # Hermes 自进化长期记忆（Task 9-10）
│   │   ├── adapter.py            # 记忆适配器
│   │   ├── heartbeat.py          # 心跳触发器
│   │   ├── pipeline.py           # 四层记忆流水线
│   │   └── model_client.py       # DecomposerModelClient
│   ├── model/                    # 模型交互与路由（Task 2）
│   │   ├── client.py             # 模型客户端
│   │   ├── router.py             # 模型路由与降级
│   │   └── providers/            # agently/openai/anthropic/http Provider
│   ├── observability/            # 观测、验证与 Eval（Task 16-18）
│   │   ├── trace.py              # Trace 执行轨迹
│   │   ├── replay.py             # TraceReplayer 回放
│   │   ├── verifier.py           # 独立验收器
│   │   ├── completion_gate.py    # CompletionGate 完成门
│   │   ├── attribution.py        # FailureAttributor 失败归因
│   │   ├── eval.py               # EvalSuite 回归集
│   │   └── versioning.py         # LoomVersion 版本记录
│   ├── orchestrator/             # 多 Agent 调度（Task 12-13）
│   │   ├── decomposer.py         # GoalDecomposer 目标分解
│   │   ├── dispatcher.py         # TaskDispatcher 任务分发
│   │   ├── aggregator.py         # ResultAggregator 结果汇聚
│   │   └── orchestrator.py       # Orchestrator 主调度器
│   ├── security/                 # 安全策略（Task 6）
│   │   ├── policy.py             # PolicyGate 策略门
│   │   ├── permissions.py        # 权限管理
│   │   ├── permission_mode.py    # PermissionMode 7 种模式（P3-11）
│   │   └── types.py              # RiskLevel 等类型
│   ├── server/                   # HTTP/WebSocket 服务
│   │   ├── app.py                # FastAPI 应用
│   │   └── protocol.py           # 协议定义
│   ├── session/                  # 会话与状态（Task 10-11）
│   │   ├── types.py              # Session 会话
│   │   ├── progress.py           # Progress 进度工件
│   │   ├── checkpoint.py         # Checkpoint/Handoff 检查点
│   │   └── baseline.py           # WorkBaseline 工作基线
│   ├── skills/                   # Skills 系统（Task 8）
│   │   ├── loader.py             # SkillsLoader
│   │   └── types.py              # Skill 类型
│   ├── subagent/                 # 子 Agent 协作（Task 12）
│   │   ├── subagent.py           # SubAgent 五状态生命周期
│   │   ├── concurrency.py        # ConcurrencyController 并发控制
│   │   └── channel.py            # MessageChannel 消息通道
│   └── tools/                    # 工具集
│       ├── base.py               # ToolBase 基类
│       ├── registry.py           # 工具注册表
│       ├── shell.py              # ShellTool 命令执行
│       ├── file.py               # FileTool 文件操作
│       ├── edit.py               # EditTool 文件编辑
│       ├── search.py             # SearchTool 代码搜索
│       ├── todo_store.py         # TodoStore 单例（P0-2）
│       ├── todo_write.py         # TodoWrite 工具（P0-2）
│       ├── todo_list.py          # TodoList 工具（P0-2）
│       ├── skill_tool.py         # SkillTool（P1-5）
│       ├── skill_list_tool.py    # SkillListTool（P1-5）
│       ├── task_tool.py          # TaskTool 子任务工具（P2-6）
│       ├── web_search.py         # WebSearch（P2-7）
│       ├── web_fetch.py          # WebFetch（P2-7）
│       └── ask_user_tool.py      # AskUserTool（P2-8）
├── test/                         # 测试用例（1614+ 用例）
│   ├── test_acceptance_four_question.py
│   ├── test_e2e_coding_task.py
│   ├── test_e2e_session_recovery.py
│   ├── test_e2e_multi_agent.py
│   ├── test_context_compactor.py     # P0-1
│   ├── test_todo_store.py            # P0-2
│   ├── test_project_context.py       # P1-3
│   ├── test_hooks_*.py               # P1-4
│   ├── test_skill_tool.py            # P1-5
│   ├── test_task_tool.py             # P2-6
│   ├── test_web_search.py            # P2-7
│   ├── test_web_fetch.py             # P2-7
│   ├── test_ask_user_tool.py         # P2-8
│   ├── test_mcp_*.py                 # P2-9
│   ├── test_plan_mode.py             # P3-10
│   ├── test_permission_mode.py       # P3-11
│   └── ...                       # 各模块单元测试
├── scripts/                      # Hermes 记忆脚本（课堂实战）
│   ├── 01_raw_only_context.py
│   ├── ...
│   └── 08_integrated_workspace_case/
├── .trae/specs/                  # Spec 文档
│   └── plan-coding-agent-harness/
│       ├── spec.md               # 行为规范（24 个 Requirement）
│       ├── tasks.md              # 任务清单（31 个任务）
│       └── checklist.md          # 验收清单（8 阶段）
├── pyproject.toml                # 项目配置
├── requirements.txt              # 依赖清单
├── Loom_Engineering_概念导论.md
└── 搭建类似Hermes Agent的自进化长期记忆.md
```

---

## 环境要求

- **Python**: >= 3.10
- **操作系统**: Windows（项目规范要求，PowerShell 环境）
- **依赖管理**: pip + venv

### 核心依赖

| 依赖 | 用途 |
|------|------|
| `agently==4.1.3.8` | 模型交互框架（DeepSeek） |
| `python-dotenv>=1.0.0` | 环境变量加载 |
| `pytest>=7.0.0` | 测试框架 |
| `pyright>=1.1.0` | 静态类型检查 |

---

## 安装与启动

### 1. 克隆项目

```powershell
git clone <项目地址>
cd loom
```

### 2. 创建虚拟环境

按项目规范，所有 Python 运行必须在 `.venv` 虚拟环境中：

```powershell
# 创建虚拟环境
python -m venv .venv

# 激活虚拟环境（PowerShell）
.\.venv\Scripts\Activate.ps1
```

> 若 PowerShell 执行策略限制，先运行：`Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned`

### 3. 安装依赖

```powershell
# 升级 pip
python -m pip install --upgrade pip

# 安装依赖
pip install -r requirements.txt

# 可选：把 loom 注册为命令行命令（之后可直接 `loom` 启动）
pip install -e .
```

### 4. 配置模型 API

在项目根目录创建 `.env` 文件。**三种配置方式任选一种**：

```env
# === 方式 A：通用前缀（推荐，最简洁） ===
MODEL_PROVIDER=openai            # agently / openai / anthropic / http
MODEL_API_KEY=sk-xxx
MODEL_BASE_URL=https://api.openai.com/v1
MODEL_NAME=gpt-4

# === 方式 B：按 Provider 前缀 ===
# OPENAI_API_KEY=sk-xxx
# OPENAI_BASE_URL=https://api.openai.com/v1
# OPENAI_MODEL=gpt-4
# 或 ANTHROPIC_API_KEY / AGENTLY_API_KEY / HTTP_API_KEY

# === 方式 C：兼容旧版 DeepSeek（等价于 provider=agently） ===
# DEEPSEEK_API_KEY=sk-xxx
# DEEPSEEK_BASE_URL=https://api.deepseek.com/v1
# DEEPSEEK_MODEL=deepseek-chat
```

> 国产大模型（通义千问/智谱 GLM/Kimi/DeepSeek 等）通常提供 OpenAI 兼容接口，
> 设置 `MODEL_PROVIDER=http` 并填 `MODEL_BASE_URL` 即可，无需安装任何 SDK。

### 5. 启动 CLI（像 claude code 一样用）

```powershell
# 方式一：直接运行入口脚本（推荐）
python main.py

# 方式二：已 `pip install -e .` 后，用命令行命令
loom

# 方式三：单次执行模式（不进入 REPL，执行完任务后退出）
python main.py --once "在 README.md 末尾追加一行：完成"

# 方式四：指定项目标识（影响 session_id 前缀）
python main.py --project my-project
```

启动后会看到：

```
Loom CLI
输入任务开始执行，输入 /help 查看命令，输入 /exit 退出

loom> 在 src/utils.py 中实现一个快速排序函数
[run_started] run_id=xxx
[tool_called] file_read: src/utils.py
[tool_result] success=True
[tool_called] file_write: src/utils.py
[tool_result] success=True
[run_completed] steps=4
=== 任务结束 [COMPLETED] ===
任务已完成
步数：4
耗时：12.34s

loom> /exit
再见
```

### 6. 验证安装

```powershell
# 运行全部测试
python -m pytest test/ -v

# 静态类型检查
pyright src/
```

---

## 使用方法

### 方式一：交互式 CLI（最常用）

直接 `python main.py` 或 `loom` 启动 REPL，输入任务即可执行：

```
loom> 在 src/utils.py 中实现快速排序
loom> /status       # 查看上次任务状态
loom> /model        # 查看当前模型配置
loom> /tools        # 列出已注册工具
loom> /compact 10   # 压缩上下文
loom> /exit         # 退出
```

### CLI 内置命令（REPL 中使用）

输入 `/` 开头的命令执行对应操作，非 `/` 开头的内容均视为任务。命令支持参数，例如 `/model switch openai`、`/tools file_read`。

#### 会话控制

| 命令 | 别名 | 说明 |
|------|------|------|
| `/exit` | - | 退出 CLI |
| `/quit` | `/q` | 退出 CLI |
| `/cancel` | - | 取消当前运行中的任务 |
| `/clear` | `/cls` | 清空屏幕 |
| `/help` | `/h`, `/?` | 查看命令帮助 |

#### 状态查询

| 命令 | 说明 |
|------|------|
| `/status` | 查看上次任务运行结果（run_id、状态、摘要） |
| `/history` | 查看事件总线历史（按类型统计） |
| `/tasks` | 查看本会话的任务列表（按 run_id 分组，含状态与意图） |

#### 模型与配置

| 命令 | 说明 |
|------|------|
| `/model` | 查看当前模型配置（provider、model、base_url、api_key 脱敏） |
| `/model list` | 列出已注册的 Provider（标注当前使用中） |
| `/model switch <name>` | 切换主模型 Provider（如 `openai` / `anthropic` / `http` / `agently`） |
| `/model role <r>` | 切换模型角色（`primary` / `secondary`） |
| `/config` | 查看完整运行配置（JSON 格式，敏感字段脱敏） |

#### 工具与扩展

| 命令 | 说明 |
|------|------|
| `/tools` | 列出已注册的工具（名称 + 描述） |
| `/tools <name>` | 查看指定工具的 JSON Schema（如 `/tools file_read`） |
| `/skills` | 列出已加载的 Skills |
| `/skills reload` | 重新加载 Skills |
| `/plugins` | 列出已加载的 Plugins |

#### 上下文管理

| 命令 | 说明 |
|------|------|
| `/context` | 查看项目级上下文（LOOM.md 内容预览） |
| `/compact` | 压缩上下文：移除旧事件，保留最近 10 条 |
| `/compact <n>` | 压缩上下文：保留最近 n 条事件（如 `/compact 20`） |

#### Plan 模式与权限

| 命令 | 说明 |
|------|------|
| `/plan` | 切换 Plan 模式开关 |
| `/plan on` / `/plan off` | 启用/禁用 Plan 模式 |
| `/plan show` | 查看当前计划 |
| `/plan approve` | 批准当前计划 |
| `/plan reject <r>` | 拒绝当前计划（可附原因） |
| `/plan clear` | 清除当前计划 |
| `/permission` | 查看当前权限模式 |
| `/permission list` | 列出所有权限模式（7 种） |
| `/permission set <mode>` | 设置权限模式（如 `readonly` / `acceptEdits` / `plan` / `bypassPermissions` / `askUser` / `dangerous`） |

#### MCP 管理

| 命令 | 说明 |
|------|------|
| `/mcp` | 列出已注册的 MCP 服务器与工具 |
| `/mcp servers` | 列出所有 MCP 服务器（含连接状态） |
| `/mcp tools` | 列出所有已发现的 MCP 工具 |
| `/mcp connect <name>` | 连接指定 MCP 服务器 |
| `/mcp disconnect <name>` | 断开指定 MCP 服务器 |

### 命令行参数（启动时使用）

支持类似 `claude code` 的命令行参数，在启动 `loom` 或 `python main.py` 时传入。

#### 会话恢复

| 参数 | 说明 | 示例 |
|------|------|------|
| `-r`, `--resume [ID]` | 恢复历史会话。不带 ID 时列出可恢复会话 | `loom -r` 或 `loom -r loom-session-0001` |
| `-c`, `--continue` | 继续最近的会话 | `loom -c` |
| `-l`, `--list-sessions` | 列出所有会话检查点 | `loom -l` |

#### 模型覆盖

| 参数 | 说明 | 示例 |
|------|------|------|
| `-m`, `--model NAME` | 覆盖主模型名 | `loom -m gpt-4o` |
| `-p`, `--provider NAME` | 覆盖 Provider（可选：agently/openai/anthropic/http） | `loom -p anthropic` |

#### 执行控制

| 参数 | 说明 | 示例 |
|------|------|------|
| `--once TASK` | 单次执行模式：执行完任务后退出，不进入 REPL | `loom --once "实现快速排序"` |
| `--max-steps N` | 限制最大执行步数 | `loom --max-steps 20` |
| `--no-stream` | 禁用流式输出，只输出最终结果 | `loom --no-stream` |
| `--project ID` | 项目标识，影响 session_id 前缀 | `loom --project my-project` |

#### 组合使用示例

```powershell
# 用 anthropic provider 和 claude 模型启动
loom -p anthropic -m claude-3-5-sonnet-20241022

# 继续最近的会话，限制 10 步
loom -c --max-steps 10

# 单次执行，用 OpenAI 兼容的国产模型
loom --once "修复 bug" -p http -m deepseek-chat

# 列出可恢复会话
loom -l
```

### 方式二：单次任务执行

不进入 REPL，执行完一个任务后直接退出，适合脚本化调用：

```powershell
python main.py --once "在 src/utils.py 中实现快速排序"
```

退出码：0 表示成功完成，1 表示失败或取消。

### 方式三：作为 Python 库使用

如果想在自定义脚本中调用：

```python
import asyncio
from src.cli.__main__ import build_components

async def main():
    app = build_components(project_id="my-project")
    result = await app.run_once("实现并测试一个快速排序函数")
    print(f"状态: {result.status_label()}")
    print(f"完成: {result.is_complete}")

asyncio.run(main())
```

### 方式四：多 Agent 协作

```python
import asyncio
from src.orchestrator.orchestrator import Orchestrator
from src.orchestrator.types import FeatureItem


async def main():
    orchestrator = Orchestrator(
        decomposer=...,
        dispatcher=...,
        aggregator=...,
    )

    # 分解目标为多个子任务
    decomposition = await orchestrator.decompose("实现一个 Web 服务")
    # 并发执行子任务
    aggregation = await orchestrator.dispatch_and_aggregate(decomposition)
    print(f"成功: {aggregation.succeeded}/{aggregation.total}")

asyncio.run(main())
```

### 方式五：四问法达标验收

```python
from src.acceptance.four_question import (
    AcceptanceEvidence,
    FourQuestionAcceptor,
)

# 收集运行证据
evidence = AcceptanceEvidence(
    agent_result=agent_result,
    session=session,
    progress=progress,
    checkpoint=checkpoint,
    completion_decision=decision,
    policy_gate_stats={"check_count": 5, "block_count": 1},
    verifier_results=verifier_results,
    has_memory_brief=True,
    tool_call_count=10,
    tool_success_count=9,
    tool_kinds={"shell", "file", "edit"},
)

# 执行四问法验收
acceptor = FourQuestionAcceptor()
report = acceptor.verify(evidence)

print(f"全部达标: {report.is_all_passed}")
for r in report.results:
    print(f"  {r.question} {r.title}: {r.status.value}")
```

### 方式六：跨会话恢复

```python
from src.session.checkpoint import CheckpointManager

manager = CheckpointManager(base_dir=".checkpoints")

# 会话 1：中断前保存
cp = manager.save_checkpoint(session, progress, label="before-interrupt")

# 会话 2：从 Checkpoint 恢复
loaded = manager.load_checkpoint(cp.checkpoint_id)
restored_session = loaded.restore_session()
restored_progress = loaded.restore_progress()
# 继续执行剩余任务
```

> 命令行也可直接使用 `-r` / `-c` 恢复会话，详见上方"命令行参数"部分。

---

## 使用技巧

### 1. 善用任务契约

不要让 Agent 自行决定任务目标。使用 [ContractBuilder](src/contract/builder.py) 构造明确的契约，包含可验证的验收标准：

```python
from src.contract.builder import ContractBuilder

contract = (
    ContractBuilder(intent="实现快速排序")
    .with_scope(["src/sort.py"])
    .with_criteria("所有单元测试通过", verifier="test")
    .with_criteria("pyright 无错误", verifier="lint")
    .with_budget(max_steps=15, max_time_seconds=300)
    .build()
)
```

### 2. 验收标准要可机器核对

`AcceptanceCriteria.verifier` 字段决定验收方式：

- `test`: 运行测试命令（如 `pytest`）
- `lint`: 运行静态检查（如 `pyright`）
- `assertion`: 运行状态断言（如文件存在、内容匹配）
- `manual`: 手动验收（默认未通过，需人工标记）

**技巧**：尽量用 `test` / `lint` / `assertion`，避免 `manual`。模型说"完成"不算数，必须代码核对通过。

### 3. 设置合理预算

[Budget](src/contract/types.py) 防止 Agent 失控：

```python
Budget(
    max_steps=20,              # 最大步数
    max_time_seconds=600,      # 最大耗时（秒）
    max_cost_tokens=100_000,   # 最大 token 消耗
    max_no_progress_steps=3,   # 最大连续无进展步数
)
```

**技巧**：`max_no_progress_steps` 是重要的防死循环参数，连续 3 步无进展会触发升级策略（replan/escalate/fail）。

### 4. 善用 Trace 进行调试

任务失败时，[Trace](src/observability/trace.py) 记录了完整执行过程：

```python
from src.observability.trace import TraceRecorder

recorder = TraceRecorder(bus)
recorder.subscribe()

# 任务执行后
trace = recorder.get_trace(run_id)
print(f"步数: {trace.entry_count}")
print(f"状态: {trace.status.value}")
print(f"时长: {trace.duration_seconds():.2f}s")

# 用 FailureAttributor 定位失败层
from src.observability.attribution import FailureAttributor
attributor = FailureAttributor()
result = attributor.attribute(trace)
print(f"失败层: {result.layer.value}")
print(f"原因: {result.reason}")
```

### 5. 失败 Trace 加入 Eval 回归集

失败场景应固化为 [EvalCase](src/observability/eval.py) 防止回归：

```python
from src.observability.eval import EvalCase, EvalSuite, EvalRunner

case = EvalCase(
    case_id="case-001",
    name="快速排序实现失败",
    trace=failed_trace,
    expected_layer=FailureLayer.TOOL,
    tags=["regression", "sort"],
)
suite = EvalSuite(name="回归集")
suite.add_case(case)

runner = EvalRunner()
result = runner.run(suite)
print(f"通过率: {result.passed_rate:.1%}")
```

### 6. 高风险动作用 PolicyGate 拦截

[PolicyGate](src/security/policy.py) 在工具执行前进行三级检查（权限 → 规则 → 审批）：

```python
from src.security.policy import PolicyGate
from src.security.types import RiskLevel

# IRREVERSIBLE 动作默认拒绝（如 rm -rf）
# 需注入 approver 才能执行
policy_gate = PolicyGate(approver=my_approver)
```

**技巧**：生产环境务必注入 approver，否则所有 IRREVERSIBLE 动作都会被拒绝。

### 7. 跨会话任务用 Checkpoint

长任务用 [Checkpoint](src/session/checkpoint.py) 定期保存，避免中断丢失进度：

```python
manager = CheckpointManager(base_dir=".checkpoints")

# 每完成一个阶段保存一次
for item in task_items:
    await execute(item)
    progress.mark_completed(item.id)
    manager.save_checkpoint(session, progress, label=f"after-{item.id}")
```

### 8. 并发任务用 ConcurrencyController

[ConcurrencyController](src/subagent/concurrency.py) 控制子 Agent 并发数：

```python
from src.subagent.concurrency import ConcurrencyController

controller = ConcurrencyController(max_concurrent=3)
for sa in subagents:
    controller.submit(sa)
results = await controller.run_all()
controller.release_all()  # 释放资源
```

**技巧**：`max_concurrent` 建议设为 2-4，过高会触发模型 API 限流。

### 9. 取消任务用 Ctrl+C

CLI 内置协作式取消：按 `Ctrl+C` 触发取消信号，TaskRunner 在下一个检查点退出。已完成的步骤不会丢失。

### 10. 中文环境注意事项

- 所有源文件使用 UTF-8 编码
- 中文注释需检查无乱码
- Windows PowerShell 默认编码可能需调整：`chcp 65001`

---

## 测试

### 运行全部测试

```powershell
# 激活虚拟环境
.\.venv\Scripts\Activate.ps1

# 全量测试
python -m pytest test/ -v

# 仅运行阶段六（观测与验证）
python -m pytest test/test_observability_*.py -v

# 仅运行阶段七（端到端集成）
python -m pytest test/test_acceptance_four_question.py test/test_e2e_*.py -v
```

### 静态类型检查

```powershell
pyright src/
```

### 测试覆盖

项目包含 1614+ 测试用例，覆盖：

| 模块 | 测试文件 | 用例数 |
|------|----------|--------|
| Agent Loop | test_agent_*.py | ~30 |
| 契约 | test_contract_*.py | ~20 |
| 工具 | test_tools_*.py | ~25 |
| 会话 | test_session_*.py | ~30 |
| 调度器 | test_orchestrator_*.py | ~25 |
| 子 Agent | test_subagent_*.py | ~25 |
| 观测验证 | test_observability_*.py | ~150 |
| 四问法 | test_acceptance_four_question.py | ~40 |
| 端到端 | test_e2e_*.py | ~45 |
| 上下文压缩（P0-1） | test_context_compactor.py | 18 |
| Todo 工具（P0-2） | test_todo_store.py / test_todo_write_tool.py / test_todo_list_tool.py | 44 |
| 项目上下文（P1-3） | test_project_context.py | 17 |
| Hooks 系统（P1-4） | test_hooks_types.py / test_hooks_manager.py | 32 |
| Skills 集成（P1-5） | test_skill_tool.py | 17 |
| TaskTool（P2-6） | test_task_tool.py | 18 |
| Web 工具（P2-7） | test_web_search.py / test_web_fetch.py | 49 |
| AskUserTool（P2-8） | test_ask_user_tool.py | 26 |
| Plan 模式（P3-10） | test_plan_mode.py | 36 |
| 权限模式（P3-11） | test_permission_mode.py | 38 |

---

## 项目状态

### 实施进度

8 个阶段、31 个任务已全部完成：

| 阶段 | 任务 | 状态 |
|------|------|------|
| 阶段一 | Task 1-3：基础定义与分析 | ✅ 完成 |
| 阶段二 | Task 4-5：Agent Loop 与状态机 | ✅ 完成 |
| 阶段三 | Task 6-9：工具、上下文、Skills | ✅ 完成 |
| 阶段四 | Task 10-13：记忆、会话、调度器 | ✅ 完成 |
| 阶段五 | Task 14-15：CLI 入口与事件流 | ✅ 完成 |
| 阶段六 | Task 16-18：观测、验证与 Eval | ✅ 完成 |
| 阶段七 | Task 19-20：四问法验收与端到端 | ✅ 完成 |
| 阶段八 | Task 21-31：Claude Code 对标扩展（P0-P3） | ✅ 完成 |

### 阶段八详情（Claude Code 对标扩展）

| 优先级 | 任务 | 模块 | 测试用例 |
|--------|------|------|----------|
| P0-1 | Task 21 | ContextCompactor 两级压缩 | 18 |
| P0-2 | Task 22 | TodoWrite/TodoList + TodoStore | 44 |
| P1-3 | Task 23 | ProjectContext 自动加载 | 17 |
| P1-4 | Task 24 | Hooks 系统（6 类事件） | 32 |
| P1-5 | Task 25 | Skills 集成 | 17 |
| P2-6 | Task 26 | TaskTool 子任务工具 | 18 |
| P2-7 | Task 27 | WebSearch/WebFetch | 49 |
| P2-8 | Task 28 | AskUserTool 交互工具 | 26 |
| P2-9 | Task 29 | MCP 协议增强 | 与 Task 9 共用 |
| P3-10 | Task 30 | Plan 模式（5 状态） | 36 |
| P3-11 | Task 31 | 权限模式（7 种） | 38 |

### TDD 红绿灯

项目遵循 TDD（红-绿-重构）开发流程，所有功能均先写测试再写实现。

---

## 设计文档

- [Loom Engineering 概念导论](Loom_Engineering_概念导论.md)：四问法、三层记忆、抽取与治理分离
- [搭建类似 Hermes Agent 的自进化长期记忆](搭建类似Hermes Agent的自进化长期记忆.md)：四层记忆流水线
- [行为规范 Spec](.trae/specs/plan-coding-agent-harness/spec.md)：24 个 Requirement（含 P0-P3 11 个新功能）
- [任务清单](.trae/specs/plan-coding-agent-harness/tasks.md)：31 个任务（含阶段八 11 个新任务）
- [验收清单](.trae/specs/plan-coding-agent-harness/checklist.md)：8 阶段验收项

---

## 设计原则

1. **Spec 先行** — 任何功能开发前，必须先输出 Spec 文档，经确认后再动手编码
2. **TDD 积累** — 所有功能产出必须配套测试用例，先写测试（Red），再写代码（Green）
3. **抽取靠模型，治理靠代码** — 模型负责理解与生成，代码负责预算、验收、风险控制
4. **完成由证据决定** — 验收由代码执行，不依赖模型自觉
5. **错误不抛上层** — 所有预期错误转为结构化结果，异常不向上传播
6. **状态独立于聊天历史** — Progress 与 Session 独立持久化，不依赖上下文窗口

---

## 许可证

本项目仅供学习与研究使用。
