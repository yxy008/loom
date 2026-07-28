"""独立验收机制测试用例。

覆盖 src/observability/verifier.py 的主要功能：
- VerificationResult 数据结构与序列化
- CriteriaVerifier Protocol 契约
- CommandRunner 命令运行器（成功/失败/超时/异常）
- TestRunner 测试验收器（默认命令选择器、命令提供者、exit_code 处理）
- LintRunner 静态检查验收器
- AssertionChecker 状态断言验收器（file_exists/file_contains/file_not_empty/custom）
- ManualVerifier 手动验收器
- VerifierRegistry 注册表
- AcceptanceVerifierImpl 接口实现（同步/异步/未知/异常）
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from src.contract.types import AcceptanceCriteria, Budget, TaskContract
from src.observability.verifier import (
    AcceptanceVerifierImpl,
    AssertionChecker,
    AssertionSpec,
    CommandRunner,
    CriteriaVerifier,
    LintRunner,
    ManualVerifier,
    TestRunner,
    VerificationResult,
    VerifierRegistry,
    _is_stub_code,
)


# ============================================================
# 测试辅助
# ============================================================


def _make_criteria(
    description: str = "测试标准",
    verifier: str = "manual",
) -> AcceptanceCriteria:
    """构造测试用验收标准。"""
    return AcceptanceCriteria(
        description=description,
        verifier=verifier,
    )


def _make_contract(
    *criteria: AcceptanceCriteria,
    contract_id: str = "c-test",
) -> TaskContract:
    """构造测试用契约。"""
    return TaskContract(
        contract_id=contract_id,
        intent="测试任务",
        acceptance_criteria=list(criteria),
        budget=Budget(max_steps=10, max_time_seconds=60.0),
    )


class _MockVerifier:
    """可编程的 mock CriteriaVerifier。"""

    def __init__(
        self,
        *,
        passed: bool = True,
        evidence: str = "mock evidence",
        failure_reason: str | None = None,
        raise_error: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self._passed = passed
        self._evidence = evidence
        self._failure_reason = failure_reason
        self._raise_error = raise_error
        self._delay = delay
        self.verify_called: int = 0
        self.last_criteria: AcceptanceCriteria | None = None

    async def verify(self, criteria: AcceptanceCriteria) -> VerificationResult:
        self.verify_called += 1
        self.last_criteria = criteria
        if self._delay > 0:
            await asyncio.sleep(self._delay)
        if self._raise_error is not None:
            raise self._raise_error
        return VerificationResult(
            criteria_description=criteria.description,
            verifier=criteria.verifier,
            passed=self._passed,
            evidence=self._evidence,
            failure_reason=self._failure_reason,
            duration_seconds=0.01,
        )


# ============================================================
# VerificationResult
# ============================================================


def test_verification_result_defaults() -> None:
    """默认值应为 passed=False，无证据。"""
    result = VerificationResult(
        criteria_description="测试",
        verifier="manual",
    )
    assert result.passed is False
    assert result.evidence == ""
    assert result.failure_reason is None
    assert result.duration_seconds == 0.0


def test_verification_result_to_dict_round_trip() -> None:
    """to_dict 应包含所有字段。"""
    result = VerificationResult(
        criteria_description="测试",
        verifier="test",
        passed=True,
        evidence="通过",
        failure_reason=None,
        duration_seconds=1.23,
    )
    data = result.to_dict()
    assert data["criteria_description"] == "测试"
    assert data["verifier"] == "test"
    assert data["passed"] is True
    assert data["evidence"] == "通过"
    assert data["failure_reason"] is None
    assert data["duration_seconds"] == 1.23


def test_verification_result_failed_with_reason() -> None:
    """失败结果应携带原因。"""
    result = VerificationResult(
        criteria_description="失败测试",
        verifier="test",
        passed=False,
        failure_reason="exit_code=1: 测试失败",
    )
    assert result.passed is False
    assert result.failure_reason == "exit_code=1: 测试失败"


# ============================================================
# CriteriaVerifier Protocol
# ============================================================


def test_mock_verifier_satisfies_protocol() -> None:
    """_MockVerifier 应满足 CriteriaVerifier Protocol。"""
    verifier: CriteriaVerifier = _MockVerifier()
    assert isinstance(verifier, CriteriaVerifier)


def test_manual_verifier_satisfies_protocol() -> None:
    """ManualVerifier 应满足 CriteriaVerifier Protocol。"""
    verifier: CriteriaVerifier = ManualVerifier()
    assert isinstance(verifier, CriteriaVerifier)


def test_test_runner_satisfies_protocol() -> None:
    """TestRunner 应满足 CriteriaVerifier Protocol。"""
    verifier: CriteriaVerifier = TestRunner()
    assert isinstance(verifier, CriteriaVerifier)


def test_lint_runner_satisfies_protocol() -> None:
    """LintRunner 应满足 CriteriaVerifier Protocol。"""
    verifier: CriteriaVerifier = LintRunner()
    assert isinstance(verifier, CriteriaVerifier)


def test_assertion_checker_satisfies_protocol() -> None:
    """AssertionChecker 应满足 CriteriaVerifier Protocol。"""
    verifier: CriteriaVerifier = AssertionChecker()
    assert isinstance(verifier, CriteriaVerifier)


# ============================================================
# CommandRunner
# ============================================================


@pytest.mark.asyncio
async def test_command_runner_success() -> None:
    """成功命令应返回 exit_code=0 与 stdout。"""
    runner = CommandRunner(default_timeout=10.0)
    # 用 python -c "print('hello')" 跨平台
    exit_code, stdout, stderr, duration = await runner.run(
        [sys.executable, "-c", "print('hello')"]
    )
    assert exit_code == 0
    assert "hello" in stdout
    assert duration >= 0.0


@pytest.mark.asyncio
async def test_command_runner_nonzero_exit() -> None:
    """非零退出码应原样返回。"""
    runner = CommandRunner(default_timeout=10.0)
    exit_code, stdout, stderr, duration = await runner.run(
        [sys.executable, "-c", "import sys; sys.exit(3)"]
    )
    assert exit_code == 3
    assert duration >= 0.0


@pytest.mark.asyncio
async def test_command_runner_command_not_found() -> None:
    """不存在的命令应返回 exit_code=-1 与错误信息。"""
    runner = CommandRunner(default_timeout=5.0)
    exit_code, _stdout, stderr, _duration = await runner.run(
        ["__not_a_real_command_xyz__"]
    )
    assert exit_code == -1
    assert "命令不存在" in stderr or "无法" in stderr


@pytest.mark.asyncio
async def test_command_runner_timeout() -> None:
    """超时应返回 exit_code=-1 与超时提示。"""
    runner = CommandRunner(default_timeout=0.05)
    # sleep 1 秒，超过 0.05 秒超时
    exit_code, _stdout, stderr, _duration = await runner.run(
        [sys.executable, "-c", "import time; time.sleep(1.0)"]
    )
    assert exit_code == -1
    assert "超时" in stderr


@pytest.mark.asyncio
async def test_command_runner_with_cwd(tmp_path: Path) -> None:
    """应支持指定工作目录。"""
    runner = CommandRunner(default_timeout=10.0, default_cwd=str(tmp_path))
    exit_code, stdout, _stderr, _duration = await runner.run(
        # 输出当前目录
        [sys.executable, "-c", "import os; print(os.getcwd())"]
    )
    assert exit_code == 0
    # tmp_path 在不同平台可能有大小写或符号差异，用 endswith 容错
    assert str(tmp_path) in stdout or tmp_path.name in stdout


# ============================================================
# TestRunner
# ============================================================


@pytest.mark.asyncio
async def test_test_runner_default_command_pytest() -> None:
    """默认命令选择器对包含 'pytest' 的描述应返回 pytest 命令。"""
    cmd = TestRunner._default_command_provider("运行 pytest 测试")
    assert "pytest" in " ".join(cmd)


@pytest.mark.asyncio
async def test_test_runner_default_command_unittest() -> None:
    """描述含 unittest 应使用 unittest 命令。"""
    cmd = TestRunner._default_command_provider("运行 unittest 测试")
    assert "unittest" in " ".join(cmd)


@pytest.mark.asyncio
async def test_test_runner_pass_with_exit_zero() -> None:
    """exit_code=0 应判通过。"""
    # 用自定义 command_provider 强制返回成功命令
    runner = TestRunner(
        command_provider=lambda desc: [sys.executable, "-c", "print('ok')"]
    )
    criteria = _make_criteria("运行 pytest", verifier="test")
    result = await runner.verify(criteria)
    assert result.passed is True
    assert result.verifier == "test"
    assert result.criteria_description == "运行 pytest"


@pytest.mark.asyncio
async def test_test_runner_fail_with_nonzero_exit() -> None:
    """exit_code 非 0 应判未通过。"""
    runner = TestRunner(
        command_provider=lambda desc: [sys.executable, "-c", "import sys; sys.exit(1)"]
    )
    criteria = _make_criteria("运行测试", verifier="test")
    result = await runner.verify(criteria)
    assert result.passed is False
    assert result.failure_reason is not None
    assert "exit_code=1" in result.failure_reason


@pytest.mark.asyncio
async def test_test_runner_truncates_long_output() -> None:
    """长输出应被截断。"""
    long_output = "x" * 1000
    runner = TestRunner(
        command_provider=lambda desc: [
            sys.executable, "-c", f"print('{long_output}')"
        ]
    )
    criteria = _make_criteria("运行测试", verifier="test")
    result = await runner.verify(criteria)
    assert result.passed is True
    # 截断后证据应小于原始长度
    assert len(result.evidence) < 1000
    assert result.evidence.endswith("...")


# ============================================================
# LintRunner
# ============================================================


@pytest.mark.asyncio
async def test_lint_runner_default_command_pyright() -> None:
    """默认命令选择器对无关键词的描述应返回 pyright 命令。"""
    cmd = LintRunner._default_command_provider("静态检查")
    assert "pyright" in " ".join(cmd)


@pytest.mark.asyncio
async def test_lint_runner_default_command_flake8() -> None:
    """描述含 flake8 应使用 flake8 命令。"""
    cmd = LintRunner._default_command_provider("flake8 检查")
    assert "flake8" in " ".join(cmd)


@pytest.mark.asyncio
async def test_lint_runner_default_command_mypy() -> None:
    """描述含 mypy 应使用 mypy 命令。"""
    cmd = LintRunner._default_command_provider("mypy 检查")
    assert "mypy" in " ".join(cmd)


@pytest.mark.asyncio
async def test_lint_runner_pass_with_exit_zero() -> None:
    """exit_code=0 应判通过。"""
    runner = LintRunner(
        command_provider=lambda desc: [sys.executable, "-c", "print('lint ok')"]
    )
    criteria = _make_criteria("pyright 检查", verifier="lint")
    result = await runner.verify(criteria)
    assert result.passed is True
    assert result.verifier == "lint"


@pytest.mark.asyncio
async def test_lint_runner_fail_with_nonzero_exit() -> None:
    """exit_code 非 0 应判未通过。"""
    runner = LintRunner(
        command_provider=lambda desc: [sys.executable, "-c", "import sys; sys.exit(2)"]
    )
    criteria = _make_criteria("pyright 检查", verifier="lint")
    result = await runner.verify(criteria)
    assert result.passed is False
    assert "exit_code=2" in (result.failure_reason or "")


# ============================================================
# AssertionChecker
# ============================================================


@pytest.mark.asyncio
async def test_assertion_file_exists_true(tmp_path: Path) -> None:
    """文件存在时 file_exists 断言应通过。"""
    file = tmp_path / "exists.txt"
    file.write_text("content", encoding="utf-8")

    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(
            kind="file_exists", path=str(file)
        )
    )
    criteria = _make_criteria("文件存在", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is True
    assert "file_exists" in result.evidence


@pytest.mark.asyncio
async def test_assertion_file_exists_false(tmp_path: Path) -> None:
    """文件不存在时 file_exists 断言应未通过。"""
    missing = tmp_path / "missing.txt"

    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(
            kind="file_exists", path=str(missing)
        )
    )
    criteria = _make_criteria("文件存在", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is False


@pytest.mark.asyncio
async def test_assertion_file_contains_true(tmp_path: Path) -> None:
    """文件包含子串时 file_contains 断言应通过。"""
    file = tmp_path / "code.py"
    file.write_text("def hello():\n    pass\n", encoding="utf-8")

    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(
            kind="file_contains", path=str(file), pattern="def hello"
        )
    )
    criteria = _make_criteria("文件含 hello", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is True


@pytest.mark.asyncio
async def test_assertion_file_contains_false_pattern(tmp_path: Path) -> None:
    """文件不包含子串时 file_contains 断言应未通过。"""
    file = tmp_path / "code.py"
    file.write_text("def hello():\n    pass\n", encoding="utf-8")

    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(
            kind="file_contains", path=str(file), pattern="not_in_file"
        )
    )
    criteria = _make_criteria("文件含 xxx", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is False


@pytest.mark.asyncio
async def test_assertion_file_contains_missing_file(tmp_path: Path) -> None:
    """文件不存在时 file_contains 断言应未通过。"""
    missing = tmp_path / "missing.py"

    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(
            kind="file_contains", path=str(missing), pattern="anything"
        )
    )
    criteria = _make_criteria("文件含 xxx", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is False
    assert "文件不存在" in result.evidence


@pytest.mark.asyncio
async def test_assertion_file_not_empty_true(tmp_path: Path) -> None:
    """非空文件 file_not_empty 断言应通过。"""
    file = tmp_path / "data.txt"
    file.write_text("content", encoding="utf-8")

    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(
            kind="file_not_empty", path=str(file)
        )
    )
    criteria = _make_criteria("文件非空", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is True


@pytest.mark.asyncio
async def test_assertion_file_not_empty_false(tmp_path: Path) -> None:
    """空文件 file_not_empty 断言应未通过。"""
    file = tmp_path / "empty.txt"
    file.write_text("", encoding="utf-8")

    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(
            kind="file_not_empty", path=str(file)
        )
    )
    criteria = _make_criteria("文件非空", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is False


@pytest.mark.asyncio
async def test_assertion_custom_checker_true() -> None:
    """custom 类型 + 返回 True 的检查器应通过。"""
    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(
            kind="custom", custom_checker=lambda: True
        )
    )
    criteria = _make_criteria("自定义检查", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is True


@pytest.mark.asyncio
async def test_assertion_custom_checker_false() -> None:
    """custom 类型 + 返回 False 的检查器应未通过。"""
    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(
            kind="custom", custom_checker=lambda: False
        )
    )
    criteria = _make_criteria("自定义检查", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is False


@pytest.mark.asyncio
async def test_assertion_custom_checker_exception() -> None:
    """custom 检查器抛异常应未通过，证据含异常信息。"""
    def _raise() -> bool:
        raise ValueError("检查出错")

    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(
            kind="custom", custom_checker=_raise
        )
    )
    criteria = _make_criteria("自定义检查", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is False
    assert "异常" in result.evidence


@pytest.mark.asyncio
async def test_assertion_custom_no_checker() -> None:
    """custom 类型但无检查器应未通过。"""
    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(kind="custom")
    )
    criteria = _make_criteria("自定义检查", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is False
    assert "无自定义检查器" in result.evidence


@pytest.mark.asyncio
async def test_assertion_unknown_kind() -> None:
    """未知断言类型应未通过。"""
    checker = AssertionChecker(
        assertion_provider=lambda desc: AssertionSpec(kind="unknown_kind")
    )
    criteria = _make_criteria("未知断言", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is False
    assert "未知断言类型" in result.evidence


@pytest.mark.asyncio
async def test_assertion_infer_default_returns_custom_false() -> None:
    """无 provider 时启发式推断应返回 custom（无检查器，未通过）。"""
    checker = AssertionChecker()
    criteria = _make_criteria("无法推断的描述", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is False


# ============================================================
# _is_stub_code 桩代码检测
# ============================================================


def test_is_stub_code_js_only_console_log() -> None:
    """仅含 console.log 的 JS 应判为桩代码。"""
    content = """// 游戏逻辑
