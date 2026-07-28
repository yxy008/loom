"""项目结构感知（Repo Map）生成器。

对应 spec 优化项 3.2：项目结构感知。

设计依据：
- 扫描项目目录，生成压缩的项目结构视图（鸟瞰图）
- 每个文件的类/函数签名（Python 用标准库 ast 解析，无额外依赖）
- 忽略 .git/node_modules/.venv 等无关目录
- 在系统提示中注入 repo map，Agent 每步都能看到项目结构
- 参考 Aider 的 repo map 设计，先只支持 Python（后续可扩展 tree-sitter）

输出格式示例：
    src/cli/app.py:
      class CLIApp
        async def run() -> None
        def _input_with_prompt() -> str
      class CLICommand(Enum)
    src/agent/loop.py:
      class AgentLoop
        async def step() -> AgentState

集成方式：
    generator = RepoMapGenerator(project_dir=".")
    section = generator.get_context_section()
    # 把 section 拼接到系统提示中
"""

from __future__ import annotations

import ast
from pathlib import Path


class RepoMapGenerator:
    """项目结构感知生成器。

    扫描项目目录，为每个 Python 文件提取类/函数签名，
    生成压缩的 repo map 文本，注入到模型系统提示中。

    属性说明：
    - project_dir: 项目根目录（绝对路径）
    - SKIP_DIRS: 跳过的目录名集合
    - MAX_FILES: 最大扫描文件数（防止超大仓库）
    - MAX_FILE_SIZE: 跳过大于此字节数的文件（默认 256KB）
    """

    # 跳过的目录名（避免扫描 .git / __pycache__ / 虚拟环境等）
    SKIP_DIRS: frozenset[str] = frozenset(
        {
            ".git",
            "__pycache__",
            ".venv",
            "venv",
            "node_modules",
            ".demo_runs",
            "build",
            "dist",
            ".idea",
            ".vscode",
            ".pytest_cache",
            ".mypy_cache",
            ".tox",
            "htmlcov",
            "site-packages",
        }
    )

    # 最大扫描文件数（防止超大仓库返回过多内容）
    MAX_FILES: int = 200

    # 跳过大于此字节数的文件（默认 256KB，避免解析超长文件）
    MAX_FILE_SIZE: int = 256 * 1024

    def __init__(self, project_dir: Path | str = ".") -> None:
        """初始化，指定项目根目录。

        Args:
            project_dir: 项目根目录路径。相对路径基于当前工作目录解析。
        """
        self._project_dir: Path = Path(project_dir).resolve()

    @property
    def project_dir(self) -> Path:
        """返回项目根目录的绝对路径。"""
        return self._project_dir

    # ------------------------------------------------------------
    # 公开方法
    # ------------------------------------------------------------

    def generate(self) -> str:
        """生成 repo map 文本。

        扫描项目目录下的所有 Python 文件（.py），为每个文件提取
        顶层类/函数签名，输出压缩的结构视图。

        Returns:
            repo map 文本；项目目录不存在或无 Python 文件时返回空字符串。
        """
        if not self._project_dir.is_dir():
            return ""

        py_files = list(self._iter_python_files())
        if not py_files:
            return ""

        lines: list[str] = []
        for file_path in py_files:
            sigs = self._extract_signatures(file_path)
            if not sigs:
                continue
            rel_path = self._relative_path(file_path)
            lines.append(f"{rel_path}:")
            for sig in sigs:
                lines.append(f"  {sig}")

        return "\n".join(lines)

    def get_context_section(self) -> str:
        """返回格式化的上下文段落，用于注入 prompt。

        格式：
            【项目结构】
            {repo map 文本}

        如果项目目录不存在或无 Python 文件，返回空字符串。

        Returns:
            格式化的上下文段落字符串；无内容时返回空字符串。
        """
        content = self.generate()
        if not content:
            return ""
        return f"【项目结构】\n{content}"

    # ------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------

    def _iter_python_files(self):
        """遍历项目目录下的 Python 文件，跳过 SKIP_DIRS。

        Yields:
            .py 文件的 Path 对象，数量不超过 MAX_FILES。
        """
        count = 0
        for path in sorted(self._project_dir.rglob("*.py")):
            if count >= self.MAX_FILES:
                break
            # 跳过 SKIP_DIRS 中的目录
            if any(
                part in self.SKIP_DIRS
                or part.endswith(".egg-info")
                for part in path.parts
            ):
                continue
            if not path.is_file():
                continue
            # 跳过过大文件
            try:
                if path.stat().st_size > self.MAX_FILE_SIZE:
                    continue
            except OSError:
                continue
            yield path
            count += 1

    def _relative_path(self, file_path: Path) -> str:
        """返回相对于项目根目录的路径字符串。

        Args:
            file_path: 文件绝对路径。

        Returns:
            相对路径字符串；无法取相对路径时返回绝对路径字符串。
        """
        try:
            return str(file_path.relative_to(self._project_dir)).replace(
                "\\", "/"
            )
        except ValueError:
            return str(file_path)

    def _extract_signatures(self, file_path: Path) -> list[str]:
        """提取 Python 文件的顶层类/函数签名。

        用 ast 模块解析源码，提取顶层（非嵌套）的函数与类。
        类的成员方法缩进显示在类下方。

        Args:
            file_path: Python 文件路径。

        Returns:
            签名字符串列表；解析失败返回空列表。
        """
        try:
            source = file_path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            return []
        try:
            tree = ast.parse(source, filename=str(file_path))
        except SyntaxError:
            return []

        sigs: list[str] = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                sigs.append(self._format_function(node))
            elif isinstance(node, ast.ClassDef):
                sigs.append(self._format_class(node))
        return sigs

    def _format_function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> str:
        """格式化函数签名为单行文本。

        Args:
            node: ast 函数定义节点。

        Returns:
            如 "async def run() -> None" 或 "def foo(a, b: int = 5) -> str"。
        """
        prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
        args_str = ast.unparse(node.args)
        ret = ""
        if node.returns is not None:
            ret = f" -> {ast.unparse(node.returns)}"
        return f"{prefix}{node.name}{args_str}{ret}"

    def _format_class(self, node: ast.ClassDef) -> str:
        """格式化类签名，含成员方法。

        Args:
            node: ast 类定义节点。

        Returns:
            多行文本，首行为类头（含基类），后续缩进行为成员方法签名。
        """
        bases = ", ".join(ast.unparse(b) for b in node.bases)
        if bases:
            header = f"class {node.name}({bases})"
        else:
            header = f"class {node.name}"

        methods: list[str] = []
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                methods.append("  " + self._format_function(item))
        if methods:
            return header + "\n" + "\n".join(methods)
        return header
