package com.loom.ui

import com.loom.server.LoomClient
import com.loom.settings.LoomSettings
import com.intellij.openapi.project.Project
import com.intellij.openapi.wm.ToolWindow
import com.intellij.openapi.wm.ToolWindowFactory
import com.intellij.ui.content.ContentFactory

/**
 * Chat Tool Window 工厂。
 *
 * 在 IDE 右侧创建 Agent Loom Tool Window。
 */
class ChatToolWindowFactory : ToolWindowFactory {

    override fun createToolWindowContent(project: Project, toolWindow: ToolWindow) {
        val settings = LoomSettings.getInstance()
        val client = LoomClient(settings.serverUrl)

        val panel = ChatPanel(project, client)
        val content = ContentFactory.getInstance().createContent(panel, "Chat", false)
        toolWindow.contentManager.addContent(content)

        // 自动连接
        toolWindow.show {
            client.connect()
        }
    }

    override fun shouldBeAvailable(project: Project): Boolean = true
}
