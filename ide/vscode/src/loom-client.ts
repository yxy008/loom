/* Loom WebSocket 客户端
 *
 * 封装 JSON-RPC 2.0 协议，与后端服务双向通信。
 */

import WebSocket from "ws";

export interface TaskEvent {
    method: string;
    params: any;
}

export interface ModelInfo {
    primary: {
        provider: string;
        name: string;
        model: string;
        base_url: string;
        api_key: string;
    };
    secondary: any | null;
    providers: string[];
}

export class LoomClient {
    private ws: WebSocket | null = null;
    private requestId: number = 1;
    private pendingRequests: Map<string, (result: any) => void> = new Map();

    // 事件回调
    onEvent: ((event: TaskEvent) => void) | undefined;
    onStatusChange: ((status: string) => void) | undefined;
    onModelInfo: ((info: ModelInfo) => void) | undefined;

    constructor(private serverUrl: string) {}

    /** 连接后端服务 */
    connect(): void {
        if (this.ws && this.ws.readyState === WebSocket.OPEN) {
            return;
        }

        this.ws = new WebSocket(this.serverUrl);

        this.ws.on("open", () => {
            this.onStatusChange?.("connected");
            // 连接后立即查询模型信息
            this.getModelInfo();
        });

        this.ws.on("message", (data: WebSocket.RawData) => {
            this.handleMessage(data.toString());
        });

        this.ws.on("close", () => {
            this.onStatusChange?.("disconnected");
            this.ws = null;
        });

        this.ws.on("error", (err: Error) => {
            console.error("[LoomClient] WebSocket 错误:", err.message);
            this.onStatusChange?.("error");
        });
    }

    /** 断开连接 */
    disconnect(): void {
        if (this.ws) {
            this.ws.close();
            this.ws = null;
        }
    }

    /** 提交任务 */
    async runTask(userInput: string): Promise<any> {
        return this.callMethod("task.run", { user_input: userInput });
    }

    /** 取消任务 */
    async cancelTask(): Promise<any> {
        return this.callMethod("task.cancel", {});
    }

    /** 切换 Provider */
    async switchModel(provider: string): Promise<any> {
        return this.callMethod("model.switch", { provider: provider });
    }

    /** 获取模型信息 */
    async getModelInfo(): Promise<any> {
        const result = await this.callMethod("model.info", {});
        if (result) {
            this.onModelInfo?.(result as ModelInfo);
        }
        return result;
    }

    /** 压缩上下文 */
    async compactContext(keep: number): Promise<any> {
        return this.callMethod("context.compact", { keep: keep });
    }

    /** 调用 JSON-RPC 方法 */
    private async callMethod(method: string, params: any): Promise<any> {
        if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
            throw new Error("WebSocket 未连接");
        }

        const id = String(this.requestId++);
        const message = JSON.stringify({
            jsonrpc: "2.0",
            id: id,
            method: method,
            params: params,
        });

        return new Promise((resolve, reject) => {
            this.pendingRequests.set(id, resolve);
            this.ws!.send(message);

            // 10 秒超时
            setTimeout(() => {
                if (this.pendingRequests.has(id)) {
                    this.pendingRequests.delete(id);
                    reject(new Error(`请求超时: ${method}`));
                }
            }, 10000);
        });
    }

    /** 处理收到的消息 */
    private handleMessage(raw: string): void {
        try {
            const msg = JSON.parse(raw);

            // 响应：有 id 且有 result 或 error
            if (msg.id !== undefined && (msg.result !== undefined || msg.error !== undefined)) {
                const callback = this.pendingRequests.get(String(msg.id));
                if (callback) {
                    this.pendingRequests.delete(String(msg.id));
                    if (msg.error) {
                        console.error(`[LoomClient] RPC 错误:`, msg.error);
                    } else {
                        callback(msg.result);
                    }
                }
                return;
            }

            // 通知：有 method 无 id
            if (msg.method) {
                this.onEvent?.({
                    method: msg.method,
                    params: msg.params,
                });
                return;
            }
        } catch (e) {
            console.error("[LoomClient] 消息解析失败:", e);
        }
    }
}