console.log('游戏开始');
console.log('放置植物');
console.log('僵尸移动');
"""
    assert _is_stub_code(content, ".js") is True


def test_is_stub_code_js_only_function_declarations() -> None:
    """仅含函数声明但无实际逻辑的 JS 应判为桩代码。"""
    content = """function startGame() {
    console.log('游戏开始');
}
function placePlant() {
    console.log('放置植物');
}
"""
    assert _is_stub_code(content, ".js") is True


def test_is_stub_code_js_with_dom_operations() -> None:
    """含 DOM 操作的 JS 不应判为桩代码。"""
    content = """function startGame() {
    const board = document.getElementById('game-board');
    board.innerHTML = '<div class="plant">🌻</div>';
}
"""
    assert _is_stub_code(content, ".js") is False


def test_is_stub_code_js_with_game_loop() -> None:
    """含游戏循环的 JS 不应判为桩代码。"""
    content = """let score = 0;
const zombies = [];
function gameLoop() {
    for (const z of zombies) {
        z.x -= 1;
        if (z.x < 0) { score -= 10; }
    }
    requestAnimationFrame(gameLoop);
}
"""
    assert _is_stub_code(content, ".js") is False


def test_is_stub_code_py_only_print() -> None:
    """仅含 print 的 Python 应判为桩代码。"""
    content = """# 游戏逻辑
