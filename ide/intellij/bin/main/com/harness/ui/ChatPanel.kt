package com.harness.ui

import com.harness.server.HarnessClient
import com.intellij.openapi.project.Project
import com.intellij.ui.JBColor
import com.intellij.ui.components.JBScrollPane
import java.awt.BorderLayout
import java.awt.FlowLayout
import java.awt.event.ActionEvent
import java.awt.event.KeyEvent
import javax.swing.*

/**
 * Chat Tool Window 面板。
 *
 * 提供侧边栏 Chat 界面，通过 WebSocket 连接后端服务。
 */
class ChatPanel(
    private val project: Project,
    private val client: HarnessClient
) : JPanel(BorderLayout()) {

    private val messagesArea = JTextArea().apply {
        isEditable = false
        lineWrap = true
        wrapStyleWord = true
        font = font.deriveFont(13f)
    }

    private val inputField = JTextArea(3, 30).apply {
        font = font.deriveFont(13f)
    }

    private val btnSend = JButton("发送")
    private val btnCancel = JButton("取消").apply { isEnabled = false }
    private val btnCompact = JButton("压缩")
    private val btnModel = JButton("模型")

    private val statusLabel = JLabel("未连接").apply {
        foreground = JBColor.RED
    }

    private val modelLabel = JLabel("")

    init {
        buildUi()
        bindEvents()
        registerCallbacks()
    }

    private fun buildUi() {
        // 顶部状态栏
        val topPanel = JPanel(FlowLayout(FlowLayout.LEFT)).apply {
            add(statusLabel)
            add(Box.createHorizontalStrut(10))
            add(modelLabel)
        }
        add(topPanel, BorderLayout.NORTH)

        // 消息列表
        val scrollPane = JBScrollPane(messagesArea)
        add(scrollPane, BorderLayout.CENTER)

        // 底部输入区
        val bottomPanel = JPanel(BorderLayout()).apply {
            add(JBScrollPane(inputField), BorderLayout.CENTER)
            val buttonPanel = JPanel(FlowLayout(FlowLayout.LEFT)).apply {
                add(btnSend)
                add(btnCancel)
                add(btnCompact)
                add(btnModel)
            }
            add(buttonPanel, BorderLayout.SOUTH)
        }
        add(bottomPanel, BorderLayout.SOUTH)
    }

    private fun bindEvents() {
        // 发送
        btnSend.addActionListener { sendTask() }

        // 回车提交（Shift+Enter 换行）
        inputField.addKeyListener(object : KeyAdapter() {
            override fun keyPressed(e: KeyEvent) {
                if (e.keyCode == KeyEvent.VK_ENTER && !e.isShiftDown) {
                    e.consume()
                    sendTask()
                }
            }
        })

        // 取消
        btnCancel.addActionListener {
            client.cancelTask { _ ->
                SwingUtilities.invokeLater {
                    resetTaskState()
                    appendMessage("系统", "任务已取消")
                }
            }
        }

        // 压缩
        btnCompact.addActionListener {
            client.compactContext(10) { result ->
                SwingUtilities.invokeLater {
                    val removed = result?.get("removed")?.asInt ?: 0
                    appendMessage("系统", "上下文已压缩，移除 $removed 条旧事件")
                }
            }
        }

        // 模型信息
        btnModel.addActionListener {
            client.getModelInfo { result ->
                SwingUtilities.invokeLater {
                    if (result != null) {
                        val primary = result.getAsJsonObject("primary")
                        val provider = primary?.get("provider")?.asString ?: ""
                        val model = primary?.get("model")?.asString ?: ""
                        modelLabel.text = "$provider/$model"
                    }
                }
            }
        }
    }

    private fun registerCallbacks() {
        client.onStatusChange = { status ->
            SwingUtilities.invokeLater {
                when (status) {
                    HarnessClient.ConnectionStatus.CONNECTED -> {
                        statusLabel.text = "已连接"
                        statusLabel.foreground = JBColor(0x4ec9b0, 0x4ec9b0)
                    }
                    HarnessClient.ConnectionStatus.CONNECTING -> {
                        statusLabel.text = "连接中"
                        statusLabel.foreground = JBColor.YELLOW
                    }
                    HarnessClient.ConnectionStatus.DISCONNECTED -> {
                        statusLabel.text = "未连接"
                        statusLabel.foreground = JBColor.RED
                    }
                    HarnessClient.ConnectionStatus.ERROR -> {
                        statusLabel.text = "连接错误"
                        statusLabel.foreground = JBColor.RED
                    }
                }
            }
        }

        client.onEvent = { method, params ->
            SwingUtilities.invokeLater {
                when (method) {
                    "task.started" -> {
                        val runId = params.get("run_id")?.asString ?: ""
                        appendMessage("系统", "任务开始 [$runId]")
                        btnSend.isEnabled = false
                        btnCancel.isEnabled = true
                    }
                    "task.progress" -> {
                        val step = params.get("step")?.asInt ?: 0
                        val action = params.get("action")?.asString ?: ""
                        val tool = params.get("tool")?.asString ?: ""
                        appendMessage("进度", "[步骤 $step] $action${if (tool.isNotEmpty()) " -> $tool" else ""}")
                    }
                    "task.observation" -> {
                        val tool = params.get("tool")?.asString ?: ""
                        val success = params.get("success")?.asBoolean ?: false
                        val output = params.get("output")?.asString ?: ""
                        val shortOutput = if (output.length > 200) output.substring(0, 200) else output
                        appendMessage("观察", "[$tool] ${if (success) "成功" else "失败"}: $shortOutput")
                    }
                    "task.completed" -> {
                        appendMessage("系统", "任务完成")
                        resetTaskState()
                    }
                    "task.failed" -> {
                        val reason = params.get("reason")?.asString ?: ""
                        appendMessage("错误", "任务失败: $reason")
                        resetTaskState()
                    }
                    "task.cancelled" -> {
                        appendMessage("系统", "任务已取消")
                        resetTaskState()
                    }
                }
            }
        }
    }

    private fun sendTask() {
        val input = inputField.text.trim()
        if (input.isEmpty()) return

        appendMessage("用户", input)
        inputField.text = ""

        client.runTask(input) { _ -> }
    }

    private fun resetTaskState() {
        btnSend.isEnabled = true
        btnCancel.isEnabled = false
    }

    private fun appendMessage(role: String, content: String) {
        messagesArea.append("[$role] $content\n\n")
        // 自动滚动到底部
        SwingUtilities.invokeLater {
            val scrollPane = messagesArea.parent.parent as JBScrollPane
            val bar = scrollPane.verticalScrollBar
            bar.value = bar.maximum
        }
    }
}
