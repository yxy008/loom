"""ContractBuilder 测试用例。

覆盖 src/contract/builder.py：
- 启发式模式（无 ModelClient）：默认验收标准、显式参数优先、contract_id 生成
- 模型增强模式（mock ModelClient）：模型成功使用推导结果、模型失败回退默认
- build_subtask：父契约派生、继承升级策略
- _infer_verifier：关键词推断验证方式
"""

from __future__ import annotations

from typing import Any

import pytest

from src.contract.builder import ContractBuilder
from src.contract.types import (
    AcceptanceCriteria,
    Budget,
    EscalationPolicy,
    TaskContract,
)
from src.model.types import ModelRequest, ModelResponse


# ============================================================
# 启发式模式测试（无 ModelClient）
# ============================================================


def test_builder_heuristic_uses_default_criteria() -> None:
    """无模型时应用启发式默认验收标准。"""
    builder = ContractBuilder()
    contract = builder.build("帮我修复 python test_config 中的失败")

    assert contract.intent == "帮我修复 python test_config 中的失败"
    # Python 任务默认 3 条验收标准
    assert len(contract.acceptance_criteria) == 3
    verifiers = {c.verifier for c in contract.acceptance_criteria}
    # 默认标准应包含可验证的 verifier，而非全部 manual
    assert "assertion" in verifiers or "test" in verifiers


def test_builder_heuristic_explicit_scope_preserved() -> None:
    """显式传入的 scope 应被保留。"""
    builder = ContractBuilder()
    contract = builder.build("任务", scope=["src/model/", "test/"])
    assert contract.scope == ["src/model/", "test/"]


def test_builder_heuristic_empty_scope_when_not_provided() -> None:
    """未提供 scope 时应为空列表（由后续 Loop 探测填充）。"""
    builder = ContractBuilder()
    contract = builder.build("任务")
    assert contract.scope == []


def test_builder_explicit_criteria_override_default() -> None:
    """显式传入 acceptance_criteria 应优先于默认。"""
    builder = ContractBuilder()
    custom = [
        AcceptanceCriteria(description="自定义条件", verifier="test"),
    ]
    contract = builder.build("任务", acceptance_criteria=custom)
    assert len(contract.acceptance_criteria) == 1
    assert contract.acceptance_criteria[0].description == "自定义条件"


def test_builder_explicit_budget_and_escalation_preserved() -> None:
    """显式传入 Budget 与 EscalationPolicy 应被保留。"""
    builder = ContractBuilder()
    budget = Budget(max_steps=5)
    escalation = EscalationPolicy(on_no_progress="fail")
    contract = builder.build("任务", budget=budget, escalation=escalation)
    assert contract.budget.max_steps == 5
    assert contract.escalation.on_no_progress == "fail"


def test_builder_auto_generates_contract_id() -> None:
    """未提供 contract_id 时应自动生成。"""
    builder = ContractBuilder()
    contract = builder.build("任务")
    assert contract.contract_id.startswith("contract_")
    assert len(contract.contract_id) > len("contract_")


def test_builder_uses_explicit_contract_id() -> None:
    """显式传入 contract_id 应被使用。"""
    builder = ContractBuilder()
    contract = builder.build("任务", contract_id="my_id_001")
    assert contract.contract_id == "my_id_001"


def test_builder_contract_id_unique() -> None:
    """多次 build 应生成不同的 contract_id。"""
    builder = ContractBuilder()
    c1 = builder.build("任务1")
    c2 = builder.build("任务2")
    assert c1.contract_id != c2.contract_id


def test_builder_created_at_auto_filled() -> None:
    """created_at 应被自动填充为非空字符串。"""
    builder = ContractBuilder()
    contract = builder.build("任务")
    assert contract.created_at != ""


# ============================================================
# build_subtask 测试
# ============================================================


def test_build_subtask_sets_parent_contract_id() -> None:
    """子任务契约应设置 parent_contract_id。"""
    builder = ContractBuilder()
    parent = builder.build("父任务", contract_id="parent_001")
    sub = builder.build_subtask(parent, "子任务1")

    assert sub.parent_contract_id == "parent_001"
    assert sub.is_subtask is True
    assert sub.intent == "子任务1"


def test_build_subtask_inherits_escalation() -> None:
    """子任务应继承父契约的升级策略。"""
    builder = ContractBuilder()
    parent = builder.build(
        "父任务",
        contract_id="parent_001",
        escalation=EscalationPolicy(on_no_progress="fail"),
    )
    sub = builder.build_subtask(parent, "子任务1")
    assert sub.escalation.on_no_progress == "fail"


def test_build_subtask_can_override_budget() -> None:
    """子任务可单独指定更小的预算。"""
    builder = ContractBuilder()
    parent = builder.build("父任务", contract_id="parent_001")
    sub_budget = Budget(max_steps=3)
    sub = builder.build_subtask(parent, "子任务1", budget=sub_budget)
    assert sub.budget.max_steps == 3


def test_build_subtask_can_specify_scope_and_criteria() -> None:
    """子任务可指定范围与验收标准。"""
    builder = ContractBuilder()
    parent = builder.build("父任务", contract_id="parent_001")
    custom_criteria = [AcceptanceCriteria(description="子任务完成", verifier="test")]
    sub = builder.build_subtask(
        parent,
        "子任务1",
        scope=["src/model/"],
        acceptance_criteria=custom_criteria,
    )
    assert sub.scope == ["src/model/"]
    assert len(sub.acceptance_criteria) == 1


# ============================================================
# 模型增强模式测试（mock ModelClient）
# ============================================================


class _MockModelClient:
    """Mock ModelClient，按预设返回 ModelResponse。"""

    def __init__(self, response: ModelResponse) -> None:
        self._response = response
        self.last_request: ModelRequest | None = None

    async def request(self, req: ModelRequest) -> ModelResponse:
        self.last_request = req
        return self._response


