# IDE 集成 Spec：Agent Loom 跨 IDE 接入方案

> 状态：planned
> 创建时间：2026-07-06
> 目标：把现有 CLI Agent 系统集成到 VSCode / IntelliJ IDEA / PyCharm 等 IDE 中

---

## 1. 背景与目标

### 1.1 现状

当前 Agent 系统是一个 Python CLI 应用，通过 `loom` 命令启动 REPL 交互。用户需要在终端中手动输入任务，无法在 IDE 内直接使用。

### 1.2 目标

- 在 IDE 内提供侧边栏 Chat 面板，复用现有 Agent 能力
- 支持 VSCode、IntelliJ IDEA、PyCharm 三大 IDE
- 后端独立运行，多 IDE 可同时连接
- 流式渲染事件（工具调用、决策、观察）
- 支持会话恢复、模型切换、上下文压缩等 CLI 已有功能

### 1.3 非目标

- 不做代码补全（Tab 补全），那是 LSP 的职责
- 不做内联编辑（Ctrl+I），后续阶段再考虑
- 不替换 IDE 原生功能

---

## 2. 整体架构

```
┌─────────────────────────────────────────────────────┐
│              IDE 插件层（前端）                      │
│  ┌──────────────┐  ┌──────────────────────────────┐ │
│  │ VSCode 扩展  │  │ JetBrains 插件               │ │
│  │ (TypeScript) │  │ (Kotlin)                     │ │
│  │  - Chat 面板 │  │  - Chat Tool Window          │ │
│  │  - 流式渲染  │  │  - 流式渲染                  │ │
│  └──────┬───────┘  └────────────┬─────────────────┘ │
└─────────┼────────────────────────┼──────────────────┘
          │ WebSocket              │ WebSocket
          │ (JSON-RPC)             │ (JSON-RPC)
┌─────────▼────────────────────────▼──────────────────┐
│           Agent 后端服务（Python）                   │
│  ┌────────────────────────────────────────────────┐ │
│  │  FastAPI + WebSocket Server                    │ │
│  │  - /ws/chat       双向流式对话                  │ │
│  │  - /ws/tasks      任务管理                      │ │
│  │  - /rest/sessions 会话管理                      │ │
│  │  - /rest/models   模型管理                      │ │
│  └────────────────┬───────────────────────────────┘ │
│                   │                                 │
│  ┌────────────────▼───────────────────────────────┐ │
│  │  现有 Agent 核心（复用）                        │ │
│  │  - ModelClient + Decider                        │ │
│  │  - AgentLoop + ToolRegistry                     │ │
│  │  - ContractBuilder                              │ │
│  │  - CheckpointManager                            │ │
│  │  - EventBus                                     │ │
│  └────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────┘
```

### 2.1 设计原则

1. **后端复用**：不改现有 Agent 核心，只在外层包一层 HTTP/WS 服务
2. **协议统一**：所有 IDE 客户端使用同一套 JSON-RPC 协议
3. **瘦客户端**：IDE 插件只负责 UI 渲染与事件转发，不承载业务逻辑
4. **可独立部署**：后端服务可独立运行，不依赖 IDE

---

## 3. 后端服务契约

### 3.1 REST API

#### 会话管理

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/sessions` | 列出所有会话 |
| GET | `/api/sessions/{id}` | 获取会话详情 |
| DELETE | `/api/sessions/{id}` | 删除会话 |
| POST | `/api/sessions/{id}/resume` | 恢复会话 |

#### 模型管理

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/models` | 查看当前模型配置 |
| GET | `/api/models/providers` | 列出已注册 Provider |
| POST | `/api/models/switch` | 切换 Provider |

#### 健康检查

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查 |

### 3.2 WebSocket API（JSON-RPC 2.0）

#### 连接

```
ws://localhost:8765/ws/chat
```

#### 客户端 → 服务端

| 方法 | 参数 | 说明 |
|------|------|------|
| `task.run` | `{user_input: str, session_id?: str}` | 提交任务 |
| `task.cancel` | `{run_id: str}` | 取消任务 |
| `session.list` | `{}` | 列出会话 |
| `session.resume` | `{session_id: str}` | 恢复会话 |
| `model.switch` | `{provider: str}` | 切换 Provider |
| `context.compact` | `{keep: int}` | 压缩上下文 |

#### 服务端 → 客户端（事件推送）

| 事件 | 参数 | 说明 |
|------|------|------|
| `task.started` | `{run_id, session_id, intent}` | 任务开始 |
| `task.progress` | `{run_id, step, action, tool?}` | 任务进度 |
| `task.observation` | `{run_id, tool, success, output}` | 工具观察 |
| `task.completed` | `{run_id, is_complete, summary}` | 任务完成 |
| `task.failed` | `{run_id, reason}` | 任务失败 |
| `task.cancelled` | `{run_id}` | 任务取消 |
| `model.changed` | `{provider, model}` | 模型切换通知 |

### 3.3 消息格式

```json
{
  "jsonrpc": "2.0",
  "id": "req-001",
  "method": "task.run",
  "params": {
    "user_input": "实现快速排序",
    "session_id": null
  }
}
```

