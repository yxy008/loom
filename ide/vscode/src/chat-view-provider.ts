/* Chat 面板 Webview Provider
 *
 * 渲染侧边栏 Chat 面板，通过 WebSocket 连接后端服务。
 * 处理用户输入、事件流渲染、任务状态管理。
 */

import * as vscode from "vscode";
import { ServerManager } from "./server-manager";
import { LoomClient, TaskEvent, ModelInfo } from "./loom-client";

export class ChatViewProvider implements vscode.WebviewViewProvider {
    private view: vscode.WebviewView | undefined;
    private client: LoomClient | undefined;

    constructor(
        private readonly extensionUri: vscode.Uri,
        private readonly serverManager: ServerManager
    ) {}

    resolveWebviewView(
        webviewView: vscode.WebviewView,
        _context: vscode.WebviewViewResolveContext,
        _token: vscode.CancellationToken
    ): void {
        this.view = webviewView;

        webviewView.webview.options = {
            enableScripts: true,
            localResourceRoots: [this.extensionUri],
        };

        webviewView.webview.html = this.getHtml(webviewView.webview);

        // 接收 Webview 消息
        webviewView.webview.onDidReceiveMessage(
            (message) => this.handleMessage(message),
            undefined,
            []
        );
    }

    /** 连接后端服务 */
    connect(): void {
        if (!this.view) {
            return;
        }

        const serverUrl = this.serverManager.getServerUrl();
        this.client = new LoomClient(serverUrl);

        // 注册事件回调
        this.client.onEvent = (event: TaskEvent) => {
            this.view?.webview.postMessage({
                type: "event",
                event: event,
            });
        };

        this.client.onStatusChange = (status: string) => {
            this.view?.webview.postMessage({
                type: "status",
                status: status,
            });
        };

        this.client.onModelInfo = (info: ModelInfo) => {
            this.view?.webview.postMessage({
                type: "modelInfo",
                info: info,
            });
        };

        this.client.connect();
        this.view.webview.postMessage({
            type: "status",
            status: "connecting",
        });
    }

    /** 断开连接 */
    disconnect(): void {
        this.client?.disconnect();
        this.client = undefined;
        this.view?.webview.postMessage({
            type: "status",
            status: "disconnected",
        });
    }

    /** 处理来自 Webview 的消息 */
    private async handleMessage(message: any): Promise<void> {
        if (!this.client) {
            vscode.window.showWarningMessage("[Agent Loom] 未连接到后端服务");
            return;
        }

        switch (message.type) {
            case "sendTask":
                await this.client.runTask(message.input);
                break;
            case "cancelTask":
                await this.client.cancelTask();
                break;
            case "switchModel":
                await this.client.switchModel(message.provider);
                break;
            case "getModelInfo":
                await this.client.getModelInfo();
                break;
            case "compactContext":
                await this.client.compactContext(message.keep || 10);
                break;
        }
    }

    /** 生成 Chat 面板 HTML */
    private getHtml(webview: vscode.Webview): string {
        const styleUri = webview.asWebviewUri(
            vscode.Uri.joinPath(this.extensionUri, "webview", "style.css")
        );
        const scriptUri = webview.asWebviewUri(
            vscode.Uri.joinPath(this.extensionUri, "webview", "main.js")
        );

        return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Agent Loom Chat</title>
    <link rel="stylesheet" href="${styleUri}">
</head>
<body>
    <div id="app">
        <!-- 顶部状态栏 -->
        <div id="status-bar">
            <span id="status-indicator" class="status-disconnected">●</span>
            <span id="status-text">未连接</span>
            <span id="model-info" class="model-badge"></span>
        </div>

        <!-- 消息列表 -->
        <div id="messages"></div>

        <!-- 输入区 -->
        <div id="input-area">
            <textarea id="input" placeholder="输入任务描述，回车提交..." rows="3"></textarea>
            <div id="button-area">
                <button id="btn-send" class="btn-primary">发送</button>
                <button id="btn-cancel" class="btn-secondary" disabled>取消</button>
                <button id="btn-compact" class="btn-secondary">压缩</button>
                <button id="btn-model" class="btn-secondary">模型</button>
            </div>
        </div>
    </div>
    <script src="${scriptUri}"></script>
</body>
</html>`;
    }
}
