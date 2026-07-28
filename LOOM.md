# LOOM.md

本项目是 Coding Agent Loom 系统（类似 Claude Code / Codex 的 Agent 运行与控制系统）。
本文件是项目级上下文，会在每次任务开始时自动注入到模型上下文中（对标 Claude Code 的 CLAUDE.md 机制）。

---

## 项目简介

Loom 是一个 Agent 运行控制框架，核心目标是将"任务治理"从"模型能力"中分离出来：**抽取靠模型，治理靠代码**。模型负责理解与生成，代码负责预算、验收、风险控制与状态管理。

主要能力：
- 任务契约驱动（TaskContract）
- 四问法达标体系（T1-T4 独立验收）
- 完整执行轨迹（Trace）与失败归因
- 独立验收机制（CompletionGate + Verifier）
- 多 Agent 协作（Orchestrator + SubAgent）
- 跨会话恢复（Checkpoint + Handoff）
- 统一事件流（EventBus）
- 上下文压缩（ContextCompactor 两级压缩）
- 项目级上下文（ProjectContext 自动加载 LOOM.md）
- Hooks 扩展机制（6 类 Hook 事件）
- Plan 模式（5 状态机：READ_ONLY → DRAFTING → PROPOSING → APPROVED → EXECUTING）
- 权限模式（7 种：default / acceptEdits / plan / bypassPermissions / readonly / askUser / dangerous）
- Web 工具（WebSearch / WebFetch）
- 子任务工具（TaskTool 启动子 Agent）
- 用户交互工具（AskUserTool 多问题多选项）
- MCP 协议（stdio Server 暴露 Agent 能力 + 客户端工具包装）

---

## 技术栈

- 语言：Python >= 3.10
- 操作系统：Windows（PowerShell 环境）
- 依赖管理：pip + venv（虚拟环境位于 `.venv/`）
- 模型交互：agently / openai / anthropic / http 兼容 Provider
- 测试框架：pytest
- 静态检查：pyright（basic 模式，必须 0 错误）
- Web 框架：FastAPI + uvicorn（用于 IDE 插件接入）

---

## 编码规范

- 所有源文件使用 **UTF-8** 编码
- 注释使用**中文**，并确保无乱码
- 代码中**不要有 emoji**
- 已实现的功能尽量不要修改，专注当前任务范围
- 修改函数实现时，先理解原逻辑，在原基础上增量修改，保留原有逻辑
- 不考虑 fallback，不写未必要的防御性代码
- 不主动编写测试脚本（除非用户明确要求）
- 不主动写项目说明 md（除非用户明确要求）

### Python 风格
- 使用 `from __future__ import annotations` 启用延迟注解求值
- 类型注解使用 PEP 604 语法（`str | None` 而非 `Optional[str]`）
- 数据类使用 `@dataclass`
- 协议使用 `Protocol` + `@runtime_checkable`
- 异常不向上抛：转为结构化结果，由调用方处理

---

## 目录结构说明

