## Loom 基础能力优化方案

**评估日期**: 2026-07-08
**目标**: 缩小与 Claude Code / OpenAI Codex / Aider 等生产级编码智能体的差距

---

### 现状诊断

通过深入阅读源码，当前 Loom 在基础能力上的核心差距可以归结为四个层面的问题：

**模型交互层**：Agent 每一步都是无状态的单轮请求，工具调用依赖模型在自由文本中生成 JSON（未启用 native function calling），导致工具调用不可靠、推理上下文每步丢失。

**CLI 表现层**：所有输出都是裸 `print()` 纯文本，没有 Markdown 渲染、没有语法高亮、没有 diff 展示、没有颜色、模型推理时终端完全静默无 spinner。

**流式体验层**：不存在 token 级别的流式输出。模型的文本生成过程对用户完全不可见，只有在决策完成（选完工具后）才输出一个 `[TOOL CALL]` 行。

**代码编辑层**：文件读取无行号、不支持部分读取；编辑工具用精确字符串匹配（大编辑易失败）；搜索用纯 Python 实现（大仓库慢）；工具结果截断到 120 字符。

---

### 优化方案：分四期推进

---

#### 第一期：模型交互重构（地基，其他一切依赖于此）

##### 1.1 启用 Native Function Calling — 置信度 92%

**现状**：工具以文本描述注入 system prompt，模型在回复的文本中生成 JSON 格式的工具调用。OpenAI 的 `tools` 参数虽然传了但从未消费 `message.tool_calls`；Anthropic provider 完全没传 tools。

**方案**：

改造 `openai_provider.py` 的 `_extract_result` 方法，优先读取 `message.tool_calls` 而非 `message.content`。当 `tool_calls` 非空时，解析为结构化的 Action。改造 `anthropic_provider.py`，将 `req.tools` 传入 API 的 `tools` 参数，并处理 `tool_use` 类型的 content block。在 `decider.py` 中维护两条路径：provider 支持 function calling 时走 native 路径，不支持时（如 Agently）fallback 到当前的 JSON 文本解析。

**收益**：工具调用可靠性从约 70-80%（估算）提升到 99%+，这是所有后续优化的前提。

**工作量**：约 2-3 天，改动集中在 3 个 provider + decider。

**风险**：低。OpenAI/Anthropic SDK 的 function calling 文档完善，改动是确定性的。

---

##### 1.2 多轮对话历史 — 置信度 88%

**现状**：`ModelDecider._build_user_input()` 每步从零构建 prompt，只传入最近 10 条 observation 的 300 字符摘要。模型看不到自己的推理链条，每步都像重新开始。

**方案**：

在 `ModelDecider` 中维护一个 `messages: list[dict]` 对话历史。每步追加：assistant 的 reasoning + tool_call、tool 的返回结果作为 `tool` role message。用 `ContextWindow`（当前是死代码）管理历史长度，超出预算时用 `ContextCompactor` 压缩早期消息。保留 system prompt 不变，conversation 部分保持完整多轮。

**收益**：模型能跟踪自己的推理过程，理解"我刚才读了这个文件，现在需要修改它"这种上下文。对复杂多步任务的质量提升巨大。

**工作量**：约 3-4 天，需要重构 decider 的 prompt 构建逻辑 + 激活 ContextWindow。

**风险**：中。需要仔细处理消息格式在不同 provider 间的差异（OpenAI 用 `tool` role，Anthropic 用 `tool_result` content block）。

---

##### 1.3 Token 计数与预算 — 置信度 95%

**现状**：`AgentLoop` 中 `tokens_used` 初始化为 0 后从未递增，token 预算检查是死代码。

**方案**：

用 `tiktoken`（OpenAI）或 provider 返回的 `usage` 字段统计实际 token 消耗。在每步循环中累加，与 `contract.budget.max_tokens` 对比。超预算时触发 compaction 或 graceful stop。

**收益**：预算机制真正生效，防止 token 超支。