def test_builder_model_mode_uses_derived_intent_and_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型成功时应使用推导的 intent 与 scope。"""
    derived_response = ModelResponse(
        content={
            "intent": "修复 test_config 中的导入错误",
            "scope": ["src/config/settings.py", "test/test_config.py"],
            "criteria": ["test_config 全部测试通过", "pyright 无新增错误"],
        },
        is_valid=True,
    )
    mock_client = _MockModelClient(derived_response)
    builder = ContractBuilder(model_client=mock_client)  # type: ignore[arg-type]

    contract = builder.build("帮我修复 test_config 中的失败")

    assert contract.intent == "修复 test_config 中的导入错误"
    assert contract.scope == ["src/config/settings.py", "test/test_config.py"]


def test_builder_model_mode_infers_verifier_from_criteria(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型推导的验收标准描述应被代码推断 verifier（不交给模型）。"""
    derived_response = ModelResponse(
        content={
            "intent": "任务",
            "scope": [],
            "criteria": [
                "所有单元测试通过",  # 含"测试" -> test
                "pyright 静态检查无错误",  # 含"静态检查" -> lint
                "功能按预期工作",  # 默认 -> assertion
            ],
        },
        is_valid=True,
    )
    mock_client = _MockModelClient(derived_response)
    builder = ContractBuilder(model_client=mock_client)  # type: ignore[arg-type]

    contract = builder.build("任务")
    verifiers = [c.verifier for c in contract.acceptance_criteria]
    assert verifiers == ["test", "lint", "assertion"]


def test_builder_model_mode_falls_back_on_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型返回 is_valid=False 时应回退到默认验收标准。"""
    invalid_response = ModelResponse(
        content=None, is_valid=False, error="model failed"
    )
    mock_client = _MockModelClient(invalid_response)
    builder = ContractBuilder(model_client=mock_client)  # type: ignore[arg-type]

    contract = builder.build("用 python 实现一个任务")
    # 应回退到默认 3 条验收标准
    assert len(contract.acceptance_criteria) == 3
    # intent 应保留原始 user_input
    assert contract.intent == "用 python 实现一个任务"


def test_builder_model_mode_falls_back_on_non_dict_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型返回非 dict 内容时应回退到默认。"""
    invalid_response = ModelResponse(content="一段文本", is_valid=True)
    mock_client = _MockModelClient(invalid_response)
    builder = ContractBuilder(model_client=mock_client)  # type: ignore[arg-type]

    contract = builder.build("用 python 实现一个任务")
    assert len(contract.acceptance_criteria) == 3


def test_builder_model_mode_falls_back_on_missing_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型返回缺 intent 字段时应回退到默认。"""
    invalid_response = ModelResponse(
        content={"scope": [], "criteria": []},  # 缺 intent
        is_valid=True,
    )
    mock_client = _MockModelClient(invalid_response)
    builder = ContractBuilder(model_client=mock_client)  # type: ignore[arg-type]

    contract = builder.build("用 python 实现原始任务描述")
    assert contract.intent == "用 python 实现原始任务描述"
    assert len(contract.acceptance_criteria) == 3


def test_builder_model_mode_empty_criteria_uses_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型返回空 criteria 列表时应回退到默认验收标准。"""
    derived_response = ModelResponse(
        content={
            "intent": "精炼意图",
            "scope": ["src/"],
            "criteria": [],  # 空列表
        },
        is_valid=True,
    )
    mock_client = _MockModelClient(derived_response)
    builder = ContractBuilder(model_client=mock_client)  # type: ignore[arg-type]

    contract = builder.build("用 python 实现一个任务")
    # intent 与 scope 用模型推导
    assert contract.intent == "精炼意图"
    assert contract.scope == ["src/"]
    # 但验收标准回退到默认
    assert len(contract.acceptance_criteria) == 3


def test_builder_explicit_criteria_overrides_model_derivation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """显式传入 acceptance_criteria 应优先于模型推导。"""
    derived_response = ModelResponse(
        content={
            "intent": "模型意图",
            "scope": [],
            "criteria": ["模型推导的条件"],
        },
        is_valid=True,
    )
    mock_client = _MockModelClient(derived_response)
    builder = ContractBuilder(model_client=mock_client)  # type: ignore[arg-type]

    custom = [AcceptanceCriteria(description="显式条件", verifier="test")]
    contract = builder.build("任务", acceptance_criteria=custom)

    # 应使用显式条件，不调用模型
    assert len(contract.acceptance_criteria) == 1
    assert contract.acceptance_criteria[0].description == "显式条件"
    assert mock_client.last_request is None


# ============================================================
# _infer_verifier 测试
# ============================================================


def test_infer_verifier_test_keyword() -> None:
    """描述含"测试"或"test"应推断为 test。"""
    assert ContractBuilder._infer_verifier("所有单元测试通过") == "test"
    assert ContractBuilder._infer_verifier("run all tests") == "test"
    assert ContractBuilder._infer_verifier("TEST case passes") == "test"


def test_infer_verifier_lint_keyword() -> None:
    """描述含"lint"或"静态检查"应推断为 lint。"""
    assert ContractBuilder._infer_verifier("pylint 静态检查无错误") == "lint"
    assert ContractBuilder._infer_verifier("lint passes") == "lint"
    assert ContractBuilder._infer_verifier("类型检查通过") == "lint"


def test_infer_verifier_default_assertion() -> None:
    """无匹配关键词时应默认 assertion。"""
    assert ContractBuilder._infer_verifier("功能按预期工作") == "assertion"
    assert ContractBuilder._infer_verifier("代码已提交") == "assertion"