print('游戏开始')
print('放置植物')
print('僵尸移动')
"""
    assert _is_stub_code(content, ".py") is True


def test_is_stub_code_py_with_real_logic() -> None:
    """含实际逻辑的 Python 不应判为桩代码。"""
    content = """def attack_zombie(plant, zombie):
    zombie.health -= plant.damage
    if zombie.health <= 0:
        zombies.remove(zombie)
        score += 10
    return score
"""
    assert _is_stub_code(content, ".py") is False


def test_is_stub_code_html_empty_body() -> None:
    """body 为空或仅注释的 HTML 应判为桩代码。"""
    content = """<!DOCTYPE html>
<html>
<head><title>游戏</title></head>
<body>
<!-- 游戏内容 -->
</body>
</html>
"""
    assert _is_stub_code(content, ".html") is True


def test_is_stub_code_html_with_content() -> None:
    """含实际内容的 HTML 不应判为桩代码。"""
    content = """<!DOCTYPE html>
<html>
<head><title>植物大战僵尸</title></head>
<body>
<div id="game-board">
    <div class="plant" onclick="placePlant()">向日葵</div>
</div>
<script src="game.js"></script>
</body>
</html>
"""
    assert _is_stub_code(content, ".html") is False


def test_is_stub_code_empty_content() -> None:
    """空内容应判为桩代码。"""
    assert _is_stub_code("", ".js") is True
    assert _is_stub_code("   ", ".py") is True


# ============================================================
# _infer_from_description 启发式推断
# ============================================================


def test_assertion_infer_file_exists_with_path() -> None:
    """描述含"文件 X 存在"时应推断为 file_exists。"""
    checker = AssertionChecker()
    # 通过 _resolve_spec 测试推断逻辑
    spec = checker._infer_from_description("index.html 文件已创建")
    assert spec.kind == "file_exists"
    assert spec.path == "index.html"

    spec = checker._infer_from_description("生成了 script.js 文件")
    assert spec.kind == "file_exists"
    assert spec.path == "script.js"


def test_assertion_infer_file_contains() -> None:
    """描述含"X 包含 Y"时应推断为 file_contains。"""
    checker = AssertionChecker()
    spec = checker._infer_from_description("script.js 包含 gameLoop 函数")
    assert spec.kind == "file_contains"
    assert spec.path == "script.js"
    assert "gameLoop" in spec.pattern


def test_assertion_infer_file_not_empty() -> None:
    """描述含"X 非空"时应推断为 file_not_empty。"""
    checker = AssertionChecker()
    spec = checker._infer_from_description("index.html 非空")
    assert spec.kind == "file_not_empty"
    assert spec.path == "index.html"


def test_assertion_infer_file_has_real_logic() -> None:
    """描述含功能关键词时应推断为 file_has_real_logic。"""
    checker = AssertionChecker()
    spec = checker._infer_from_description("游戏能够加载并显示主界面")
    assert spec.kind == "file_has_real_logic"

    spec = checker._infer_from_description("植物可以攻击僵尸")
    assert spec.kind == "file_has_real_logic"

    spec = checker._infer_from_description("游戏能够记录玩家的得分")
    assert spec.kind == "file_has_real_logic"


def test_assertion_infer_unknown_returns_custom() -> None:
    """无法推断的描述应返回 custom。"""
    checker = AssertionChecker()
    spec = checker._infer_from_description("代码质量良好")
    assert spec.kind == "custom"


# ============================================================
# file_has_real_logic 验收
# ============================================================


@pytest.mark.asyncio
async def test_assertion_file_has_real_logic_passes_with_real_impl(tmp_path: Path) -> None:
    """含实际实现的 JS+HTML 文件应通过 file_has_real_logic 验收。"""
    js_file = tmp_path / "game.js"
    js_file.write_text("""function startGame() {
    const board = document.getElementById('board');
    board.style.display = 'block';
}
""", encoding="utf-8")

    # Web 项目完整性检测要求有 HTML 入口文件
    html_file = tmp_path / "index.html"
    html_file.write_text("""<!DOCTYPE html>