**工作量**：约 1 天。

**风险**：极低。纯增量改动。

---

##### 1.4 并行工具调用 — 置信度 82%

**现状**：每个 PLAN-ACT-OBSERVE-REFLECT 循环只执行一个工具调用。模型想读 5 个文件需要 5 个完整循环。

**方案**：

Native function calling 启用后，模型可在一轮响应中返回多个 `tool_calls`。`AgentLoop` 的 ACT 阶段改为检测多个 tool call 并用 `asyncio.gather` 并行执行。每个结果作为独立的 `tool` message 追加到对话历史。

**收益**：多文件读取、批量编辑等场景提速 3-5 倍。

**工作量**：约 2 天。

**风险**：中。需要处理部分失败（5 个工具调用中 2 个成功 3 个失败）的情况。

---

#### 第二期：CLI 体验升级（用户最直观感知）

##### 2.1 引入 Rich 终端渲染 — 置信度 90%

**现状**：零终端 UI 依赖，所有输出是 `print()` 纯文本。

**方案**：

引入 `rich` 库作为核心依赖。创建 `src/cli/display.py` 作为统一的展示层，封装 `rich.console.Console`。改造 `StreamingRenderer` 的 `EventFormatter`，用 `rich` 的 `Panel`、`Table`、`Markdown`、`Syntax` 等组件渲染输出。具体包括：

- 工具调用显示为带图标的彩色面板：`⚡ file_read("src/main.py")`
- 工具结果显示为语法高亮的代码块（自动检测语言）
- 文件编辑显示为彩色 unified diff（红色删除、绿色新增）
- 任务状态用颜色区分：绿色 COMPLETED、红色 FAILED、黄色 IN_PROGRESS
- 任务结束展示统计面板（步骤数、token 用量、耗时、文件改动列表）

**收益**：CLI 体验从"看日志"级别提升到"现代终端应用"级别。

**工作量**：约 3-4 天。

**风险**：低。Rich 是成熟库（Python 生态广泛使用），改动是增量式的。

---

##### 2.2 Token 级流式输出 — 置信度 85%

**现状**：`ModelClient` 的 `complete()` 方法是阻塞式调用，等全部生成完才返回。用户看到的是长时间静默后突然出现完整回复。

**方案**：

分两层实现。底层：在 `ModelProvider` Protocol 中新增 `stream()` 方法（或给 `complete()` 加 `stream=True` 参数），使用 OpenAI SDK 的 `stream=True` 模式和 Anthropic 的 `stream=True`。每个 token chunk 通过新增的 `EventType.TOKEN_STREAMED` 事件发出。上层：`StreamingRenderer` 收到 `TOKEN_STREAMED` 事件时实时追加输出到终端（用 `rich` 的 `Live` display 做增量渲染）。

模型的 reasoning/explanation 文本（非工具调用部分）应直接流式输出给用户，让用户看到"Agent 在思考什么"。

**收益**：用户获得实时反馈，不再面对长时间静默。体验质的飞跃。

**工作量**：约 4-5 天，涉及 provider 层 + 事件系统 + 渲染器。

**风险**：中。流式 + function calling 的组合需要仔细处理（流式输出文本 → 检测到 tool_call → 切换到工具执行）。OpenAI SDK 对此有良好支持，Anthropic 稍复杂。

---

##### 2.3 推理等待指示器 — 置信度 95%

**现状**：模型推理期间（5-30 秒）终端完全静默。

**方案**：

在 `StreamingRenderer` 中，当收到 `AGENT_DECISION` 事件（Agent 开始思考）时启动一个 `rich.spinner.Spinner`，显示 "Thinking..." 和已耗时秒数。当收到后续事件时停止 spinner。如果 2.2 的流式输出已实现，spinner 在第一个 token 到达时自动消失。

**收益**：用户明确知道系统在运行而非卡死。

**工作量**：约 0.5 天。

**风险**：极低。

