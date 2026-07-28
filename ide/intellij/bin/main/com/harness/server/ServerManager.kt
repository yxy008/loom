package com.harness.server

import com.harness.settings.HarnessSettings
import com.intellij.execution.configurations.GeneralCommandLine
import com.intellij.execution.process.OSProcessHandler
import com.intellij.execution.process.ProcessAdapter
import com.intellij.execution.process.ProcessEvent
import com.intellij.notification.NotificationGroupManager
import com.intellij.notification.NotificationType
import com.intellij.openapi.project.Project
import java.io.File

/**
 * 后端服务管理器。
 *
 * 负责启动/停止 Python 后端服务（harness-server）。
 */
class ServerManager(private val project: Project) {
    private var processHandler: OSProcessHandler? = null

    val isRunning: Boolean
        get() = processHandler?.let { !it.isProcessTerminated } ?: false

    /** 启动后端服务 */
    fun start() {
        if (isRunning) {
            notify("服务已在运行中", NotificationType.INFORMATION)
            return
        }

        val settings = HarnessSettings.getInstance()
        val state = settings.state

        // 确定 Python 命令
        val pythonCmd = state.pythonPath.ifEmpty { detectPython() }
        if (pythonCmd.isEmpty()) {
            notify("未找到 Python 解释器，请配置 Python Path", NotificationType.ERROR)
            return
        }

        // 确定工作目录
        val cwd = project.basePath ?: System.getProperty("user.dir")

        // 构造命令行
        val commandLine = GeneralCommandLine(pythonCmd)
            .withParameters("-m", "src.server")
            .withParameters("--host", state.serverHost)
            .withParameters("--port", state.serverPort.toString())
            .withWorkDirectory(cwd)

        try {
            processHandler = OSProcessHandler(commandLine)

            processHandler?.addProcessListener(object : ProcessAdapter() {
                override fun onTextAvailable(event: ProcessEvent, outputType: com.intellij.openapi.util.Key<out String>) {
                    println("[harness-server] ${event.text}")
                }

                override fun processTerminated(event: ProcessEvent) {
                    println("[harness-server] 进程退出，退出码 ${event.exitCode}")
                    processHandler = null
                    notify("后端服务已停止", NotificationType.INFORMATION)
                }
            })

            processHandler?.startNotify()
            notify("后端服务已启动：${state.serverHost}:${state.serverPort}", NotificationType.INFORMATION)
        } catch (e: Exception) {
            notify("启动失败：${e.message}", NotificationType.ERROR)
        }
    }

    /** 停止后端服务 */
    fun stop() {
        processHandler?.destroyProcess()
        processHandler = null
    }

    /** 自动检测 Python 解释器 */
    private fun detectPython(): String {
        val cwd = project.basePath ?: ""
        val candidates = listOf(
            File(cwd, ".venv/Scripts/python.exe").path,
            File(cwd, ".venv/bin/python").path,
            File(cwd, "venv/Scripts/python.exe").path,
            File(cwd, "venv/bin/python").path,
            "python"
        )
        return candidates.firstOrNull { File(it).exists() } ?: "python"
    }

    /** 显示通知 */
    private fun notify(content: String, type: NotificationType) {
        NotificationGroupManager.getInstance()
            .getNotificationGroup("Agent Harness")
            .createNotification(content, type)
            .notify(project)
    }

    companion object {
        fun getInstance(project: Project): ServerManager =
            project.getService(ServerManager::class.java)
    }
}
