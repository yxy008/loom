/* Chat 面板前端逻辑
 *
 * 负责消息渲染、用户交互、与扩展主进程通信。
 */

const vscode = acquireVsCodeApi();

// DOM 元素
const messagesEl = document.getElementById("messages")!;
const inputEl = document.getElementById("input") as HTMLTextAreaElement;
const btnSend = document.getElementById("btn-send")!;
const btnCancel = document.getElementById("btn-cancel")!;
const btnCompact = document.getElementById("btn-compact")!;
const btnModel = document.getElementById("btn-model")!;
const statusIndicator = document.getElementById("status-indicator")!;
const statusText = document.getElementById("status-text")!;
const modelInfo = document.getElementById("model-info")!;

// 当前任务状态
let currentRunId: string | null = null;

// 接收扩展主进程消息
window.addEventListener("message", (event) => {
    const message = event.data;

    switch (message.type) {
        case "event":
            handleTaskEvent(message.event);
            break;
        case "status":
            updateStatus(message.status);
            break;
        case "modelInfo":
            updateModelInfo(message.info);
            break;
    }
});

// 发送任务
btnSend.addEventListener("click", () => {
    const input = inputEl.value.trim();
    if (!input) return;

    // 添加用户消息到面板
    addMessage("user", input);
    inputEl.value = "";

    // 发送给扩展主进程
    vscode.postMessage({ type: "sendTask", input: input });

    // 切换到任务运行中状态
    btnSend.disabled = true;
    btnCancel.disabled = false;
});

// 取消任务
btnCancel.addEventListener("click", () => {
    vscode.postMessage({ type: "cancelTask" });
});

// 压缩上下文
btnCompact.addEventListener("click", () => {
    vscode.postMessage({ type: "compactContext", keep: 10 });
});

// 模型信息
btnModel.addEventListener("click", () => {
    vscode.postMessage({ type: "getModelInfo" });
});

// 回车提交（Shift+Enter 换行）
inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        btnSend.click();
    }
});

// 处理任务事件
function handleTaskEvent(event: any): void {
    const method = event.method;
    const params = event.params || {};

    switch (method) {
        case "task.started":
            currentRunId = params.run_id;
            addMessage("system", `任务开始 [${params.run_id}]`);
            break;
        case "task.progress":
            addMessage(
                "progress",
                `[步骤 ${params.step}] ${params.action}${params.tool ? " -> " + params.tool : ""}`
            );
            break;
        case "task.observation":
            addMessage(
                "observation",
                `[${params.tool}] ${params.success ? "成功" : "失败"}: ${params.output.substring(0, 200)}`
            );
            break;
        case "task.completed":
            addMessage("system", "任务完成");
            resetTaskState();
            break;
        case "task.failed":
            addMessage("error", `任务失败: ${params.reason}`);
            resetTaskState();
            break;
        case "task.cancelled":
            addMessage("system", "任务已取消");
            resetTaskState();
            break;
    }

    // 自动滚动到底部
    messagesEl.scrollTop = messagesEl.scrollHeight;
}

// 重置任务状态
function resetTaskState(): void {
    currentRunId = null;
    btnSend.disabled = false;
    btnCancel.disabled = true;
}

// 更新连接状态
function updateStatus(status: string): void {
    statusIndicator.className = `status-${status}`;
    const labels: { [key: string]: string } = {
        connected: "已连接",
        connecting: "连接中",
        disconnected: "未连接",
        error: "连接错误",
    };
    statusText.textContent = labels[status] || status;
}

// 更新模型信息
function updateModelInfo(info: any): void {
    if (info && info.primary) {
        modelInfo.textContent = `${info.primary.provider}/${info.primary.model}`;
        modelInfo.title = `Provider: ${info.primary.provider}\nModel: ${info.primary.model}\nBase URL: ${info.primary.base_url}`;
    }
}

// 添加消息到面板
function addMessage(role: string, content: string): void {
    const msgEl = document.createElement("div");
    msgEl.className = `message message-${role}`;
    msgEl.textContent = content;
    messagesEl.appendChild(msgEl);

    // 自动滚动
    messagesEl.scrollTop = messagesEl.scrollHeight;
}

// 初始化
updateStatus("disconnected");
