"""Skills 工具测试用例。

覆盖 src/tools/skill_tool.py 与 src/tools/skill_list_tool.py 的主要功能：
- SkillTool.name / risk_level
- SkillTool.validate_args：缺 name 抛异常（基类 required 校验）
- SkillTool.execute：成功返回 skill 内容；skill 不存在返回失败；空 name 返回失败
- SkillListTool.name / risk_level
- SkillListTool.execute：返回已加载 skills 列表；空列表返回提示文本
"""

from __future__ import annotations

import pytest

from src.skills.loader import SkillsLoader
from src.tools.base import ParameterValidationError, RiskLevel
from src.tools.skill_list_tool import SkillListTool
from src.tools.skill_tool import SkillTool


# ============================================================
# SkillTool 基本属性测试
# ============================================================


def test_skill_tool_name() -> None:
    """工具名应为 skill。"""
    assert SkillTool.name == "skill"


def test_skill_tool_risk_level_is_readonly() -> None:
    """风险等级应为 READONLY。"""
    assert SkillTool.risk_level == RiskLevel.READONLY


# ============================================================
# SkillTool.validate_args 测试
# ============================================================


def test_skill_tool_validate_args_passes_with_name() -> None:
    """提供 name 应通过校验。"""
    tool = SkillTool()
    tool.validate_args({"name": "rest-api"})


def test_skill_tool_validate_args_fails_when_name_missing() -> None:
    """缺 name 应抛 ParameterValidationError（基类 required 校验）。"""
    tool = SkillTool()
    with pytest.raises(ParameterValidationError, match="name"):
        tool.validate_args({})


def test_skill_tool_validate_args_fails_when_name_none() -> None:
    """name 为 None 应抛 ParameterValidationError。"""
    tool = SkillTool()
    with pytest.raises(ParameterValidationError, match="name"):
        tool.validate_args({"name": None})


def test_skill_tool_validate_args_fails_when_name_wrong_type() -> None:
    """name 类型非 string 应抛 ParameterValidationError。"""
    tool = SkillTool()
    with pytest.raises(ParameterValidationError):
        tool.validate_args({"name": 123})


def test_skill_tool_validate_args_accepts_optional_args() -> None:
    """提供可选 args 参数应通过校验。"""
    tool = SkillTool()
    tool.validate_args({"name": "rest-api", "args": "查询参数"})


# ============================================================
# SkillTool.execute 测试
# ============================================================


def _make_loader_with_skill() -> SkillsLoader:
    """构造含一个 skill 的 SkillsLoader。"""
    loader = SkillsLoader()
    loader.load_from_dict(
        {
            "name": "rest-api",
            "description": "REST API 设计指南",
            "content": "## REST API 设计要点\n资源命名用名词",
            "tags": ["api", "rest"],
            "when_to_use": "设计 API 时",
        }
    )
    return loader


@pytest.mark.asyncio
async def test_skill_tool_execute_returns_skill_content() -> None:
    """成功调用应返回 skill 的可注入文本段。"""
    loader = _make_loader_with_skill()
    tool = SkillTool(loader=loader)

    result = await tool.execute({"name": "rest-api"})

    assert result.success is True
    assert "REST API 设计要点" in result.output
    assert result.metadata.get("skill_name") == "rest-api"
    assert result.metadata.get("skill_version") == "1.0"


@pytest.mark.asyncio
async def test_skill_tool_execute_unknown_skill_returns_failure() -> None:
    """skill 不存在时应返回 failure_result。"""
    loader = _make_loader_with_skill()
    tool = SkillTool(loader=loader)

    result = await tool.execute({"name": "unknown-skill"})

    assert result.success is False
    assert "未找到 skill" in result.error
    assert result.metadata.get("skill_name") == "unknown-skill"


@pytest.mark.asyncio
async def test_skill_tool_execute_empty_name_returns_failure() -> None:
    """空 name 应返回 failure_result（execute 内部校验）。"""
    tool = SkillTool()
    # 空字符串通过基类 validate_args，但 execute 内部拦截
    result = await tool.execute({"name": ""})

    assert result.success is False
    assert "name" in result.error


@pytest.mark.asyncio
async def test_skill_tool_execute_with_args_prepends_params() -> None:
    """提供 args 时应在内容前追加调用参数说明。"""
    loader = _make_loader_with_skill()
    tool = SkillTool(loader=loader)

    result = await tool.execute({"name": "rest-api", "args": "查询用户接口"})

    assert result.success is True
    assert "调用参数：查询用户接口" in result.output
    assert "REST API 设计要点" in result.output


@pytest.mark.asyncio
async def test_skill_tool_execute_empty_loader_returns_failure() -> None:
    """空 loader 时调用任意 skill 应返回失败并提示无 skill。"""
    tool = SkillTool()  # 默认空 loader

    result = await tool.execute({"name": "any-skill"})

    assert result.success is False
    assert "未找到 skill" in result.error


# ============================================================
# SkillListTool 基本属性测试
# ============================================================


def test_skill_list_tool_name() -> None:
    """工具名应为 skill_list。"""
    assert SkillListTool.name == "skill_list"


def test_skill_list_tool_risk_level_is_readonly() -> None:
    """风险等级应为 READONLY。"""
    assert SkillListTool.risk_level == RiskLevel.READONLY


# ============================================================
# SkillListTool.execute 测试
# ============================================================


@pytest.mark.asyncio
async def test_skill_list_tool_execute_empty_loader() -> None:
    """空 loader 时应返回提示文本。"""
    tool = SkillListTool()

    result = await tool.execute({})

    assert result.success is True
    assert "没有已加载" in result.output
    assert result.metadata.get("skill_count") == 0


@pytest.mark.asyncio
async def test_skill_list_tool_execute_lists_skills() -> None:
    """有 skills 时应返回含名称与描述的列表。"""
    loader = SkillsLoader()
    loader.load_from_dict(
        {
            "name": "rest-api",
            "description": "REST API 指南",
            "content": "内容",
            "when_to_use": "设计 API 时",
        }
    )
    loader.load_from_dict(
        {
            "name": "test-skill",
            "description": "测试技能",
            "content": "内容",
            "when_to_use": "写测试时",
        }
    )
    tool = SkillListTool(loader=loader)

    result = await tool.execute({})

    assert result.success is True
    assert result.metadata.get("skill_count") == 2
    assert "rest-api" in result.output
    assert "test-skill" in result.output
    assert "REST API 指南" in result.output
    assert "已加载 2 个 Skills" in result.output


@pytest.mark.asyncio
async def test_skill_list_tool_execute_metadata_contains_names() -> None:
    """execute 元数据应包含 skill_names 列表。"""
    loader = SkillsLoader()
    loader.load_from_dict({"name": "skill-a", "content": "a"})
    loader.load_from_dict({"name": "skill-b", "content": "b"})
    tool = SkillListTool(loader=loader)

    result = await tool.execute({})

    names = result.metadata.get("skill_names")
    assert "skill-a" in names
    assert "skill-b" in names
