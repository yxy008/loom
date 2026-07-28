"""Web 抓取工具测试用例。

覆盖 src/tools/web_fetch.py 的主要功能：
- WebFetchTool.name / risk_level
- validate_args：缺 url 抛异常；url 不以 http:// 或 https:// 开头抛异常
- _clean_html：移除 script/style 块；移除注释；块级标签转换行；
  移除标签；解码实体；压缩空白
- execute：网络错误返回失败；成功返回清理后文本；超长截断
- mock 网络请求，不真实联网
"""

from __future__ import annotations

import urllib.error

import pytest

from src.tools.base import ParameterValidationError, RiskLevel
from src.tools.web_fetch import WebFetchTool


# ============================================================
# 基本属性测试
# ============================================================


def test_web_fetch_tool_name() -> None:
    """工具名应为 web_fetch。"""
    assert WebFetchTool.name == "web_fetch"


def test_web_fetch_tool_risk_level_is_readonly() -> None:
    """风险等级应为 READONLY。"""
    assert WebFetchTool.risk_level == RiskLevel.READONLY


# ============================================================
# validate_args 测试
# ============================================================


def test_validate_args_passes_with_http_url() -> None:
    """http:// 开头的 url 应通过校验。"""
    tool = WebFetchTool()
    tool.validate_args({"url": "http://example.com"})


def test_validate_args_passes_with_https_url() -> None:
    """https:// 开头的 url 应通过校验。"""
    tool = WebFetchTool()
    tool.validate_args({"url": "https://example.com/path"})


def test_validate_args_fails_when_url_missing() -> None:
    """缺 url 应抛 ParameterValidationError。"""
    tool = WebFetchTool()
    with pytest.raises(ParameterValidationError, match="url"):
        tool.validate_args({})


def test_validate_args_fails_when_url_not_http() -> None:
    """url 非 http/https 协议应抛 ParameterValidationError。"""
    tool = WebFetchTool()
    with pytest.raises(ParameterValidationError, match="http"):
        tool.validate_args({"url": "ftp://example.com"})


def test_validate_args_fails_when_url_is_file_protocol() -> None:
    """file:// 协议应抛 ParameterValidationError。"""
    tool = WebFetchTool()
    with pytest.raises(ParameterValidationError, match="http"):
        tool.validate_args({"url": "file:///etc/passwd"})


def test_validate_args_fails_when_url_plain_string() -> None:
    """非协议开头的 url 应抛 ParameterValidationError。"""
    tool = WebFetchTool()
    with pytest.raises(ParameterValidationError, match="http"):
        tool.validate_args({"url": "example.com"})


# ============================================================
# _clean_html 测试
# ============================================================


def test_clean_html_removes_script_block() -> None:
    """应移除 script 块（含内容）。"""
    html = "<p>文本</p><script>alert('x')</script><p>更多</p>"
    result = WebFetchTool._clean_html(html)

    assert "alert" not in result
    assert "文本" in result
    assert "更多" in result


def test_clean_html_removes_style_block() -> None:
    """应移除 style 块（含内容）。"""
    html = "<style>body { color: red; }</style><p>文本</p>"
    result = WebFetchTool._clean_html(html)

    assert "color" not in result
    assert "red" not in result
    assert "文本" in result


def test_clean_html_removes_comments() -> None:
    """应移除 HTML 注释。"""
    html = "<p>可见</p><!-- 这是注释 --><p>内容</p>"
    result = WebFetchTool._clean_html(html)

    assert "这是注释" not in result
    assert "可见" in result
    assert "内容" in result


def test_clean_html_block_tags_insert_newline() -> None:
    """块级标签闭合处应插入换行。"""
    html = "<p>段落1</p><p>段落2</p>"
    result = WebFetchTool._clean_html(html)

    assert "段落1" in result
    assert "段落2" in result
    assert "\n" in result


def test_clean_html_br_inserts_newline() -> None:
    """<br> 标签应转为换行。"""
    html = "行1<br>行2<br/>行3"
    result = WebFetchTool._clean_html(html)

    assert "行1" in result
    assert "行2" in result
    assert "行3" in result
    assert "\n" in result


