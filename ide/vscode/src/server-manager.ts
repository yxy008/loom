/* 后端服务管理器
 *
 * 负责启动/停止 Python 后端服务（loom-server）。
 * 支持自动检测服务状态、配置 Python 路径。
 */

import * as vscode from "vscode";
import { exec, execFile, ChildProcess } from "child_process";
import * as path from "path";

export class ServerManager {
    private process: ChildProcess | null = null;
    private _isRunning: boolean = false;
    private _isManaged: boolean = false; // 是否由扩展启动（true=扩展启动，false=外部启动）

    get isRunning(): boolean {
        return this._isRunning;
    }

    /** 启动后端服务 */
    async start(): Promise<void> {
        if (this._isRunning) {
            vscode.window.showInformationMessage("[Agent Loom] 服务已在运行中");
            return;
        }

        // 先检测服务是否已在外部启动
        const externalRunning = await this.checkExternal();
        if (externalRunning) {
            this._isRunning = true;
            this._isManaged = false;
            vscode.window.showInformationMessage(
                "[Agent Loom] 已连接到外部运行的后端服务"
            );
            return;
        }

        // 启动后端服务
        const config = vscode.workspace.getConfiguration("loom.server");
        const host = config.get<string>("host", "localhost");
        const port = config.get<number>("port", 8765);
        const pythonPath = config.get<string>("pythonPath", "");

        // 确定工作目录：优先使用工作区根目录
        const cwd = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || process.cwd();

        // 确定 Python 命令
        const pythonCmd = pythonPath || this.detectPython();

        if (!pythonCmd) {
            const choice = await vscode.window.showErrorMessage(
                "[Agent Loom] 未找到 Python 解释器，请配置 loom.server.pythonPath",
                "打开设置"
            );
            if (choice) {
                vscode.commands.executeCommand(
                    "workbench.action.openSettings",
                    "loom.server.pythonPath"
                );
            }
            return;
        }

        // 启动后端进程
        try {
            this.process = execFile(
                pythonCmd,
                ["-m", "src.server", "--host", host, "--port", String(port)],
                {
                    cwd: cwd,
                    maxBuffer: 10 * 1024 * 1024,
                }
            );

            this.process.stdout?.on("data", (data) => {
                console.log(`[loom-server] ${data}`);
            });

            this.process.stderr?.on("data", (data) => {
                console.error(`[loom-server] ${data}`);
            });

            this.process.on("exit", (code) => {
                console.log(`[loom-server] 进程退出，退出码 ${code}`);
                this._isRunning = false;
                this._isManaged = false;
                this.process = null;
            });

            // 等待服务启动
            await this.waitForReady(host, port, 10000);

            this._isRunning = true;
            this._isManaged = true;
            vscode.window.showInformationMessage(
                `[Agent Loom] 后端服务已启动：http://${host}:${port}`
            );
        } catch (error) {
            vscode.window.showErrorMessage(
                `[Agent Loom] 启动失败：${error}`
            );
        }
    }

    /** 停止后端服务 */
    async stop(): Promise<void> {
        if (!this._isRunning) {
            return;
        }

        if (this._isManaged && this.process) {
            this.process.kill("SIGTERM");
            this.process = null;
        }

        this._isRunning = false;
        this._isManaged = false;
        vscode.window.showInformationMessage("[Agent Loom] 后端服务已停止");
    }

    /** 显示服务状态 */
    showStatus(): void {
        const config = vscode.workspace.getConfiguration("loom.server");
        const host = config.get<string>("host", "localhost");
        const port = config.get<number>("port", 8765);

        const status = this._isRunning ? "运行中" : "未运行";
        const mode = this._isManaged ? "（扩展管理）" : "（外部启动）";

        vscode.window.showInformationMessage(
            `[Agent Loom] 服务状态：${status}${mode}\n地址：${host}:${port}`
        );
    }

    /** 获取服务 URL */
    getServerUrl(): string {
        const config = vscode.workspace.getConfiguration("loom.server");
        const host = config.get<string>("host", "localhost");
        const port = config.get<number>("port", 8765);
        return `ws://${host}:${port}/ws/chat`;
    }

    /** 检测外部服务是否在运行 */
    private async checkExternal(): Promise<boolean> {
        const config = vscode.workspace.getConfiguration("loom.server");
        const host = config.get<string>("host", "localhost");
        const port = config.get<number>("port", 8765);

        return new Promise((resolve) => {
            const http = require("http");
            const req = http.get(
                `http://${host}:${port}/api/health`,
                (res: any) => {
                    resolve(res.statusCode === 200);
                }
            );
            req.on("error", () => resolve(false));
            req.setTimeout(1000, () => {
                req.destroy();
                resolve(false);
            });
        });
    }

    /** 等待服务就绪 */
    private async waitForReady(
        host: string,
        port: number,
        timeoutMs: number
    ): Promise<void> {
        const start = Date.now();
        while (Date.now() - start < timeoutMs) {
            const ready = await this.checkExternal();
            if (ready) return;
            await new Promise((resolve) => setTimeout(resolve, 200));
        }
        throw new Error(`服务启动超时（${timeoutMs}ms）`);
    }

    /** 自动检测 Python 解释器 */
    private detectPython(): string {
        // 优先使用 .venv
        const venvPaths = [
            ".venv/Scripts/python.exe", // Windows
            ".venv/bin/python", // Linux/Mac
            "venv/Scripts/python.exe",
            "venv/bin/python",
        ];

        const cwd = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || "";
        for (const p of venvPaths) {
            const fullPath = path.join(cwd, p);
            // 简单检查文件是否存在
            try {
                require("fs").accessSync(fullPath);
                return fullPath;
            } catch {
                // 不存在，继续
            }
        }

        // 回退到系统 python
        return "python";
    }
}
