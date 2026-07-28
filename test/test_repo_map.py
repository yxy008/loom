"""项目结构感知（Repo Map）测试用例。

对应 spec 优化项 3.2：项目结构感知。

覆盖 src/context/repo_map.py：
- RepoMapGenerator 构造与 project_dir 解析
- generate() 扫描 Python 文件提取签名
- SKIP_DIRS 过滤（.git/__pycache__/.venv 等）
- MAX_FILES 限制
- get_context_section() 格式化输出
- _extract_signatures 函数/类/异步函数解析
- 语法错误与编码异常的容错
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.context.repo_map import RepoMapGenerator


# ============================================================
# 测试夹具：构造测试项目目录
# ============================================================


@pytest.fixture
def repo_root(tmp_path: Path) -> Path:
    """构造测试项目目录结构。"""
    # src/app.py：含顶层函数与类
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "app.py").write_text(
        '"""模块文档。"""\n'
        "import os\n"
        "\n"
        "def hello(name: str) -> str:\n"
        "    return f'hello {name}'\n"
        "\n"
        "class App:\n"
        "    def __init__(self, config: dict) -> None:\n"
        "        self.config = config\n"
        "\n"
        "    async def run(self) -> None:\n"
        "        pass\n"
        "\n"
        "    def _helper(self, x: int = 5) -> bool:\n"
        "        return True\n",
        encoding="utf-8",
    )
    # src/utils.py：含异步函数与带基类的类
    (src_dir / "utils.py").write_text(
        "from typing import Enum\n"
        "\n"
        "async def fetch(url: str) -> bytes:\n"
        "    return b''\n"
        "\n"
        "class Color(Enum):\n"
        "    RED = 1\n"
        "    GREEN = 2\n"
        "\n"
        "class Base:\n"
        "    pass\n"
        "\n"
        "class Derived(Base):\n"
        "    def method(self) -> str:\n"
        "        return 'x'\n",
        encoding="utf-8",
    )
    # 空文件（无顶层定义）
    (src_dir / "empty.py").write_text(
        "# 仅注释\n# 无类或函数\n", encoding="utf-8"
    )
    # 语法错误文件
    (src_dir / "broken.py").write_text(
        "def broken(:\n    pass\n", encoding="utf-8"
    )
    # 非 Python 文件（应被忽略）
    (src_dir / "readme.md").write_text("# readme\n", encoding="utf-8")
    # __pycache__ 下的文件（应被跳过）
    pycache = src_dir / "__pycache__"
    pycache.mkdir()
    (pycache / "app.cpython.pyc").write_text("binary", encoding="utf-8")
    (pycache / "hidden.py").write_text(
        "def should_be_skipped():\n    pass\n", encoding="utf-8"
    )
    # .git 下的文件（应被跳过）
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "hook.py").write_text(
        "def git_hook():\n    pass\n", encoding="utf-8"
    )
    return tmp_path


# ============================================================
# 构造与 project_dir 测试
# ============================================================


def test_repo_map_generator_resolves_project_dir(tmp_path: Path) -> None:
    """project_dir 应解析为绝对路径。"""
    gen = RepoMapGenerator(project_dir=str(tmp_path))
    assert gen.project_dir == tmp_path.resolve()
    assert gen.project_dir.is_absolute()


def test_repo_map_generator_default_project_dir() -> None:
    """默认 project_dir 应为当前工作目录的绝对路径。"""
    gen = RepoMapGenerator()
    assert gen.project_dir == Path(".").resolve()


# ============================================================
# generate() 测试
# ============================================================


def test_generate_returns_empty_for_nonexistent_dir(tmp_path: Path) -> None:
    """项目目录不存在时应返回空字符串。"""
    gen = RepoMapGenerator(project_dir=tmp_path / "missing")
    assert gen.generate() == ""


def test_generate_returns_empty_for_dir_without_python(tmp_path: Path) -> None:
    """无 Python 文件时应返回空字符串。"""
    (tmp_path / "readme.md").write_text("hello", encoding="utf-8")
    gen = RepoMapGenerator(project_dir=tmp_path)
    assert gen.generate() == ""


def test_generate_includes_function_signatures(repo_root: Path) -> None:
    """应包含顶层函数签名。"""
    gen = RepoMapGenerator(project_dir=repo_root)
    result = gen.generate()

    assert "def hello(name: str) -> str" in result
    assert "async def fetch(url: str) -> bytes" in result


def test_generate_includes_class_signatures(repo_root: Path) -> None:
    """应包含类签名与基类。"""
    gen = RepoMapGenerator(project_dir=repo_root)
    result = gen.generate()

    assert "class App" in result
    assert "class Color(Enum)" in result
    assert "class Base" in result
    assert "class Derived(Base)" in result


def test_generate_includes_class_methods(repo_root: Path) -> None:
    """类的方法应缩进显示在类下方。"""
    gen = RepoMapGenerator(project_dir=repo_root)
    result = gen.generate()

    # App 的方法
    assert "def __init__(self, config: dict) -> None" in result
    assert "async def run(self) -> None" in result
    assert "def _helper(self, x: int = 5) -> bool" in result
    # Derived 的方法
    assert "def method(self) -> str" in result


def test_generate_includes_relative_paths(repo_root: Path) -> None:
    """应使用相对路径标识文件。"""
    gen = RepoMapGenerator(project_dir=repo_root)
    result = gen.generate()

    assert "src/app.py:" in result
    assert "src/utils.py:" in result


def test_generate_skips_pycache(repo_root: Path) -> None:
    """应跳过 __pycache__ 目录下的文件。"""
    gen = RepoMapGenerator(project_dir=repo_root)
    result = gen.generate()

    assert "should_be_skipped" not in result
    assert "__pycache__" not in result


def test_generate_skips_git_dir(repo_root: Path) -> None:
    """应跳过 .git 目录下的文件。"""
    gen = RepoMapGenerator(project_dir=repo_root)
    result = gen.generate()

    assert "git_hook" not in result


def test_generate_skips_non_python_files(repo_root: Path) -> None:
    """应忽略非 .py 文件。"""
    gen = RepoMapGenerator(project_dir=repo_root)
    result = gen.generate()

    assert "readme" not in result


def test_generate_handles_syntax_error_gracefully(repo_root: Path) -> None:
    """语法错误文件应被静默跳过，不影响其他文件。"""
    gen = RepoMapGenerator(project_dir=repo_root)
    result = gen.generate()

    # 正常文件仍应出现
    assert "def hello" in result
    # broken.py 不会产生签名（但其存在不报错）
    assert "broken" not in result or "broken.py:" not in result


def test_generate_skips_empty_definition_files(repo_root: Path) -> None:
    """无顶层定义的文件不应出现在结果中。"""
    gen = RepoMapGenerator(project_dir=repo_root)
    result = gen.generate()

    # empty.py 无类/函数，不应出现
    assert "empty.py:" not in result


# ============================================================
# MAX_FILES 限制测试
# ============================================================


def test_generate_respects_max_files(tmp_path: Path) -> None:
    """MAX_FILES 应限制扫描的文件数。"""
    # 创建 5 个 Python 文件
    for i in range(5):
        (tmp_path / f"file{i}.py").write_text(
            f"def func{i}():\n    pass\n", encoding="utf-8"
        )
    gen = RepoMapGenerator(project_dir=tmp_path)
    gen.MAX_FILES = 2  # 限制为 2 个文件

    result = gen.generate()
    # 只应包含 2 个文件的签名
    assert result.count(".py:") == 2


# ============================================================
# get_context_section() 测试
# ============================================================


def test_get_context_section_includes_header(repo_root: Path) -> None:
    """get_context_section 应包含【项目结构】标题。"""
    gen = RepoMapGenerator(project_dir=repo_root)
    section = gen.get_context_section()

    assert section.startswith("【项目结构】\n")
    assert "def hello" in section


def test_get_context_section_empty_for_nonexistent(tmp_path: Path) -> None:
    """无内容时 get_context_section 应返回空字符串。"""
    gen = RepoMapGenerator(project_dir=tmp_path / "missing")
    assert gen.get_context_section() == ""


def test_get_context_section_empty_for_no_python(tmp_path: Path) -> None:
    """无 Python 文件时 get_context_section 应返回空字符串。"""
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    gen = RepoMapGenerator(project_dir=tmp_path)
    assert gen.get_context_section() == ""


# ============================================================
# _extract_signatures 直接测试
# ============================================================


def test_extract_signatures_returns_function(tmp_path: Path) -> None:
    """_extract_signatures 应提取函数签名。"""
    f = tmp_path / "f.py"
    f.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    gen = RepoMapGenerator(project_dir=tmp_path)
    sigs = gen._extract_signatures(f)
    assert sigs == ["def add(a: int, b: int) -> int"]


def test_extract_signatures_returns_async_function(tmp_path: Path) -> None:
    """_extract_signatures 应识别 async 函数。"""
    f = tmp_path / "f.py"
    f.write_text("async def main() -> None:\n    pass\n", encoding="utf-8")
    gen = RepoMapGenerator(project_dir=tmp_path)
    sigs = gen._extract_signatures(f)
    assert sigs == ["async def main() -> None"]


def test_extract_signatures_returns_class_with_methods(tmp_path: Path) -> None:
    """_extract_signatures 应提取类与成员方法。"""
    f = tmp_path / "f.py"
    f.write_text(
        "class Foo:\n"
        "    def bar(self) -> int:\n"
        "        return 1\n"
        "    async def baz(self) -> None:\n"
        "        pass\n",
        encoding="utf-8",
    )
    gen = RepoMapGenerator(project_dir=tmp_path)
    sigs = gen._extract_signatures(f)
    assert len(sigs) == 1
    assert "class Foo" in sigs[0]
    assert "def bar(self) -> int" in sigs[0]
    assert "async def baz(self) -> None" in sigs[0]


def test_extract_signatures_handles_syntax_error(tmp_path: Path) -> None:
    """语法错误文件应返回空列表。"""
    f = tmp_path / "f.py"
    f.write_text("def broken(:\n    pass\n", encoding="utf-8")
    gen = RepoMapGenerator(project_dir=tmp_path)
    assert gen._extract_signatures(f) == []


def test_extract_signatures_handles_nonexistent_file(tmp_path: Path) -> None:
    """不存在的文件应返回空列表。"""
    gen = RepoMapGenerator(project_dir=tmp_path)
    assert gen._extract_signatures(tmp_path / "missing.py") == []


# ============================================================
# 集成测试：完整项目扫描
# ============================================================


def test_generate_full_project_structure(repo_root: Path) -> None:
    """完整项目扫描应包含预期结构。"""
    gen = RepoMapGenerator(project_dir=repo_root)
    result = gen.generate()

    # 验证关键签名都在
    expected_signatures = [
        "src/app.py:",
        "def hello(name: str) -> str",
        "class App",
        "def __init__(self, config: dict) -> None",
        "async def run(self) -> None",
        "def _helper(self, x: int = 5) -> bool",
        "src/utils.py:",
        "async def fetch(url: str) -> bytes",
        "class Color(Enum)",
        "class Base",
        "class Derived(Base)",
        "def method(self) -> str",
    ]
    for sig in expected_signatures:
        assert sig in result, f"缺少预期签名: {sig}"


def test_generate_skips_egg_info_dir(tmp_path: Path) -> None:
    """应跳过 .egg-info 目录。"""
    egg_dir = tmp_path / "pkg.egg-info"
    egg_dir.mkdir()
    (egg_dir / "meta.py").write_text(
        "def meta_func():\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "main.py").write_text(
        "def main():\n    pass\n", encoding="utf-8"
    )
    gen = RepoMapGenerator(project_dir=tmp_path)
    result = gen.generate()

    assert "meta_func" not in result
    assert "def main" in result