---

##### 2.4 输入体验增强 — 置信度 88%

**现状**：使用裸 `input("loom> ")` ，无历史记录、无多行编辑、无补全。

**方案**：

引入 `prompt_toolkit`，替换 `input()` 调用。获得：上下箭头历史记录、多行编辑（Shift+Enter）、Ctrl+C 优雅中断、路径补全（输入 `/` 命令时）。可选：添加 `/` 命令的自动补全菜单。

**收益**：输入体验从"记事本"提升到"现代 REPL"级别。

**工作量**：约 1-2 天。

**风险**：低。prompt_toolkit 是成熟库，API 清晰。

---

#### 第三期：代码编辑能力提升

##### 3.1 文件读取增强（行号 + 部分读取）— 置信度 95%

**现状**：`FileReadTool` 读取整个文件，无行号。大文件直接撑爆上下文。

**方案**：

给 `FileReadTool` 增加 `offset`（起始行）和 `limit`（行数）参数。输出时自动添加行号前缀（格式：`  1 | import os`，参考 Claude Code 的格式）。不指定 offset/limit 时仍读全文，但超大文件（超过阈值如 2000 行）自动提示使用部分读取。

**收益**：模型能精准引用代码位置，大文件不再撑爆上下文。

**工作量**：约 1 天。

**风险**：极低。

---

##### 3.2 项目结构感知（Repo Map）— 置信度 80%

**现状**：Agent 对项目结构一无所知，只能通过 grep/glob 盲搜。

**方案**：

实现 `RepoMapGenerator`，扫描项目目录生成压缩的项目结构视图：目录树（忽略 node_modules/.git 等）、每个文件的类/函数签名（用 `ast` 模块解析 Python，用 tree-sitter 解析其他语言）、import 关系。在项目上下文中自动注入 repo map，Agent 每步都能看到项目的"鸟瞰图"。

这个方案参考 Aider 的 repo map 设计，但可以先只支持 Python（用标准库 `ast`），后续扩展其他语言。

**收益**：Agent 不再需要花 3-5 步搜索才能定位目标文件，直接从 repo map 中获取项目结构。

**工作量**：约 3-4 天。

**风险**：中。Python 用 ast 模块确定性高，但多语言支持需要 tree-sitter 依赖，增加复杂度。

---

##### 3.3 搜索工具增强 — 置信度 90%

**现状**：Grep 用纯 Python 实现，逐文件 `read_text()` 全量加载，无上下文行。

**方案**：

三处改进。第一，Grep 结果增加 `-A`/`-B`/`-C` 上下文行参数，让模型看到匹配位置的上下文。第二，增加二进制文件检测（magic bytes 或扩展名黑名单），跳过非文本文件。第三，可选：检测系统是否安装了 ripgrep，有则用 subprocess 调用 rg（速度快 10-100 倍），无则 fallback 到当前的 Python 实现。

**收益**：搜索结果更有意义，大仓库搜索速度大幅提升。

**工作量**：约 2 天。

**风险**：低。

---

##### 3.4 编辑工具容错增强 — 置信度 78%

**现状**：`FileEditTool` 要求 `old_string` 精确匹配，模型稍有偏差（空格、换行、已被 compaction 截断的内容）就失败。

**方案**：

分三层容错。第一层：精确匹配失败时，尝试模糊匹配（忽略行尾空格差异、统一换行符）。第二层：如果仍失败，用 `difflib.SequenceMatcher` 找到最接近的匹配段，提示模型确认。第三层：支持 line-range 编辑模式（`edit(file, start_line, end_line, new_content)`），模型可以用行号而非精确内容来定位修改区域。

**收益**：编辑成功率从估算的 70-80% 提升到 95%+。

**工作量**：约 3 天。

**风险**：中。模糊匹配可能引入误编辑，需要仔细设计安全阈值。

---

#### 第四期：上下文智能

##### 4.1 激活 ContextWindow + 智能 Compaction — 置信度 82%

