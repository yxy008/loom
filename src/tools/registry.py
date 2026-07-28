"""工具注册表与调用回路。

对应 spec SubTask 6.2：工具注册表与工具选择逻辑。
对应 spec SubTask 6.3：参数校验与结构化错误回传。

ToolRegistry 实现 AgentLoop 的 ToolExecutor 接口，
把 Action（工具调用）转为 Observation（观察结果），
中间完成：工具查找 -> 参数校验 -> 执行 -> 错误捕获 -> 结果转换。

设计依据：
- T4 独立控制：参数校验由代码执行，工具失败由代码捕获转为结构化错误
- 工具层不依赖 agent 层：base.py 不导入 agent.types，
  转换逻辑集中在 registry.py（registry 依赖 agent.types.Observation）
- 错误不抛给上层：所有预期内错误转为失败的 Observation，
  AgentLoop 按 escalation 策略处理
"""

from __future__ import annotations

from typing import Any

from src.agent.types import Action, Observation
from src.tools.base import (
    ParameterValidationError,
    ToolBase,
    ToolError,
    ToolExecutionError,
    ToolNotFoundError,
    ToolResult,
)


class ToolRegistry:
    """工具注册表。

    管理所有已注册工具，提供：
    - register: 注册工具实例
    - get: 按名称获取工具
    - list_tools: 列出所有工具
    - get_schemas: 返回所有工具的 Function Calling schema（供 PromptBuilder 注入）
    - execute: 实现 ToolExecutor 接口，供 AgentLoop 直接使用

    设计原则：
    - 工具名唯一，重复注册抛 ValueError
    - execute 内部完成参数校验与错误捕获，不向上抛异常
    - 未找到工具时返回失败的 Observation，而非抛异常
    """

    def __init__(self) -> None:
        """初始化空注册表。"""
        self._tools: dict[str, ToolBase] = {}
        # MCP 客户端引用（可选）：由 CLI 启动流程注入，供 /mcp 命令查询与操作。
        # 用 Any 类型避免 tools 层反向依赖 mcp 层。
        self.mcp_client: Any = None

    # ------------------------------------------------------------
    # 注册与查询
    # ------------------------------------------------------------

    def register(self, tool: ToolBase) -> "ToolRegistry":
        """注册工具。

        Args:
            tool: 工具实例，需有非空 name。

        Returns:
            self，支持链式调用。

        Raises:
            ValueError: 工具名为空或已存在同名工具。
        """
        if not tool.name:
            raise ValueError("工具 name 不能为空")
        if tool.name in self._tools:
            raise ValueError(f"工具已存在: {tool.name}")
        self._tools[tool.name] = tool
        return self

    def unregister(self, name: str) -> ToolBase | None:
        """按名称移除已注册的工具。

        用于 MCP 服务器断开连接时移除其包装工具。未注册的工具名返回 None，
        不抛异常（幂等）。

        Args:
            name: 工具名。

        Returns:
            被移除的工具实例；工具不存在时返回 None。
        """
        return self._tools.pop(name, None)

    def get(self, name: str) -> ToolBase | None:
        """按名称获取工具。

        Args:
            name: 工具名。

        Returns:
            工具实例，不存在时返回 None。
        """
        return self._tools.get(name)

    def list_tools(self) -> list[ToolBase]:
        """列出所有已注册工具。

        Returns:
            工具实例列表。
        """
        return list(self._tools.values())

    def list_names(self) -> list[str]:
        """列出所有已注册工具名。

        Returns:
            工具名列表（按注册顺序）。
        """
        return list(self._tools.keys())

    def get_schemas(self) -> list[dict[str, Any]]:
        """返回所有工具的 Function Calling schema。

        供 PromptBuilder.add_tool 注入系统提示，让模型知道可用工具。

        Returns:
            schema dict 列表。
        """
        return [tool.get_schema() for tool in self._tools.values()]

    def __len__(self) -> int:
        """返回已注册工具数量。"""
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        """判断工具是否已注册。"""
        return name in self._tools

    # ------------------------------------------------------------
    # 工具执行（实现 ToolExecutor 接口）
    # ------------------------------------------------------------

    async def execute(self, action: Action) -> Observation:
        """执行工具调用，返回 Observation。

        实现 AgentLoop 的 ToolExecutor 接口。
        内部完成：工具查找 -> 参数校验 -> 执行 -> 错误捕获 -> 结果转换。

        所有预期内错误（工具不存在、参数非法、工具执行失败）都转为
        失败的 Observation，不向上抛异常。
        非预期异常被捕获为 tool_execution_error。

        Args:
            action: 工具调用 Action，需含 tool_name 与 args。

        Returns:
            Observation，含 success / output / error / metadata。
        """
        tool_name = action.tool_name or ""
        args = action.args

        # 1. 工具查找
        tool = self._tools.get(tool_name)
        if tool is None:
            return self._error_to_observation(
                ToolNotFoundError(tool_name),
                tool_name,
            )

        # 2. 参数校验
        try:
            tool.validate_args(args)
        except ParameterValidationError as error:
            return self._error_to_observation(error, tool_name)

        # 3. 执行工具
        try:
            result = await tool.execute(args)
            return self._result_to_observation(result, tool_name)
        except ToolError as error:
            # 预期内错误：参数校验已过，工具内部抛 ToolError
            return self._error_to_observation(error, tool_name)
        except Exception as error:  # noqa: BLE001
            # 非预期异常：兜底捕获，转为结构化错误
            wrapped = ToolExecutionError(
                f"工具执行抛出未预期异常: {type(error).__name__}: {error}"
            )
            return self._error_to_observation(wrapped, tool_name)

    # ------------------------------------------------------------
    # 内部转换方法
    # ------------------------------------------------------------

    @staticmethod
    def _result_to_observation(
        result: ToolResult, tool_name: str
    ) -> Observation:
        """把 ToolResult 转为 Observation。

        Args:
            result: 工具执行结果。
            tool_name: 工具名。

        Returns:
            Observation。
        """
        return Observation(
            tool_name=tool_name,
            success=result.success,
            output=result.output,
            error=result.error,
            metadata={
                "exit_code": result.exit_code,
                **result.metadata,
            },
        )

    @staticmethod
    def _error_to_observation(
        error: ToolError, tool_name: str
    ) -> Observation:
        """把 ToolError 转为失败的 Observation。

        Args:
            error: 工具错误。
            tool_name: 工具名。

        Returns:
            失败的 Observation。
        """
        return Observation(
            tool_name=tool_name,
            success=False,
            output="",
            error=f"[{error.code}] {error.message}",
            metadata={"error_code": error.code},
        )
