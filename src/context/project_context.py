"""项目级上下文管理器：自动读取并注入项目根目录的 LOOM.md。

对标 Claude Code 的 CLAUDE.md 机制：在每个任务开始时，把项目根目录的
LOOM.md（或 CLAUDE.md）文件内容作为系统提示的一部分注入到模型上下文中，
让模型始终能看到项目规范、架构约定、编码规范等长期有效的信息。

设计依据：
- 上下文窗口不等于任务状态：项目级规范属于"稳定的系统提示"，不应依赖模型自觉记忆
- 抽取靠模型，治理靠代码：哪些文件被读取、注入到 prompt 由代码决定
- 优雅降级：找不到上下文文件时返回空字符串，不影响主流程

使用示例：
    ctx = ProjectContext(project_dir=".")
    section = ctx.get_context_section()
    if section:
        # 把 section 拼接到系统提示中
        ...
"""

from __future__ import annotations

import os
from pathlib import Path


class ProjectContext:
    """项目级上下文管理器。

    自动读取项目根目录的 LOOM.md 文件（优先 LOOM.md，兼容 CLAUDE.md），
    在每次任务开始时注入到模型上下文中。

    属性说明：
    - project_dir: 项目根目录路径
    - FILE_NAMES: 候选文件名元组，按优先级排序，找到第一个即返回
    """

    # 候选文件名，按优先级排序：优先 LOOM.md，兼容 CLAUDE.md
    FILE_NAMES: tuple[str, ...] = ("LOOM.md", "CLAUDE.md")

    def __init__(self, project_dir: str = ".") -> None:
        """初始化，指定项目根目录。

        Args:
            project_dir: 项目根目录路径。可以是相对路径或绝对路径。
                相对路径会基于当前工作目录解析。
        """
        # 解析为绝对路径，避免后续读取时受工作目录变化影响
        self._project_dir: Path = Path(project_dir).resolve()

    # ------------------------------------------------------------
    # 公开属性
    # ------------------------------------------------------------

    @property
    def project_dir(self) -> Path:
        """返回项目根目录的绝对路径。"""
        return self._project_dir

    # ------------------------------------------------------------
    # 核心方法
    # ------------------------------------------------------------

    def find_context_file(self) -> str | None:
        """在项目根目录查找 LOOM.md 或 CLAUDE.md。

        按 FILE_NAMES 中的顺序查找，找到第一个存在的文件即返回。
        优先 LOOM.md，找不到再找 CLAUDE.md。

        Returns:
            找到的文件绝对路径字符串；找不到返回 None。
        """
        for name in self.FILE_NAMES:
            candidate = self._project_dir / name
            if candidate.is_file():
                return str(candidate)
        return None

    def load_context(self) -> str:
        """加载项目上下文内容。

        按 FILE_NAMES 顺序查找文件，找到第一个存在的文件并读取其内容。
        文件以 UTF-8 编码读取。

        Returns:
            文件内容字符串；找不到文件返回空字符串。
        """
        path = self.find_context_file()
        if path is None:
            return ""
        try:
            # 使用 UTF-8 编码读取，避免 Windows 默认 GBK 导致中文乱码
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
        except OSError:
            # 读取失败时返回空字符串，不影响主流程
            return ""

    def get_context_section(self) -> str:
        """返回格式化的上下文段落，用于注入 prompt。

        格式：
            【项目上下文】
            以下来自 {filename}：
            {文件内容}

        如果找不到上下文文件，返回空字符串。

        Returns:
            格式化的上下文段落字符串；无上下文时返回空字符串。
        """
        path = self.find_context_file()
        if path is None:
            return ""
        content = self.load_context()
        if not content:
            # 文件存在但内容为空，仍然返回段落头，让模型知道有此文件
            content = ""
        # 取文件名（不含目录部分）作为标识
        filename = os.path.basename(path)
        return f"【项目上下文】\n以下来自 {filename}：\n{content}"
