package com.harness

import com.intellij.openapi.project.Project
import com.intellij.openapi.wm.ToolWindowManager

/**
 * Harness 插件入口：管理服务连接与 Tool Window。
 */
object HarnessPlugin {
    const val TOOL_WINDOW_ID = "Agent Harness"

    /**
     * 打开 Chat Tool Window。
     */
    fun openChat(project: Project) {
        val toolWindow = ToolWindowManager.getInstance(project).getToolWindow(TOOL_WINDOW_ID)
        toolWindow?.show()
    }
}
