package com.loom.settings

import com.intellij.openapi.application.ApplicationManager
import com.intellij.openapi.components.PersistentStateComponent
import com.intellij.openapi.components.State
import com.intellij.openapi.components.Storage

/**
 * Loom 插件配置状态。
 * 持久化到 IDE 配置目录。
 */
@State(name = "LoomSettings", storages = [Storage("loom.xml")])
class LoomSettings : PersistentStateComponent<LoomSettings.State> {

    data class State(
        var serverHost: String = "localhost",
        var serverPort: Int = 8765,
        var autoStart: Boolean = false,
        var pythonPath: String = "",
        var theme: String = "auto"
    )

    private var state = State()

    override fun getState(): State = state

    override fun loadState(state: State) {
        this.state = state
    }

    val serverUrl: String
        get() = "ws://${state.serverHost}:${state.serverPort}/ws/chat"

    companion object {
        fun getInstance(): LoomSettings =
            ApplicationManager.getApplication().getService(LoomSettings::class.java)
    }
}
