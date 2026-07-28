"""契约生成器：从用户输入推导任务契约。

对应 spec Scenario "任务从契约开始"：
用户提交一个编码任务后，系统先生成任务契约（目标、验收标准、预算），再启动 Agent Loop。

设计依据：
- 抽取靠模型，治理靠代码：意图与验收标准的具体描述可由模型推导，
  但验收标准的 verifier 类型、预算上限等治理约束由代码决定
- 完成由证据决定：默认验收标准尽量采用可验证的 verifier（test/lint/assertion），
  避免 manual，防止"模型自述完成"绕过验收
- 不依赖模型也能工作：无 ModelClient 时使用启发式规则生成默认契约，
  保证测试与离线场景可用
"""

from __future__ import annotations

import uuid
from typing import Any

from src.contract.types import (
    AcceptanceCriteria,
    Budget,
    EscalationPolicy,
    TaskContract,
)
from src.model.client import ModelClient
from src.model.types import ModelRequest, ModelResponse


class ContractBuilder:
    """契约生成器。

    支持两种模式：
    1. 启发式模式（无 ModelClient）：用规则生成默认验收标准，保证可独立测试
    2. 模型增强模式（有 ModelClient）：调用模型推导更具体的意图与验收标准

    两种模式下，验收标准的 verifier 类型始终由代码决定（不交给模型），
    避免"模型自述完成"绕过验收（对应 T4 独立控制）。
    """

    # 启发式默认验收标准：优先选择可验证的 verifier
    DEFAULT_CRITERIA: list[AcceptanceCriteria] = [
        AcceptanceCriteria(
            description="任务描述的目标行为已实现",
            verifier="assertion",
        ),
        AcceptanceCriteria(
            description="现有单元测试全部通过，未引入回归",
            verifier="test",
        ),
        AcceptanceCriteria(
            description="代码通过 lint 静态检查",
            verifier="lint",
        ),
    ]

    # 非Python任务（如纯前端HTML/JS/CSS游戏）的默认验收标准：
    # test/lint 标准对非Python任务永远不通过（会跑pytest/pyright检查loom自身），
    # 因此替换为更通用的 assertion 标准，由 AssertionChecker 的 file_has_real_logic
    # 检测代码文件是否含实际实现（非桩代码）。
    NON_PYTHON_CRITERIA: list[AcceptanceCriteria] = [
        AcceptanceCriteria(
            description="index.html 文件已创建且包含实际HTML结构",
            verifier="assertion",
        ),
        AcceptanceCriteria(
            description="代码文件含实际实现逻辑（非桩代码，非console.log占位）",
            verifier="assertion",
        ),
        AcceptanceCriteria(
            description="至少有一个 .js 文件包含事件处理或DOM操作等交互逻辑",
            verifier="assertion",
        ),
        AcceptanceCriteria(
            description="生成的代码无占位符、TODO或\u201c后续实现\u201d等不完整标记",
            verifier="assertion",
        ),
        AcceptanceCriteria(
            description="任务核心功能有对应的实现代码（如游戏需含循环/交互/胜负判定）",
            verifier="assertion",
        ),
        AcceptanceCriteria(
            description="Web项目包含可运行的入口（HTML引用了CSS和JS文件）",
            verifier="assertion",
        ),
    ]

    # 判断为Python任务的关键词
    _PYTHON_KEYWORDS: tuple[str, ...] = (
        "python", "pytest", "pyright", "pip", ".py",
        "django", "flask", "fastapi", "pandas", "numpy",
    )

    # 模型推导验收标准时使用的 schema
    _DERIVATION_SCHEMA: dict[str, Any] = {
        "intent": "str",
        "scope": ["str"],
        "criteria": ["str"],
    }

    def __init__(self, model_client: ModelClient | None = None) -> None:
        """初始化契约生成器。

        Args:
            model_client: 可选的模型客户端。提供时启用模型增强模式，
                缺省时使用启发式规则。
        """
        self._model_client = model_client

    def build(
        self,
        user_input: str,
        *,
        scope: list[str] | None = None,
        acceptance_criteria: list[AcceptanceCriteria] | None = None,
        budget: Budget | None = None,
        escalation: EscalationPolicy | None = None,
        parent_contract_id: str | None = None,
        contract_id: str | None = None,
    ) -> TaskContract:
        """从用户输入构建任务契约（同步版本）。

        优先级：
        - 显式传入的 acceptance_criteria > 模型推导 > 启发式默认
        - 显式传入的 scope > 模型推导 > 空列表
        - intent 始终基于 user_input，模型可改写更精炼描述

        注意：在异步事件循环中调用本方法会触发
        "asyncio.run() cannot be called from a running event loop"。
        异步上下文请使用 build_async。

        Args:
            user_input: 用户原始任务描述。
            scope: 任务范围（涉及的文件、模块、边界）。None 时由模型推导或留空。
            acceptance_criteria: 显式验收标准。None 时由模型推导或使用默认。
            budget: 预算。None 时使用默认 Budget。
            escalation: 升级策略。None 时使用默认 EscalationPolicy。
            parent_contract_id: 父契约 ID，子任务场景下设置。
            contract_id: 契约 ID。None 时自动生成 uuid。

        Returns:
            TaskContract 实例。
        """
        intent = user_input
        final_scope = list(scope) if scope is not None else []
        final_criteria: list[AcceptanceCriteria]

        if acceptance_criteria is not None:
            # 显式传入优先级最高
            final_criteria = list(acceptance_criteria)
        else:
            # 尝试模型推导，失败回退到启发式默认
            derived = self._derive_from_model(user_input)
            if derived is not None:
                intent = derived["intent"]
                if scope is None and derived["scope"]:
                    final_scope = list(derived["scope"])
                final_criteria = self._build_criteria_from_derived(
                    derived["criteria"], user_input
                )
            else:
                final_criteria = self._select_default_criteria(user_input)

        return TaskContract(
            contract_id=contract_id or self._generate_contract_id(),
            intent=intent,
            scope=final_scope,
            acceptance_criteria=final_criteria,
            budget=budget if budget is not None else Budget(),
            escalation=escalation if escalation is not None else EscalationPolicy(),
            parent_contract_id=parent_contract_id,
        )

    async def build_async(
        self,
        user_input: str,
        *,
        scope: list[str] | None = None,
        acceptance_criteria: list[AcceptanceCriteria] | None = None,
        budget: Budget | None = None,
        escalation: EscalationPolicy | None = None,
        parent_contract_id: str | None = None,
        contract_id: str | None = None,
    ) -> TaskContract:
        """从用户输入构建任务契约（异步版本，支持模型增强推导）。

        优先级：
        - 显式传入的 acceptance_criteria > 模型推导 > 启发式默认
        - 显式传入的 scope > 模型推导 > 空列表
        - intent 始终基于 user_input，模型可改写更精炼描述

        在异步事件循环中安全调用模型，不会触发
        "asyncio.run() cannot be called from a running event loop"。

        Args:
            user_input: 用户原始任务描述。
            scope: 任务范围（涉及的文件、模块、边界）。None 时由模型推导或留空。
            acceptance_criteria: 显式验收标准。None 时由模型推导或使用默认。
            budget: 预算。None 时使用默认 Budget。
            escalation: 升级策略。None 时使用默认 EscalationPolicy。
            parent_contract_id: 父契约 ID，子任务场景下设置。
            contract_id: 契约 ID。None 时自动生成 uuid。

        Returns:
            TaskContract 实例。
        """
        intent = user_input
        final_scope = list(scope) if scope is not None else []
        final_criteria: list[AcceptanceCriteria]

        if acceptance_criteria is not None:
            # 显式传入优先级最高
            final_criteria = list(acceptance_criteria)
        else:
            # 尝试模型推导，失败回退到启发式默认
            derived = await self._derive_from_model_async(user_input)
            if derived is not None:
                intent = derived["intent"]
                if scope is None and derived["scope"]:
                    final_scope = list(derived["scope"])
                final_criteria = self._build_criteria_from_derived(
                    derived["criteria"], user_input
                )
            else:
                final_criteria = self._select_default_criteria(user_input)

        return TaskContract(
            contract_id=contract_id or self._generate_contract_id(),
            intent=intent,
            scope=final_scope,
            acceptance_criteria=final_criteria,
            budget=budget if budget is not None else Budget(),
            escalation=escalation if escalation is not None else EscalationPolicy(),
            parent_contract_id=parent_contract_id,
        )

    def build_subtask(
        self,
        parent: TaskContract,
        sub_intent: str,
        *,
        scope: list[str] | None = None,
        acceptance_criteria: list[AcceptanceCriteria] | None = None,
        budget: Budget | None = None,
    ) -> TaskContract:
        """从父契约派生子任务契约。

        子任务默认继承父契约的升级策略，预算可单独指定（通常更小）。

        Args:
            parent: 父契约。
            sub_intent: 子任务意图。
            scope: 子任务范围。
            acceptance_criteria: 子任务验收标准。None 时使用默认。
            budget: 子任务预算。None 时使用默认。

        Returns:
            子任务 TaskContract 实例。
        """
        return self.build(
            sub_intent,
            scope=scope,
            acceptance_criteria=acceptance_criteria,
            budget=budget,
            escalation=parent.escalation,
            parent_contract_id=parent.contract_id,
        )

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _generate_contract_id(self) -> str:
        """生成契约 ID。"""
        return f"contract_{uuid.uuid4().hex[:12]}"

    def _select_default_criteria(self, user_input: str) -> list[AcceptanceCriteria]:
        """根据用户输入判断任务类型，选择合适的默认验收标准。

        Python任务（含python/pytest/pyright等关键词）使用 DEFAULT_CRITERIA，
        含 test/lint 标准；非Python任务（如纯前端HTML/JS/CSS游戏）使用
        NON_PYTHON_CRITERIA，仅含 assertion 标准，避免test/lint对非Python
        任务永远不通过（会跑pytest/pyright检查loom自身代码）。

        Args:
            user_input: 用户原始任务描述。

        Returns:
            适合任务类型的默认验收标准列表。
        """
        text = user_input.lower()
        is_python = any(kw in text for kw in self._PYTHON_KEYWORDS)
        if is_python:
            return list(self.DEFAULT_CRITERIA)
        return list(self.NON_PYTHON_CRITERIA)

    def _derive_from_model(self, user_input: str) -> dict[str, Any] | None:
        """调用模型推导意图、范围与验收标准描述（同步版本，已弃用）。

        保留用于向后兼容，但会在异步事件循环中失败。
        新代码请使用 _derive_from_model_async。

        失败时返回 None，由调用方回退到启发式默认。
        模型只负责生成描述，不负责决定 verifier 类型（T4）。

        Args:
            user_input: 用户原始任务描述。

        Returns:
            含 intent / scope / criteria 的 dict，失败时返回 None。
        """
        if self._model_client is None:
            return None

        request = ModelRequest(
            input=user_input,
            instructions=[
                "从用户任务描述中推导：1) 精炼的意图描述；2) 涉及的范围（文件、模块）；"
                "3) 可验证的验收标准描述列表（不含验证方式）。",
                "验收标准必须是可独立验证的客观条件，不要写主观判断。",
                "验收标准要具体到文件级别，例如'index.html 文件已创建且包含 <canvas> 元素'，"
                "而不是'游戏界面已实现'这种模糊描述。",
                "对于前端任务，验收标准应包含：必需的文件列表、核心功能点（如点击交互、动画效果）、"
                "可运行的入口文件（如 index.html）。",
                "scope 与 criteria 可以为空列表。",
            ],
            output_schema=self._DERIVATION_SCHEMA,
        )

        response: ModelResponse = _run_async(self._model_client.request(request))
        if not response.is_valid or not isinstance(response.content, dict):
            return None

        intent = response.content.get("intent")
        scope_raw = response.content.get("scope", [])
        criteria_raw = response.content.get("criteria", [])

        if not isinstance(intent, str) or not intent:
            return None
        if not isinstance(scope_raw, list):
            scope_raw = []
        if not isinstance(criteria_raw, list):
            criteria_raw = []

        return {
            "intent": intent,
            "scope": [str(item) for item in scope_raw],
            "criteria": [str(item) for item in criteria_raw],
        }

    async def _derive_from_model_async(
        self, user_input: str
    ) -> dict[str, Any] | None:
        """调用模型推导意图、范围与验收标准描述（异步版本）。

        在异步事件循环中安全调用模型，不会触发
        "asyncio.run() cannot be called from a running event loop"。

        失败时返回 None，由调用方回退到启发式默认。
        模型只负责生成描述，不负责决定 verifier 类型（T4）。

        Args:
            user_input: 用户原始任务描述。

        Returns:
            含 intent / scope / criteria 的 dict，失败时返回 None。
        """
        if self._model_client is None:
            return None

        request = ModelRequest(
            input=user_input,
            instructions=[
                "从用户任务描述中推导：1) 精炼的意图描述；2) 涉及的范围（文件、模块）；"
                "3) 可验证的验收标准描述列表（不含验证方式）。",
                "验收标准必须是可独立验证的客观条件，不要写主观判断。",
                "验收标准要具体到文件级别，例如'index.html 文件已创建且包含 <canvas> 元素'，"
                "而不是'游戏界面已实现'这种模糊描述。",
                "对于前端任务，验收标准应包含：必需的文件列表、核心功能点（如点击交互、动画效果）、"
                "可运行的入口文件（如 index.html）。",
                "scope 与 criteria 可以为空列表。",
            ],
            output_schema=self._DERIVATION_SCHEMA,
        )

        # 异步调用模型，正确 await 协程
        response: ModelResponse = await self._model_client.request(request)
        if not response.is_valid or not isinstance(response.content, dict):
            return None

        intent = response.content.get("intent")
        scope_raw = response.content.get("scope", [])
        criteria_raw = response.content.get("criteria", [])

        if not isinstance(intent, str) or not intent:
            return None
        if not isinstance(scope_raw, list):
            scope_raw = []
        if not isinstance(criteria_raw, list):
            criteria_raw = []

        return {
            "intent": intent,
            "scope": [str(item) for item in scope_raw],
            "criteria": [str(item) for item in criteria_raw],
        }

    def _build_criteria_from_derived(
        self, descriptions: list[str], user_input: str = ""
    ) -> list[AcceptanceCriteria]:
        """把模型推导的验收标准描述转为 AcceptanceCriteria。

        verifier 类型由代码按描述关键词决定，不交给模型（T4）：
        - 含"测试"/"test" -> test
        - 含"lint"/"静态检查" -> lint
        - 其他 -> assertion（默认可断言）

        Args:
            descriptions: 模型推导的验收标准描述列表。
            user_input: 用户原始输入，空列表回退时用于判断任务类型。

        Returns:
            AcceptanceCriteria 列表。空输入时回退到默认标准。
        """
        if not descriptions:
            return self._select_default_criteria(user_input)

        criteria: list[AcceptanceCriteria] = []
        for desc in descriptions:
            verifier = self._infer_verifier(desc)
            criteria.append(
                AcceptanceCriteria(description=desc, verifier=verifier)
            )
        return criteria

    @staticmethod
    def _infer_verifier(description: str) -> str:
        """根据描述关键词推断 verifier 类型。

        Args:
            description: 验收标准描述。

        Returns:
            verifier 字符串：test / lint / assertion。
        """
        text = description.lower()
        if "测试" in text or "test" in text:
            return "test"
        if "lint" in text or "静态检查" in text or "类型检查" in text:
            return "lint"
        return "assertion"


def _run_async(coro: Any) -> Any:
    """同步执行协程，避免在契约生成器中暴露 async 接口。

    契约生成是同步入口（CLI 提交任务时调用），模型调用虽是 async，
    但通过 asyncio.run 包裹后对外保持同步语义。

    Args:
        coro: 协程对象。

    Returns:
        协程结果。
    """
    import asyncio

    return asyncio.run(coro)