```
loom/
├── src/                          # 源代码
│   ├── acceptance/               # 四问法达标验收（FourQuestionAcceptor）
│   ├── agent/                    # Agent Loop 与状态机
│   │   ├── loop.py               # AgentLoop 主循环（PLAN-ACT-OBSERVE-REFLECT）
│   │   ├── decider.py            # ModelDecider 决策器（注入项目上下文）
│   │   ├── plan_mode.py          # PlanMode 状态机（P3-10，5 状态）
│   │   ├── state.py              # AgentState 状态机
│   │   └── types.py              # Action/Observation/Decider 协议
│   ├── cli/                      # 命令行界面
│   │   ├── __main__.py           # 入口（loom 命令）
│   │   ├── app.py                # CLIApp REPL + /context /plan /permission /mcp 等命令
│   │   ├── runner.py             # DefaultTaskRunner（注入 ProjectContext）
│   │   ├── cancel.py             # CancelController 协作式取消
│   │   └── stream.py             # StreamingRenderer 流式渲染
│   ├── config/                   # 配置加载（.env / 环境变量）
│   ├── context/                  # 上下文窗口管理
│   │   ├── project_context.py    # ProjectContext 项目级上下文（P1-3，自动加载 LOOM.md）
│   │   ├── prompt.py             # PromptBuilder 系统提示组装
│   │   ├── compactor.py          # ContextCompactor 两级压缩（P0-1）
│   │   └── window.py             # ContextWindow 消息窗口
│   ├── contract/                 # 任务契约（TaskContract）
│   ├── events/                   # 统一事件流（EventBus，14 种事件类型）
│   ├── hooks/                    # Hooks 扩展机制（P1-4，6 类 Hook 事件）
│   │   ├── types.py              # HookEvent / HookCallback 等类型
│   │   └── manager.py            # HooksManager 注册与触发
│   ├── mcp/                      # MCP 协议（P2-9，客户端 + stdio Server）
│   │   ├── client.py             # MCP 客户端
│   │   ├── stdio_server.py       # MCP stdio Server（向 IDE 暴露 Agent 能力）
│   │   ├── config_loader.py      # MCP 配置加载
│   │   ├── tool_wrapper.py       # MCP 工具包装为本地 ToolBase
│   │   └── types.py              # MCP 数据类型
│   ├── memory/                   # Hermes 自进化长期记忆（四层流水线）
│   ├── model/                    # 模型交互与路由
│   ├── observability/            # 观测、验证与 Eval（Trace/Verifier/CompletionGate）
│   ├── orchestrator/             # 多 Agent 调度（Decomposer/Dispatcher/Aggregator）
│   ├── security/                 # 安全策略（PolicyGate/Permissions）
│   │   ├── policy.py             # PolicyGate 策略门
│   │   ├── permissions.py        # 权限管理
│   │   ├── permission_mode.py    # PermissionMode 7 种模式（P3-11）
│   │   └── types.py              # RiskLevel 等类型
│   ├── server/                   # HTTP/WebSocket 服务（IDE 插件接入）
│   │   ├── app.py                # FastAPI 应用
│   │   └── protocol.py           # 协议定义
│   ├── session/                  # 会话与状态（Session/Progress/Checkpoint）
│   ├── skills/                   # Skills 系统
│   │   ├── loader.py             # SkillsLoader 渐进式披露
│   │   └── types.py              # Skill 数据类型
│   ├── subagent/                 # 子 Agent 协作（5 状态生命周期）
│   └── tools/                    # 工具集
│       ├── base.py               # ToolBase 基类
│       ├── shell.py              # ShellTool 命令执行
│       ├── file.py               # FileTool 文件操作
│       ├── edit.py               # EditTool 文件编辑
│       ├── search.py             # SearchTool 代码搜索
│       ├── todo_store.py         # TodoStore 单例（P0-2）
│       ├── todo_write.py         # TodoWrite 工具（P0-2）
│       ├── todo_list.py          # TodoList 工具（P0-2）
│       ├── skill_tool.py         # SkillTool 调用 Skill（P1-5）
│       ├── skill_list_tool.py    # SkillListTool 列出 Skills（P1-5）
│       ├── task_tool.py          # TaskTool 子任务工具（P2-6）
│       ├── web_search.py         # WebSearch 工具（P2-7）
│       ├── web_fetch.py          # WebFetch 工具（P2-7）
│       ├── ask_user_tool.py      # AskUserTool 交互工具（P2-8）
│       └── registry.py           # 工具注册表
├── test/                         # 测试用例（pytest，1614+ 用例）
├── spec/                         # Spec 文档
├── .trae/specs/                  # Trae Spec 文档
├── LOOM.md                    # 本文件（项目级上下文，自动注入）
├── pyproject.toml                # 项目配置
└── requirements.txt              # 依赖清单
```

---

## 常用命令

### 启动
```powershell
# 激活虚拟环境
.\.venv\Scripts\Activate.ps1

# 进入交互式 REPL
python main.py
# 或（已 pip install -e .）
loom

# 单次执行任务
python main.py --once "在 src/utils.py 中实现快速排序"

# 恢复最近会话
python main.py -c

# 列出可恢复会话
python main.py -l
```

### CLI 内置命令（REPL 中使用）
- `/help` 查看所有命令
- `/status` 查看上次任务状态
- `/model` / `/model list` / `/model switch <name>` 模型相关
- `/tools` / `/tools <name>` 工具相关
- `/context` 查看项目上下文（LOOM.md 内容预览）
- `/compact` / `/compact <n>` 压缩上下文（保留最近 n 条）
- `/tasks` 查看任务列表
- `/skills` / `/skills reload` 列出/重载 Skills
- `/plugins` 列出已加载的 Plugins
- `/plan` / `/plan on` / `/plan off` / `/plan show` / `/plan approve` / `/plan reject <r>` / `/plan clear` Plan 模式
- `/permission` / `/permission list` / `/permission set <mode>` 权限模式
- `/mcp` / `/mcp servers` / `/mcp tools` / `/mcp connect <name>` / `/mcp disconnect <name>` MCP 管理
- `/exit` 退出

### 测试与检查
```powershell
# 运行全部测试
python -m pytest test/ -v

# 静态类型检查（必须 0 错误）
pyright src/

# 检查指定文件
pyright src\context\project_context.py
```

---

## 模型配置

在项目根目录 `.env` 文件中配置：
```env
MODEL_PROVIDER=openai            # agently / openai / anthropic / http
MODEL_API_KEY=sk-xxx
MODEL_BASE_URL=https://api.openai.com/v1
MODEL_NAME=gpt-4
```
