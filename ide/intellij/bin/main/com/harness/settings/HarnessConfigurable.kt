package com.harness.settings

import com.intellij.ui.components.JBTextField
import com.intellij.util.ui.FormBuilder
import javax.swing.JCheckBox
import javax.swing.JComponent
import javax.swing.JPanel

/**
 * Harness 设置面板。
 *
 * 在 Settings -> Tools -> Agent Harness 中配置。
 */
class HarnessConfigurable : com.intellij.openapi.options.Configurable {
    private val hostField = JBTextField("localhost")
    private val portField = JBTextField("8765")
    private val autoStartCheckBox = JCheckBox("自动启动后端服务")
    private val pythonPathField = JBTextField()
    private val settings = HarnessSettings.getInstance()

    private var panel: JPanel? = null

    init {
        val state = settings.state
        hostField.text = state.serverHost
        portField.text = state.serverPort.toString()
        autoStartCheckBox.isSelected = state.autoStart
        pythonPathField.text = state.pythonPath
    }

    override fun getDisplayName(): String = "Agent Harness"

    override fun createComponent(): JComponent? {
        panel = FormBuilder.createFormBuilder()
            .addLabeledComponent("Host:", hostField)
            .addLabeledComponent("Port:", portField)
            .addLabeledComponent("Python Path:", pythonPathField)
            .addComponent(autoStartCheckBox)
            .addComponentFillVertically(JPanel(), 0)
            .panel
        return panel
    }

    override fun isModified(): Boolean {
        val state = settings.state
        return state.serverHost != hostField.text ||
            state.serverPort.toString() != portField.text ||
            state.autoStart != autoStartCheckBox.isSelected ||
            state.pythonPath != pythonPathField.text
    }

    override fun apply() {
        val state = settings.state
        state.serverHost = hostField.text
        state.serverPort = portField.text.toIntOrNull() ?: 8765
        state.autoStart = autoStartCheckBox.isSelected
        state.pythonPath = pythonPathField.text
    }

    override fun reset() {
        val state = settings.state
        hostField.text = state.serverHost
        portField.text = state.serverPort.toString()
        autoStartCheckBox.isSelected = state.autoStart
        pythonPathField.text = state.pythonPath
    }
}
