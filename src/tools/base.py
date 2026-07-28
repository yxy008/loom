"""统一工具接口与数据结构。

对应 spec SubTask 6.1：定义 ToolBase（name、schema、execute、error_format）。
对应 spec SubTask 6.3：参数校验与结构化错误回传。

设计依据：
- T4 独立控制：参数校验由代码执行，不依赖模型自觉返回正确参数
- 工具失败不抛异常给上层，而是返回带错误信息的 ToolResult，
  便于 AgentLoop 按升级策略处理（重试/失败/升级）
- 风险等级为 Task 8 策略门预留接口，本阶段只定义枚举
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class RiskLevel(Enum):
    """动作风险等级。

    对应 spec SubTask 8.1：readonly / reversible / irreversible。
    本阶段只定义枚举，策略门实现见 Task 8。

    等级语义：
    - READONLY: 只读操作，无副作用（如读文件、搜索代码）
    - REVERSIBLE: 可逆操作，可恢复（如写文件、编辑代码，可通过 git 恢复）
    - IRREVERSIBLE: 不可逆操作（如删除文件、网络请求、执行破坏性命令）
    """

    READONLY = "readonly"
    REVERSIBLE = "reversible"
    IRREVERSIBLE = "irreversible"


@dataclass
class ToolResult:
    """工具执行结果。

    工具执行后返回此结构，不直接抛异常给上层。
    AgentLoop 根据 success 字段决定下一步（重试/失败/继续）。

    属性说明：
    - success: 执行是否成功（由代码判定，不由模型自述）
    - output: 主要输出（stdout 或结果文本）
    - error: 失败时的错误信息（stderr 或异常描述）
    - exit_code: 退出码（shell 类工具使用，0 表示成功）
    - metadata: 附加元数据（如执行耗时、文件路径），不进入决策必填字段
    """

    success: bool
    output: str = ""
    error: str | None = None
    exit_code: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success_result(cls, output: str, **metadata: Any) -> "ToolResult":
        """构造成功结果。"""
        return cls(success=True, output=output, exit_code=0, metadata=dict(metadata))

    @classmethod
    def failure_result(
        cls, error: str, *, output: str = "", exit_code: int = 1, **metadata: Any
    ) -> "ToolResult":
        """构造失败结果。"""
        return cls(
            success=False,
            output=output,
            error=error,
            exit_code=exit_code,
            metadata=dict(metadata),
        )


# ============================================================
# 工具错误类型
# ============================================================


class ToolError(Exception):
    """工具错误基类。

    用于工具内部异常，携带错误码便于归因。
    ToolRegistry 会捕获 ToolError 并转为 ToolResult.failure_result。
    """

    def __init__(self, code: str, message: str) -> None:
        """初始化工具错误。

        Args:
            code: 错误码（如 parameter_validation_error、tool_not_found）。
            message: 错误描述。
        """
        self.code = code
        self.message = message
        super().__init__(message)


class ParameterValidationError(ToolError):
    """参数校验失败错误。"""

    def __init__(self, message: str) -> None:
        super().__init__("parameter_validation_error", message)


class ToolNotFoundError(ToolError):
    """工具未找到错误。"""

    def __init__(self, tool_name: str) -> None:
        super().__init__("tool_not_found", f"工具不存在: {tool_name}")


class ToolExecutionError(ToolError):
    """工具执行过程中的内部错误。"""

    def __init__(self, message: str) -> None:
        super().__init__("tool_execution_error", message)


# ============================================================
# 参数 schema 校验支持的类型
# ============================================================

# 参数 schema 中 type 字段支持的类型字符串
SUPPORTED_PARAM_TYPES: frozenset[str] = frozenset(
    {"string", "integer", "number", "boolean", "array", "object"}
)


# ============================================================
# ToolBase 抽象基类
# ============================================================


class ToolBase(ABC):
    """工具抽象基类。

    所有具体工具继承此类，实现 execute 方法。
    子类需设置 name / description / parameters_schema / risk_level 类属性。

    设计原则：
    - 参数校验在 execute 前由 validate_args 执行（T4 代码层拦截）
    - execute 内部抛 ToolError 会被 Registry 捕获转为 ToolResult
    - get_schema 返回 Function Calling 兼容的 schema dict
    """

    # 工具名（唯一标识，用于注册与调用）
    name: str = ""
    # 工具描述（供模型理解工具用途）
    description: str = ""
    # 参数 schema：key 是参数名，value 含 type / description / required / enum
    parameters_schema: dict[str, dict[str, Any]] = {}
    # 风险等级（默认只读）
    risk_level: RiskLevel = RiskLevel.READONLY

    @abstractmethod
    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """执行工具。

        子类实现具体逻辑。内部可抛 ToolError，由 Registry 捕获转为 ToolResult。
        不应在 execute 内部捕获所有异常——预期内的错误用 ToolError，
        非预期异常应向上传播由 Registry 兜底。

        Args:
            args: 已通过 validate_args 校验的参数 dict。

        Returns:
            ToolResult，含 success / output / error / exit_code。
        """
        ...

    def validate_args(self, args: dict[str, Any]) -> None:
        """校验参数合法性（T4 代码层校验）。

        校验规则：
        - 必填参数必须存在且非 None
        - 参数类型必须匹配 schema 声明
        - enum 参数必须取合法值

        不合法时抛 ParameterValidationError。

        Args:
            args: 待校验的参数 dict。

        Raises:
            ParameterValidationError: 参数不合法时。
        """
        for param_name, schema in self.parameters_schema.items():
            is_required = schema.get("required", False)
            param_type = schema.get("type", "string")

            # 必填校验
            if is_required and (param_name not in args or args[param_name] is None):
                raise ParameterValidationError(
                    f"参数 '{param_name}' 必填但未提供"
                )

            # 缺省且非必填时跳过类型校验
            if param_name not in args or args[param_name] is None:
                continue

            value = args[param_name]

            # 类型校验
            self._check_type(param_name, value, param_type)

            # enum 校验
            if "enum" in schema and value not in schema["enum"]:
                raise ParameterValidationError(
                    f"参数 '{param_name}' 必须为 {schema['enum']} 之一，得到 {value!r}"
                )

    def get_schema(self) -> dict[str, Any]:
        """返回 Function Calling 兼容的工具 schema。

        Returns:
            schema dict，含 name / description / parameters。
        """
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self._normalize_parameters_schema(),
        }

    def _normalize_parameters_schema(self) -> dict[str, Any]:
        """把 parameters_schema 规范化为 JSON Schema 风格。

        Returns:
            规范化后的 parameters dict，含 type=object / properties / required。
        """
        properties: dict[str, Any] = {}
        required: list[str] = []
        for param_name, schema in self.parameters_schema.items():
            properties[param_name] = {
                "type": schema.get("type", "string"),
                "description": schema.get("description", ""),
            }
            if "enum" in schema:
                properties[param_name]["enum"] = schema["enum"]
            if schema.get("required", False):
                required.append(param_name)
        return {
            "type": "object",
            "properties": properties,
            "required": required,
        }

    @staticmethod
    def _check_type(param_name: str, value: Any, expected_type: str) -> None:
        """校验参数类型。

        Args:
            param_name: 参数名。
            value: 参数值。
            expected_type: 期望的类型字符串。

        Raises:
            ParameterValidationError: 类型不匹配时。
        """
        type_map = {
            "string": str,
            "integer": int,
            "number": (int, float),
            "boolean": bool,
            "array": list,
            "object": dict,
        }
        expected_python_type = type_map.get(expected_type)
        if expected_python_type is None:
            # 未知类型跳过校验（由具体工具自行处理）
            return
        # bool 是 int 的子类，需单独排除避免 integer 误判
        if expected_type == "integer" and isinstance(value, bool):
            raise ParameterValidationError(
                f"参数 '{param_name}' 应为 integer，得到 bool"
            )
        if not isinstance(value, expected_python_type):
            raise ParameterValidationError(
                f"参数 '{param_name}' 应为 {expected_type}，"
                f"得到 {type(value).__name__}"
            )
