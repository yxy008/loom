/* VSCode 扩展入口
 *
 * 实现 Agent Loom Chat 面板，通过 WebSocket 连接后端服务。
 * 后端服务复用现有 Python Agent 核心。
 */

import * as vscode from "vscode";
import { ChatViewProvider } from "./chat-view-provider";
import { ServerManager } from "./server-manager";

let serverManager: ServerManager;
let chatProvider: ChatViewProvider;

export function activate(context: vscode.ExtensionContext): void {
    console.log("[Agent Loom] 扩展已激活");

    // 初始化服务管理器
    serverManager = new ServerManager();

    // 初始化 Chat 面板
    chatProvider = new ChatViewProvider(context.extensionUri, serverManager);

    // 注册 Webview View Provider
    context.subscriptions.push(
        vscode.window.registerWebviewViewProvider(
            "loom.chatView",
            chatProvider,
            {
                webviewOptions: { retainContextWhenHidden: true },
            }
        )
    );

    // 注册命令
    context.subscriptions.push(
        vscode.commands.registerCommand("loom.chat.open", () => {
            // 聚焦到侧边栏 Chat 面板
            vscode.commands.executeCommand("workbench.view.extension.loom-sidebar");
        })
    );

    context.subscriptions.push(
        vscode.commands.registerCommand("loom.server.start", async () => {
            await serverManager.start();
            chatProvider.connect();
        })
    );

    context.subscriptions.push(
        vscode.commands.registerCommand("loom.server.stop", async () => {
            chatProvider.disconnect();
            await serverManager.stop();
        })
    );

    context.subscriptions.push(
        vscode.commands.registerCommand("loom.server.status", () => {
            serverManager.showStatus();
        })
    );

    // 自动启动后端服务（如果配置开启）
    const config = vscode.workspace.getConfiguration("loom.server");
    if (config.get<boolean>("autoStart", false)) {
        serverManager.start().then(() => {
            chatProvider.connect();
        });
    }
}

export function deactivate(): void {
    if (serverManager) {
        serverManager.stop();
    }
}