**现状**：`ContextWindow`（8000 字符预算、pin 机制）是死代码。Compactor 的微压缩把所有旧工具输出截断到 100 字符，过于激进。

**方案**：

将 `ContextWindow` 接入 `ModelDecider`，用 token 预算（而非字符预算）管理上下文。对不同类型的消息设置不同的压缩优先级：文件内容最早被压缩，工具结果次之，模型推理和工具调用参数保持完整最久。Compaction 使用更便宜的 secondary 模型而非 primary 模型。

**工作量**：约 3 天。

**风险**：中。需要仔细调校压缩策略，避免压掉关键信息。

---

##### 4.2 对话持久化与恢复 — 置信度 85%

**现状**：`CheckpointManager` 存在但只保存 observations，不保存对话历史。重启 REPL 后上下文全丢。

**方案**：

将完整的多轮对话历史（1.2 实现后）序列化到 checkpoint。REPL 重启时可 `/resume` 恢复完整对话。会话内 `/clear` 可选保留或清除历史。

**工作量**：约 2 天（依赖 1.2 多轮对话实现）。

**风险**：低。

---

### 置信度总览

| # | 优化项 | 置信度 | 工作量 | 优先级 | 依赖 |
|---|--------|--------|--------|--------|------|
| 1.1 | Native Function Calling | **92%** | 2-3天 | P0 | 无 |
| 1.2 | 多轮对话历史 | **88%** | 3-4天 | P0 | 1.1 |
| 1.3 | Token 计数与预算 | **95%** | 1天 | P0 | 无 |
| 1.4 | 并行工具调用 | **82%** | 2天 | P1 | 1.1 |
| 2.1 | Rich 终端渲染 | **90%** | 3-4天 | P1 | 无 |
| 2.2 | Token 级流式输出 | **85%** | 4-5天 | P1 | 1.1 |
| 2.3 | 推理等待指示器 | **95%** | 0.5天 | P1 | 2.1 |
| 2.4 | 输入体验增强 | **88%** | 1-2天 | P2 | 无 |
| 3.1 | 文件读取增强 | **95%** | 1天 | P1 | 无 |
| 3.2 | 项目结构感知 | **80%** | 3-4天 | P2 | 无 |
| 3.3 | 搜索工具增强 | **90%** | 2天 | P2 | 无 |
| 3.4 | 编辑工具容错 | **78%** | 3天 | P2 | 3.1 |
| 4.1 | 智能 Compaction | **82%** | 3天 | P3 | 1.2 |
| 4.2 | 对话持久化 | **85%** | 2天 | P3 | 1.2 |

**总工作量估算**: 约 30-38 天（单人全职），建议按 P0 → P1 → P2 → P3 顺序推进。

---

### 建议的推进节奏

**第一周（P0 地基）**：1.1 + 1.3 → 工具调用可靠性 + 预算机制。这是所有后续优化的前提，必须最先完成。

**第二周（P1 体验核心）**：1.2 + 2.1 + 2.3 + 3.1 → 多轮对话 + Rich 渲染 + Spinner + 文件读取增强。用户能直观感受到"这个 Agent 变聪明了也变好看了"。

**第三周（P1 补齐）**：1.4 + 2.2 + 3.3 → 并行工具 + 流式输出 + 搜索增强。从"能用"到"好用"。

**第四周+（P2/P3）**：按实际需要选择性推进。2.4 输入增强和 3.2 Repo Map 是用户日常体验提升最大的两项。

---

### 置信度说明

置信度反映的是"按此方案实施后，能否达到预期的优化效果"的把握程度。高置信度（90%+）意味着方案路径清晰、技术成熟、风险可控；中等置信度（78-89%）意味着方案方向正确但实施中有需要注意的技术风险点。所有方案的置信度都在 78% 以上，因为底层架构（事件系统、Provider 抽象、Tool 注册表）设计良好，支持增量改造。
