package com.loom.action

import com.loom.server.ServerManager
import com.intellij.openapi.actionSystem.AnAction
import com.intellij.openapi.actionSystem.AnActionEvent

/**
 * 启动后端服务命令。
 */
class StartServerAction : AnAction() {
    override fun actionPerformed(e: AnActionEvent) {
        val project = e.project ?: return
        val manager = ServerManager.getInstance(project)
        manager.start()
    }
}
