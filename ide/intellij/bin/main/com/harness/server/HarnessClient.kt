package com.harness.server

import com.google.gson.JsonObject
import com.google.gson.JsonParser
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.util.concurrent.TimeUnit

/**
 * Harness WebSocket 客户端。
 *
 * 基于 OkHttp 实现，与后端服务通过 JSON-RPC 2.0 通信。
 */
class HarnessClient(
    private val serverUrl: String
) {
    private val client = OkHttpClient.Builder()
        .readTimeout(0, TimeUnit.MILLISECONDS) // WebSocket 不超时
        .pingInterval(30, TimeUnit.SECONDS)
        .build()

    private var webSocket: WebSocket? = null
    private var requestId = 1
    private val pendingRequests = mutableMapOf<String, (result: JsonObject?) -> Unit>()

    // 事件回调
    var onEvent: ((method: String, params: JsonObject) -> Unit)? = null
    var onStatusChange: ((status: ConnectionStatus) -> Unit)? = null

    enum class ConnectionStatus { DISCONNECTED, CONNECTING, CONNECTED, ERROR }

    /** 连接后端服务 */
    fun connect() {
        if (webSocket != null) return

        onStatusChange?.invoke(ConnectionStatus.CONNECTING)

        val request = Request.Builder().url(serverUrl).build()
        webSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                onStatusChange?.invoke(ConnectionStatus.CONNECTED)
                // 查询模型信息
                getModelInfo()
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handleMessage(text)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                onStatusChange?.invoke(ConnectionStatus.DISCONNECTED)
                this@HarnessClient.webSocket = null
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                onStatusChange?.invoke(ConnectionStatus.ERROR)
                this@HarnessClient.webSocket = null
            }
        })
    }

    /** 断开连接 */
    fun disconnect() {
        webSocket?.close(1000, "正常关闭")
        webSocket = null
    }

    /** 提交任务 */
    fun runTask(userInput: String, callback: (result: JsonObject?) -> Unit) {
        callMethod("task.run", mapOf("user_input" to userInput), callback)
    }

    /** 取消任务 */
    fun cancelTask(callback: (result: JsonObject?) -> Unit) {
        callMethod("task.cancel", emptyMap(), callback)
    }

    /** 切换 Provider */
    fun switchModel(provider: String, callback: (result: JsonObject?) -> Unit) {
        callMethod("model.switch", mapOf("provider" to provider), callback)
    }

    /** 获取模型信息 */
    fun getModelInfo(callback: ((result: JsonObject?) -> Unit)? = null) {
        callMethod("model.info", emptyMap()) { result ->
            callback?.invoke(result)
        }
    }

    /** 压缩上下文 */
    fun compactContext(keep: Int, callback: (result: JsonObject?) -> Unit) {
        callMethod("context.compact", mapOf("keep" to keep), callback)
    }

    /** 调用 JSON-RPC 方法 */
    private fun callMethod(
        method: String,
        params: Map<String, Any?>,
        callback: (result: JsonObject?) -> Unit
    ) {
        val id = requestId++.toString()
        pendingRequests[id] = callback

        val message = JsonObject().apply {
            addProperty("jsonrpc", "2.0")
            addProperty("id", id)
            addProperty("method", method)
            val paramsObj = JsonObject()
            params.forEach { (key, value) ->
                when (value) {
                    is String -> paramsObj.addProperty(key, value)
                    is Number -> paramsObj.addProperty(key, value)
                    is Boolean -> paramsObj.addProperty(key, value)
                    null -> paramsObj.add(key, com.google.gson.JsonNull.INSTANCE)
                }
            }
            add("params", paramsObj)
        }

        webSocket?.send(message.toString())
    }

    /** 处理收到的消息 */
    private fun handleMessage(raw: String) {
        try {
            val msg = JsonParser.parseString(raw).asJsonObject

            // 响应
            if (msg.has("id") && (msg.has("result") || msg.has("error"))) {
                val id = msg.get("id").asString
                val callback = pendingRequests.remove(id)
                if (callback != null) {
                    if (msg.has("error")) {
                        val error = msg.getAsJsonObject("error")
                        println("[HarnessClient] RPC 错误: ${error}")
                    } else {
                        val result = if (msg.has("result")) msg.getAsJsonObject("result") else null
                        callback(result)
                    }
                }
                return
            }

            // 通知
            if (msg.has("method")) {
                val method = msg.get("method").asString
                val params = if (msg.has("params")) msg.getAsJsonObject("params") else JsonObject()
                onEvent?.invoke(method, params)
            }
        } catch (e: Exception) {
            println("[HarnessClient] 消息解析失败: ${e.message}")
        }
    }
}