def test_clean_html_decodes_entities() -> None:
    """应解码常见 HTML 实体。"""
    html = "a &amp; b &lt; c &gt; d &quot; e &#39; f &nbsp; g"
    result = WebFetchTool._clean_html(html)

    assert "a & b" in result
    assert "b < c" in result
    assert "c > d" in result
    assert '"' in result
    assert "'" in result


def test_clean_html_compresses_whitespace() -> None:
    """应压缩水平空白与多余空行。"""
    html = "<p>多个    空格</p>\n\n\n\n<p>段落</p>"
    result = WebFetchTool._clean_html(html)

    # 多个空格应压缩为单个
    assert "    " not in result
    # 多个空行应压缩为最多两个换行
    assert "\n\n\n" not in result


def test_clean_html_strips_leading_trailing() -> None:
    """应去除首尾空白。"""
    html = "  <p>内容</p>  "
    result = WebFetchTool._clean_html(html)

    assert result == "内容"


def test_clean_html_handles_empty_input() -> None:
    """空输入应返回空字符串。"""
    assert WebFetchTool._clean_html("") == ""


# ============================================================
# execute 测试
# ============================================================


@pytest.mark.asyncio
async def test_execute_network_error_returns_failure(monkeypatch) -> None:
    """网络错误时应返回 failure_result。"""
    tool = WebFetchTool()

    def _raise_url_error(url: str) -> str:
        raise urllib.error.URLError("连接失败")

    monkeypatch.setattr(tool, "_fetch_url", _raise_url_error)

    result = await tool.execute({"url": "https://example.com"})

    assert result.success is False
    assert "抓取网页失败" in result.error
    assert result.metadata.get("url") == "https://example.com"


@pytest.mark.asyncio
async def test_execute_success_returns_cleaned_text(monkeypatch) -> None:
    """成功时应返回清理后的文本。"""
    tool = WebFetchTool()
    raw_html = (
        "<html><body>"
        "<script>var x=1;</script>"
        "<h1>标题</h1>"
        "<p>段落内容</p>"
        "</body></html>"
    )

    monkeypatch.setattr(tool, "_fetch_url", lambda url: raw_html)

    result = await tool.execute({"url": "https://example.com"})

    assert result.success is True
    assert "标题" in result.output
    assert "段落内容" in result.output
    assert "var x" not in result.output
    assert result.metadata.get("url") == "https://example.com"
    assert result.metadata.get("truncated") is False


@pytest.mark.asyncio
async def test_execute_truncates_long_content(monkeypatch) -> None:
    """超长内容应被截断并标记 truncated=True。"""
    tool = WebFetchTool()
    long_text = "内容" * 5000  # 远超默认 max_length

    monkeypatch.setattr(tool, "_fetch_url", lambda url: long_text)

    result = await tool.execute(
        {"url": "https://example.com", "max_length": 100}
    )

    assert result.success is True
    assert len(result.output) <= 100
    assert result.metadata.get("truncated") is True


@pytest.mark.asyncio
async def test_execute_oserror_returns_failure(monkeypatch) -> None:
    """OSError 也应返回 failure_result。"""
    tool = WebFetchTool()

    def _raise_os_error(url: str) -> str:
        raise OSError("系统错误")

    monkeypatch.setattr(tool, "_fetch_url", _raise_os_error)

    result = await tool.execute({"url": "https://example.com"})

    assert result.success is False


@pytest.mark.asyncio
async def test_execute_default_max_length(monkeypatch) -> None:
    """未指定 max_length 时应使用默认值。"""
    tool = WebFetchTool()
    short_text = "短内容"

    monkeypatch.setattr(tool, "_fetch_url", lambda url: short_text)

    result = await tool.execute({"url": "https://example.com"})

    assert result.success is True
    assert result.output == "短内容"
    assert result.metadata.get("length") == len("短内容")


@pytest.mark.asyncio
async def test_execute_negative_max_length_uses_default(monkeypatch) -> None:
    """max_length <= 0 时应使用默认值。"""
    tool = WebFetchTool()
    short_text = "内容"

    monkeypatch.setattr(tool, "_fetch_url", lambda url: short_text)

    result = await tool.execute(
        {"url": "https://example.com", "max_length": -1}
    )

    assert result.success is True
    assert result.output == "内容"