响应：
```json
{
  "jsonrpc": "2.0",
  "id": "req-001",
  "result": {
    "run_id": "abc123",
    "session_id": "loom-session-0001"
  }
}
```

事件推送（无 id，有 method）：
```json
{
  "jsonrpc": "2.0",
  "method": "task.progress",
  "params": {
    "run_id": "abc123",
    "step": 1,
    "action": "file_read"
  }
}
```

---

## 4. VSCode 扩展设计

### 4.1 目录结构

```
ide/vscode/
├── package.json          # 扩展清单
├── tsconfig.json
├── src/
│   ├── extension.ts      # 扩展入口
│   ├── server-client.ts  # WebSocket 客户端
│   ├── chat-panel.ts     # Chat 面板管理
│   ├── protocol.ts       # JSON-RPC 协议类型
│   └── ui/
│       └── chat.html     # Webview HTML
└── webview/
    ├── main.js           # Webview 前端 JS
    └── style.css
```

### 4.2 核心命令

- `loom.chat.open` — 打开 Chat 面板
- `loom.chat.send` — 发送消息
- `loom.server.start` — 启动后端服务
- `loom.server.stop` — 停止后端服务
- `loom.server.status` — 查看服务状态

### 4.3 配置项

```json
{
  "loom.server.host": "localhost",
  "loom.server.port": 8765,
  "loom.server.autoStart": true,
  "loom.server.pythonPath": ".venv/Scripts/python.exe",
  "loom.ui.theme": "auto"
}
```

---

## 5. JetBrains 插件设计

### 5.1 目录结构

```
ide/intellij/
├── build.gradle.kts      # Gradle 构建配置
├── src/main/
│   ├── kotlin/com/loom/
│   │   ├── LoomPlugin.kt          # 插件入口
│   │   ├── ChatToolWindow.kt         # Tool Window
│   │   ├── ServerClient.kt           # WebSocket 客户端
│   │   ├── Protocol.kt               # JSON-RPC 类型
│   │   └── ui/
│   │       └── ChatPanel.kt          # JCEF 面板
│   └── resources/
│       ├── META-INF/plugin.xml       # 插件清单
│       └── icon/
└── src/test/kotlin/                   # 测试
```

### 5.2 兼容性

- 基于 IntelliJ Platform 2023.1+
- 支持 IDEA、PyCharm、WebStorm、GoLand 等
- 使用 JCEF（Chromium Embedded）渲染 Chat UI

---

## 6. 分阶段计划

### 阶段 1：后端服务（核心）

**目标**：把 Agent 包装成 HTTP/WebSocket 服务

**任务**：
1. 新建 `src/server/` 模块
2. 实现 FastAPI 应用（REST + WebSocket）
3. 复用现有 ModelClient、AgentLoop、ContractBuilder
4. 实现 JSON-RPC 协议处理
5. 实现 EventBus → WebSocket 事件转发
6. 编写测试用例

**验收标准**：
- 后端服务可独立启动：`python -m src.server`
- WebSocket 连接成功
- 任务提交后能流式推送事件
- 支持取消任务、切换模型、压缩上下文

### 阶段 2：VSCode 扩展

**目标**：在 VSCode 中提供 Chat 面板

**任务**：
1. 初始化 VSCode 扩展项目
2. 实现 Chat 面板（Webview）
3. 实现 WebSocket 客户端
4. 实现事件流渲染
5. 实现配置项（服务地址、自动启动）
6. 支持任务提交、取消、模型切换

**验收标准**：
- 在 VSCode 中能打开 Chat 面板
- 能提交任务并看到流式输出
- 能取消任务、切换模型
- 后端服务可自动启动或手动连接

### 阶段 3：JetBrains 插件

**目标**：在 IntelliJ/PyCharm 中提供 Chat 面板

**任务**：
1. 初始化 Gradle 插件项目
2. 实现 Tool Window + JCEF 面板
3. 实现 WebSocket 客户端
4. 复用 VSCode 的 Webview UI
5. 支持任务提交、取消、模型切换

**验收标准**：
- 在 IDEA/PyCharm 中能打开 Chat Tool Window
- 能提交任务并看到流式输出
- 能取消任务、切换模型

---

## 7. 兼容影响

### 7.1 对现有代码的影响

- **不修改**：现有 `src/cli/`、`src/agent/`、`src/model/` 等核心模块
- **新增**：`src/server/` 模块（独立于 CLI）
- **复用**：ModelClient、AgentLoop、ContractBuilder、ToolRegistry、CheckpointManager、EventBus

### 7.2 入口兼容

- `loom` CLI 命令保持不变
- 新增 `python -m src.server` 启动后端服务
- IDE 插件启动时自动拉起后端服务（可选）

---

## 8. 依赖

### 后端（Python）

- `fastapi` — Web 框架
- `uvicorn` — ASGI 服务器
- `websockets` — WebSocket 支持（FastAPI 内置）
- 现有依赖不变

### VSCode 扩展

- `ws` — WebSocket 客户端
- `vscode` — VSCode Extension API

### JetBrains 插件

- `org.jetbrains.plugins:platform` — IntelliJ Platform
- `org.cef:cef` — JCEF（Chromium Embedded）
- `kotlinx-serialization-json` — JSON 序列化