<html><head><title>Game</title></head>
<body><div id="board"></div>
<script src="game.js"></script>
</body></html>
""", encoding="utf-8")

    checker = AssertionChecker(workspace=str(tmp_path))
    criteria = _make_criteria("游戏能够加载并显示主界面", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is True
    assert "含实际实现的" in result.evidence


@pytest.mark.asyncio
async def test_assertion_file_has_real_logic_fails_with_stub(tmp_path: Path) -> None:
    """仅含桩代码的 JS 文件应未通过 file_has_real_logic 验收。"""
    js_file = tmp_path / "game.js"
    js_file.write_text("""function startGame() {
    console.log('游戏开始');
}
function placePlant() {
    console.log('放置植物');
}
""", encoding="utf-8")

    checker = AssertionChecker(workspace=str(tmp_path))
    criteria = _make_criteria("游戏能够加载并显示主界面", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is False
    assert "桩代码" in result.evidence


@pytest.mark.asyncio
async def test_assertion_file_has_real_logic_no_files(tmp_path: Path) -> None:
    """无代码文件时应未通过 file_has_real_logic 验收。"""
    checker = AssertionChecker(workspace=str(tmp_path))
    criteria = _make_criteria("游戏能够加载并显示主界面", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is False
    assert "未找到任何代码文件" in result.evidence


@pytest.mark.asyncio
async def test_assertion_file_has_real_logic_mixed_files(tmp_path: Path) -> None:
    """混合文件：实际实现文件占多数（>=60%）时应通过。"""
    # 桩代码文件
    stub_file = tmp_path / "stub.js"
    stub_file.write_text("console.log('stub');", encoding="utf-8")

    # 实际实现文件1
    real_file1 = tmp_path / "game.js"
    real_file1.write_text("""const board = document.getElementById('board');
