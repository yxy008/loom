package com.harness.ui

import com.harness.server.HarnessClient
import com.harness.settings.HarnessSettings
import com.intellij.openapi.project.Project
import com.intellij.openapi.wm.ToolWindow
import com.intellij.openapi.wm.ToolWindowFactory
import com.intellij.ui.content.ContentFactory

/**
 * Chat Tool Window 工厂。
 *
 * 在 IDE 右侧创建 Agent Harness Tool Window。
 */
class ChatToolWindowFactory : ToolWindowFactory {

    override fun createToolWindowContent(project: Project, toolWindow: ToolWindow) {
        val settings = HarnessSettings.getInstance()
        val client = HarnessClient(settings.serverUrl)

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
