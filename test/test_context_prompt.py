"""PromptBuilder 测试用例。

覆盖 src/context/prompt.py：
- 默认角色描述被使用
- 自定义角色被保留
- 行为指令按追加顺序输出
- 工具定义被渲染为模型可读文本
- 记忆简报：stable_rules + candidate_memory 分别渲染
- 缺省部分优雅降级（无指令 / 无工具 / 无记忆 / 无任务上下文）
- 链式调用返回 self
- 组装顺序固定：角色 -> 指令 -> 工具 -> 记忆 -> 任务上下文
"""

from __future__ import annotations

from src.context.prompt import PromptBuilder


# ============================================================
# 角色描述测试
# ============================================================


def test_prompt_builder_uses_default_role() -> None:
    """未指定 role 时应使用 DEFAULT_ROLE。"""
    builder = PromptBuilder()
    prompt = builder.build()
    assert "# 角色" in prompt
    assert PromptBuilder.DEFAULT_ROLE in prompt


def test_prompt_builder_uses_custom_role() -> None:
    """指定 role 时应使用自定义角色描述。"""
    custom_role = "你是测试 Agent，只负责单元测试。"
    builder = PromptBuilder(role=custom_role)
    prompt = builder.build()
    assert custom_role in prompt
    assert PromptBuilder.DEFAULT_ROLE not in prompt


# ============================================================
# 行为指令测试
# ============================================================


def test_prompt_builder_adds_instructions_in_order() -> None:
    """多条指令应按追加顺序输出。"""
    builder = PromptBuilder().add_instruction("先做静态检查").add_instruction("再做单元测试")
    prompt = builder.build()
    assert "# 行为指令" in prompt
    # 顺序：先做静态检查 在 再做单元测试 之前
    assert prompt.index("先做静态检查") < prompt.index("再做单元测试")


def test_prompt_builder_ignores_empty_instruction() -> None:
    """空字符串指令应被忽略，不输出空标题。"""
    builder = PromptBuilder().add_instruction("")
    prompt = builder.build()
    assert "# 行为指令" not in prompt


def test_prompt_builder_without_instructions_omits_section() -> None:
    """未添加指令时不应输出 # 行为指令 段落。"""
    builder = PromptBuilder()
    prompt = builder.build()
    assert "# 行为指令" not in prompt


# ============================================================
# 工具定义测试
# ============================================================


def test_prompt_builder_renders_tool_with_parameters() -> None:
    """工具定义应渲染为含名称、描述、参数的文本块。"""
    builder = PromptBuilder().add_tool(
        name="read_file",
        description="读取文件内容",
        parameters={"path": "str", "encoding": "str"},
    )
    prompt = builder.build()
    assert "# 可用工具" in prompt
    assert "## read_file" in prompt
    assert "读取文件内容" in prompt
    assert "参数:" in prompt
    assert "path: str" in prompt
    assert "encoding: str" in prompt


def test_prompt_builder_renders_tool_without_parameters() -> None:
    """无参数工具不应输出参数段落。"""
    builder = PromptBuilder().add_tool(
        name="list_files",
        description="列出当前目录文件",
        parameters={},
    )
    prompt = builder.build()
    assert "## list_files" in prompt
    assert "列出当前目录文件" in prompt
    assert "参数:" not in prompt


def test_prompt_builder_renders_multiple_tools() -> None:
    """多个工具应按追加顺序输出。"""
    builder = (
        PromptBuilder()
        .add_tool(name="tool_a", description="工具A", parameters={})
        .add_tool(name="tool_b", description="工具B", parameters={})
    )
    prompt = builder.build()
    assert "## tool_a" in prompt
    assert "## tool_b" in prompt
    assert prompt.index("tool_a") < prompt.index("tool_b")


def test_prompt_builder_without_tools_omits_section() -> None:
    """未添加工具时不应输出 # 可用工具 段落。"""
    builder = PromptBuilder()
    prompt = builder.build()
    assert "# 可用工具" not in prompt


# ============================================================
# 记忆简报测试
# ============================================================


