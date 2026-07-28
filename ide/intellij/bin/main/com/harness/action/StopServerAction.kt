package com.harness.action

import com.harness.server.ServerManager
import com.intellij.openapi.actionSystem.AnAction
import com.intellij.openapi.actionSystem.AnActionEvent

/**
 * 停止后端服务命令。
 */
class StopServerAction : AnAction() {
    override fun actionPerformed(e: AnActionEvent) {
        val project = e.project ?: return
        val manager = ServerManager.getInstance(project)
        manager.stop()
    }
}
