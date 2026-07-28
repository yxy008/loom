"""模型路由器：按任务类型路由到不同模型，支持降级策略。

对应 spec 的"模型路由与降级"Requirement：
当配置了多个模型时，系统按任务类型路由到对应模型，
并在主模型不可用时按策略降级。

设计依据：
- 轻量任务（如简单判断、关键词提取）路由到副模型，节省成本
- 复杂任务（如代码生成、记忆抽取）路由到主模型，保证质量
- 瞬态错误（如 503）由重试机制处理，不触发降级
- 非瞬态错误（如参数错误、认证失败）触发降级到副模型
"""

from __future__ import annotations

from src.config.settings import AppConfig


class ModelRouter:
    """模型路由器。

    根据任务类型选择模型角色（primary / secondary），
    并在主模型出现不可重试的错误时决定是否降级到副模型。
    """

    # 轻量任务类型：适合用副模型（如果配置了的话）
    LIGHT_TASK_TYPES = frozenset(
        {"simple_judge", "keyword_extract", "format_check", "summary"}
    )

    def __init__(self, config: AppConfig):
        """初始化路由器。

        Args:
            config: 应用全局配置。
        """
        self.config = config

    def select_model(self, task_type: str) -> str:
        """根据任务类型选择模型角色。

        Args:
            task_type: 任务类型标识。

        Returns:
            模型角色字符串："primary" 或 "secondary"。
            若未配置副模型，始终返回 "primary"。
        """
        if self.config.secondary_model is None:
            return "primary"
        if task_type in self.LIGHT_TASK_TYPES:
            return "secondary"
        return "primary"

    def should_fallback(self, error: Exception) -> bool:
        """判断是否应该降级到副模型。

        当主模型出现不可重试的错误，且配置了副模型时，返回 True。
        瞬态错误（如 503）由重试机制处理，不触发降级。

        Args:
            error: 主模型抛出的异常。

        Returns:
            True 表示应降级，False 表示不应降级。
        """
        if self.config.secondary_model is None:
            return False
        # 瞬态错误由重试处理，不降级
        from src.model.client import is_transient_error

        if is_transient_error(error, self.config.retry):
            return False
        return True

    def get_fallback_model(self) -> str:
        """获取降级模型角色。

        Returns:
            "secondary"

        Raises:
            RuntimeError: 当未配置副模型时。
        """
        if self.config.secondary_model is None:
            raise RuntimeError("未配置副模型，无法降级。")
        return "secondary"