def test_prompt_builder_renders_stable_rules() -> None:
    """stable_rules 应渲染为"必须遵守的长期规则"段落。"""
    builder = PromptBuilder().set_memory_brief(
        stable_rules=["远距离大项单独占一整天", "下午14:00-16:00 午休"]
    )
    prompt = builder.build()
    assert "# 记忆简报" in prompt
    assert "必须遵守的长期规则" in prompt
    assert "远距离大项单独占一整天" in prompt
    assert "下午14:00-16:00 午休" in prompt


def test_prompt_builder_renders_candidate_memory() -> None:
    """candidate_memory 应渲染为"可参考的过往经验"段落，使用 summary 字段。"""
    builder = PromptBuilder().set_memory_brief(
        candidate_memory=[
            {"summary": "上次路线检查失败因跨区移动", "session_id": "s_001"},
            {"summary": "用户偏好上午排重要景点", "session_id": "s_002"},
        ]
    )
    prompt = builder.build()
    assert "# 记忆简报" in prompt
    assert "可参考的过往经验" in prompt
    assert "上次路线检查失败因跨区移动" in prompt
    assert "用户偏好上午排重要景点" in prompt


def test_prompt_builder_omits_memory_section_when_empty() -> None:
    """未设置记忆简报时不应输出 # 记忆简报 段落。"""
    builder = PromptBuilder()
    prompt = builder.build()
    assert "# 记忆简报" not in prompt


def test_prompt_builder_omits_stable_rules_when_only_candidate() -> None:
    """只有 candidate_memory 时不应输出"必须遵守的长期规则"子段。"""
    builder = PromptBuilder().set_memory_brief(
        candidate_memory=[{"summary": "某次经验"}]
    )
    prompt = builder.build()
    assert "可参考的过往经验" in prompt
    assert "必须遵守的长期规则" not in prompt


# ============================================================
# 任务上下文测试
# ============================================================


def test_prompt_builder_renders_task_context() -> None:
    """任务上下文应渲染为 key: value 列表。"""
    builder = PromptBuilder().set_task_context(
        {"goal": "修测试", "completed_steps": 3, "remaining": 2}
    )
    prompt = builder.build()
    assert "# 任务上下文" in prompt
    assert "goal: 修测试" in prompt
    assert "completed_steps: 3" in prompt
    assert "remaining: 2" in prompt


def test_prompt_builder_omits_task_context_when_empty() -> None:
    """未设置任务上下文时不应输出 # 任务上下文 段落。"""
    builder = PromptBuilder()
    prompt = builder.build()
    assert "# 任务上下文" not in prompt


# ============================================================
# 组装顺序与链式调用测试
# ============================================================


def test_prompt_builder_section_order_is_stable() -> None:
    """组装顺序应固定：角色 -> 指令 -> 工具 -> 记忆 -> 任务上下文。"""
    builder = (
        PromptBuilder(role="测试 Agent")
        .add_instruction("遵守 TDD")
        .add_tool(name="t", description="d", parameters={})
        .set_memory_brief(stable_rules=["规则1"])
        .set_task_context({"goal": "g"})
    )
    prompt = builder.build()
    role_pos = prompt.index("# 角色")
    instruction_pos = prompt.index("# 行为指令")
    tool_pos = prompt.index("# 可用工具")
    memory_pos = prompt.index("# 记忆简报")
    context_pos = prompt.index("# 任务上下文")
    assert role_pos < instruction_pos < tool_pos < memory_pos < context_pos


def test_prompt_builder_methods_return_self() -> None:
    """所有添加方法应返回 self 以支持链式调用。"""
    builder = PromptBuilder()
    assert builder.add_instruction("x") is builder
    assert builder.add_tool(name="t", description="d", parameters={}) is builder
    assert builder.set_memory_brief(stable_rules=["x"]) is builder
    assert builder.set_task_context({"k": "v"}) is builder


def test_prompt_builder_full_prompt_is_non_empty() -> None:
    """完整组装后的提示应是非空字符串。"""
    builder = (
        PromptBuilder()
        .add_instruction("规则1")
        .add_tool(name="t", description="d", parameters={"p": "str"})
        .set_memory_brief(stable_rules=["r1"], candidate_memory=[{"summary": "m1"}])
        .set_task_context({"goal": "g"})
    )
    prompt = builder.build()
    assert isinstance(prompt, str)
    assert len(prompt) > 0