board.innerHTML = '<div>game</div>';
""", encoding="utf-8")

    # 实际实现文件2（确保真实实现比例 >= 60%）
    real_file2 = tmp_path / "ui.js"
    real_file2.write_text("""const btn = document.querySelector('.start');
btn.addEventListener('click', () => {
    console.log('started');
});
""", encoding="utf-8")

    # Web 项目完整性检测要求有 HTML 入口文件
    html_file = tmp_path / "index.html"
    html_file.write_text("""<!DOCTYPE html>
<html><head><title>Game</title></head>
<body><script src="game.js"></script>
<script src="ui.js"></script>
</body></html>
""", encoding="utf-8")

    checker = AssertionChecker(workspace=str(tmp_path))
    criteria = _make_criteria("游戏能够加载并显示主界面", verifier="assertion")
    result = await checker.verify(criteria)
    assert result.passed is True
    assert "含实际实现的" in result.evidence


# ============================================================
# ManualVerifier
# ============================================================


@pytest.mark.asyncio
async def test_manual_verifier_default_not_passed() -> None:
    """未确认时 manual 验收应未通过。"""
    verifier = ManualVerifier()
    criteria = _make_criteria("人工确认", verifier="manual")
    result = await verifier.verify(criteria)
    assert result.passed is False
    assert "待人工确认" in result.evidence


@pytest.mark.asyncio
async def test_manual_verifier_mark_passed() -> None:
    """mark_passed 后 manual 验收应通过。"""
    verifier = ManualVerifier()
    verifier.mark_passed("人工确认")
    criteria = _make_criteria("人工确认", verifier="manual")
    result = await verifier.verify(criteria)
    assert result.passed is True
    assert "人工确认" in result.evidence


@pytest.mark.asyncio
async def test_manual_verifier_mark_failed() -> None:
    """mark_failed 应取消确认。"""
    verifier = ManualVerifier()
    verifier.mark_passed("人工确认")
    verifier.mark_failed("人工确认")
    criteria = _make_criteria("人工确认", verifier="manual")
    result = await verifier.verify(criteria)
    assert result.passed is False


def test_manual_verifier_is_confirmed() -> None:
    """is_confirmed 应反映确认状态。"""
    verifier = ManualVerifier()
    assert verifier.is_confirmed("a") is False
    verifier.mark_passed("a")
    assert verifier.is_confirmed("a") is True
    verifier.mark_failed("a")
    assert verifier.is_confirmed("a") is False


# ============================================================
# VerifierRegistry
# ============================================================


def test_registry_register_and_get() -> None:
    """register 后 get 应返回注册的验收器。"""
    registry = VerifierRegistry()
    mock = _MockVerifier()
    registry.register("test", mock)
    assert registry.get("test") is mock


def test_registry_has() -> None:
    """has 应反映注册状态。"""
    registry = VerifierRegistry()
    assert registry.has("test") is False
    registry.register("test", _MockVerifier())
    assert registry.has("test") is True


def test_registry_unregister() -> None:
    """unregister 应移除验收器。"""
    registry = VerifierRegistry()
    registry.register("test", _MockVerifier())
    assert registry.unregister("test") is True
    assert registry.has("test") is False
    # 再次注销返回 False
    assert registry.unregister("test") is False


def test_registry_registered_types() -> None:
    """registered_types 应返回所有已注册的类型。"""
    registry = VerifierRegistry()
    assert registry.registered_types == []
    registry.register("test", _MockVerifier())
    registry.register("lint", _MockVerifier())
    types = registry.registered_types
    assert "test" in types
    assert "lint" in types


def test_registry_clear() -> None:
    """clear 应清空所有注册。"""
    registry = VerifierRegistry()
    registry.register("test", _MockVerifier())
    registry.register("lint", _MockVerifier())
    registry.clear()
    assert registry.registered_types == []


def test_registry_register_overwrites() -> None:
    """重复注册应覆盖旧验收器。"""
    registry = VerifierRegistry()
    first = _MockVerifier(evidence="first")
    second = _MockVerifier(evidence="second")
    registry.register("test", first)
    registry.register("test", second)
    assert registry.get("test") is second


# ============================================================
# AcceptanceVerifierImpl
# ============================================================


def test_acceptance_verifier_impl_sync_all_pass() -> None:
    """同步接口：所有标准通过时应标记 passed=True。"""
    registry = VerifierRegistry()
    registry.register("manual", _MockVerifier(passed=True, evidence="通过"))
    verifier = AcceptanceVerifierImpl(registry)

    c1 = _make_criteria("标准1", verifier="manual")
    c2 = _make_criteria("标准2", verifier="manual")
    contract = _make_contract(c1, c2)

    verifier.verify(contract)

    assert c1.passed is True
    assert c2.passed is True
    assert c1.evidence == "通过"
    assert c2.evidence == "通过"
    assert contract.is_complete is True
    assert len(verifier.last_results) == 2


def test_acceptance_verifier_impl_sync_partial_fail() -> None:
    """同步接口：部分标准未通过时契约未完成。"""
    registry = VerifierRegistry()
    registry.register("manual", _MockVerifier(passed=True))
    # test 类型未注册 → 默认 fail_on_unknown
    verifier = AcceptanceVerifierImpl(registry)

    c1 = _make_criteria("标准1", verifier="manual")
    c2 = _make_criteria("标准2", verifier="test")
    contract = _make_contract(c1, c2)

    verifier.verify(contract)

    assert c1.passed is True
    assert c2.passed is False
    assert contract.is_complete is False


def test_acceptance_verifier_impl_unknown_verifier_fail() -> None:
    """未注册的 verifier 类型应按 fail_on_unknown 处理（默认失败）。"""
    registry = VerifierRegistry()
    verifier = AcceptanceVerifierImpl(registry, fail_on_unknown_verifier=True)

    c1 = _make_criteria("标准1", verifier="unknown_type")
    contract = _make_contract(c1)

    verifier.verify(contract)
    assert c1.passed is False
    result = verifier.last_results["标准1"]
    assert "未注册验收器" in (result.failure_reason or "")


def test_acceptance_verifier_impl_unknown_verifier_skip() -> None:
    """fail_on_unknown=False 时未注册的 verifier 应跳过（保留原状态）。"""
    registry = VerifierRegistry()
    verifier = AcceptanceVerifierImpl(registry, fail_on_unknown_verifier=False)

    # 初始 passed=True
    c1 = _make_criteria("标准1", verifier="unknown_type")
    c1.passed = True
    contract = _make_contract(c1)

    verifier.verify(contract)
    # 跳过：保留 passed=True
    assert c1.passed is True
    result = verifier.last_results["标准1"]
    assert "跳过" in result.evidence


def test_acceptance_verifier_impl_handles_exception() -> None:
    """验收器抛异常应转为未通过结果。"""
    registry = VerifierRegistry()
    registry.register(
        "manual",
        _MockVerifier(raise_error=RuntimeError("验收器内部错误")),
    )
    verifier = AcceptanceVerifierImpl(registry)

    c1 = _make_criteria("标准1", verifier="manual")
    contract = _make_contract(c1)

    verifier.verify(contract)
    assert c1.passed is False
    result = verifier.last_results["标准1"]
    assert "RuntimeError" in (result.failure_reason or "")
    assert "验收器内部错误" in (result.failure_reason or "")


def test_acceptance_verifier_impl_empty_contract() -> None:
    """空契约（无验收标准）应无错完成 verify。"""
    registry = VerifierRegistry()
    registry.register("manual", _MockVerifier())
    verifier = AcceptanceVerifierImpl(registry)

    contract = _make_contract()
    verifier.verify(contract)
    assert verifier.last_results == {}
    # 空契约按 TaskContract.is_complete 定义为未完成
    assert contract.is_complete is False


@pytest.mark.asyncio
async def test_acceptance_verifier_impl_async_all_pass() -> None:
    """异步接口：所有标准通过时应标记 passed=True。"""
    registry = VerifierRegistry()
    registry.register("manual", _MockVerifier(passed=True, evidence="async ok"))
    verifier = AcceptanceVerifierImpl(registry)

    c1 = _make_criteria("标准1", verifier="manual")
    c2 = _make_criteria("标准2", verifier="manual")
    contract = _make_contract(c1, c2)

    results = await verifier.verify_async(contract)

    assert c1.passed is True
    assert c2.passed is True
    assert len(results) == 2
    assert results["标准1"].evidence == "async ok"


@pytest.mark.asyncio
async def test_acceptance_verifier_impl_async_unknown_verifier() -> None:
    """异步接口：未注册 verifier 应失败。"""
    registry = VerifierRegistry()
    verifier = AcceptanceVerifierImpl(registry)

    c1 = _make_criteria("标准1", verifier="unknown")
    contract = _make_contract(c1)

    results = await verifier.verify_async(contract)
    assert c1.passed is False
    assert "未注册" in (results["标准1"].failure_reason or "")


@pytest.mark.asyncio
async def test_acceptance_verifier_impl_async_handles_exception() -> None:
    """异步接口：验收器异常应转为未通过。"""
    registry = VerifierRegistry()
    registry.register(
        "manual",
        _MockVerifier(raise_error=ValueError("async error")),
    )
    verifier = AcceptanceVerifierImpl(registry)

    c1 = _make_criteria("标准1", verifier="manual")
    contract = _make_contract(c1)

    results = await verifier.verify_async(contract)
    assert c1.passed is False
    assert "ValueError" in (results["标准1"].failure_reason or "")


def test_acceptance_verifier_impl_last_results_cleared_per_call() -> None:
    """每次 verify 应清空 last_results 后重新填充。"""
    registry = VerifierRegistry()
    registry.register("manual", _MockVerifier(passed=True))
    verifier = AcceptanceVerifierImpl(registry)

    c1 = _make_criteria("第一次")
    contract1 = _make_contract(c1)
    verifier.verify(contract1)
    assert "第一次" in verifier.last_results

    c2 = _make_criteria("第二次")
    contract2 = _make_contract(c2)
    verifier.verify(contract2)
    # 第一次结果应被清空
    assert "第一次" not in verifier.last_results
    assert "第二次" in verifier.last_results


def test_acceptance_verifier_impl_registry_property() -> None:
    """registry 属性应返回内部注册表。"""
    registry = VerifierRegistry()
    verifier = AcceptanceVerifierImpl(registry)
    assert verifier.registry is registry
