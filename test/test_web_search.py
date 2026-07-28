"""Web 搜索工具测试用例。

覆盖 src/tools/web_search.py 的主要功能：
- WebSearchTool.name / risk_level
- validate_args：缺 query 抛异常
- _resolve_url：uddg 参数解析；// 开头补 https:；普通 URL 原样返回
- _clean_html：移除标签；解码实体；压缩空白
- _parse_results：从 HTML 提取标题/摘要/链接
- execute：网络错误返回 failure_result（mock _fetch_html 抛 URLError）
- 不真实联网，mock 网络请求
"""

from __future__ import annotations

import urllib.error

import pytest

from src.tools.base import ParameterValidationError, RiskLevel
from src.tools.web_search import WebSearchTool


# ============================================================
# 基本属性测试
# ============================================================


def test_web_search_tool_name() -> None:
    """工具名应为 web_search。"""
    assert WebSearchTool.name == "web_search"


def test_web_search_tool_risk_level_is_readonly() -> None:
    """风险等级应为 READONLY。"""
    assert WebSearchTool.risk_level == RiskLevel.READONLY


# ============================================================
# validate_args 测试
# ============================================================


def test_validate_args_passes_with_query() -> None:
    """提供 query 应通过校验。"""
    tool = WebSearchTool()
    tool.validate_args({"query": "Python 测试"})


def test_validate_args_fails_when_query_missing() -> None:
    """缺 query 应抛 ParameterValidationError。"""
    tool = WebSearchTool()
    with pytest.raises(ParameterValidationError, match="query"):
        tool.validate_args({})


def test_validate_args_fails_when_query_none() -> None:
    """query 为 None 应抛 ParameterValidationError。"""
    tool = WebSearchTool()
    with pytest.raises(ParameterValidationError, match="query"):
        tool.validate_args({"query": None})


# ============================================================
# _resolve_url 测试
# ============================================================


def test_resolve_url_extracts_uddg_parameter() -> None:
    """含 uddg 参数的跳转链接应解析出真实 URL。"""
    raw = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com&rut=abc"
    result = WebSearchTool._resolve_url(raw)

    assert result == "https://example.com"


def test_resolve_url_decodes_encoded_uddg() -> None:
    """uddg 参数应被 URL 解码。"""
    raw = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpath%3Fq%3D1"
    result = WebSearchTool._resolve_url(raw)

    assert result == "https://example.com/path?q=1"


def test_resolve_url_prepends_https_for_protocol_relative() -> None:
    """以 // 开头的协议相对路径应补全 https:。"""
    result = WebSearchTool._resolve_url("//example.com/path")

    assert result == "https://example.com/path"


def test_resolve_url_returns_plain_url_as_is() -> None:
    """普通 URL 应原样返回。"""
    url = "https://example.com/page"
    result = WebSearchTool._resolve_url(url)

    assert result == url


def test_resolve_url_returns_empty_for_empty_input() -> None:
    """空字符串应返回空。"""
    assert WebSearchTool._resolve_url("") == ""


def test_resolve_url_handles_url_without_query() -> None:
    """无 query 的 URL 应原样返回。"""
    url = "https://example.com/path"
    result = WebSearchTool._resolve_url(url)

    assert result == url


# ============================================================
# _clean_html 测试
# ============================================================


def test_clean_html_removes_tags() -> None:
    """应移除 HTML 标签。"""
    result = WebSearchTool._clean_html("<b>加粗</b>文本")

    assert result == "加粗文本"


def test_clean_html_decodes_entities() -> None:
    """应解码常见 HTML 实体。"""
    result = WebSearchTool._clean_html("a &amp; b &lt; c &gt; d &quot; e &#39; f")

    assert result == "a & b < c > d \" e ' f"


def test_clean_html_compresses_whitespace() -> None:
    """应压缩连续空白为单个空格。"""
    result = WebSearchTool._clean_html("多个    空格\t和\t制表符")

    assert result == "多个 空格 和 制表符"


def test_clean_html_handles_nbsp() -> None:
    """应把 &nbsp; 解码为空格。"""
    result = WebSearchTool._clean_html("a&nbsp;&nbsp;b")

    assert result == "a b"


def test_clean_html_strips_leading_trailing_whitespace() -> None:
    """应去除首尾空白。"""
    result = WebSearchTool._clean_html("  内容  ")

    assert result == "内容"


def test_clean_html_handles_nested_tags() -> None:
    """应处理嵌套标签。"""
    result = WebSearchTool._clean_html("<div><p>段落</p></div>")

    assert result == "段落"


# ============================================================
# _parse_results 测试
# ============================================================


def _make_search_html(title: str, snippet: str, url: str) -> str:
    """构造 DuckDuckGo 风格的搜索结果 HTML。"""
    return (
        f'<a class="result__a" href="{url}">{title}</a>'
        f'<a class="result__snippet" href="{url}">{snippet}</a>'
    )


def test_parse_results_extracts_title_snippet_url() -> None:
    """应从 HTML 提取标题、摘要与链接。"""
    html = _make_search_html(
        "Python 官网", "Python 编程语言", "//duckduckgo.com/l/?uddg=https%3A%2F%2Fpython.org"
    )
    tool = WebSearchTool()

    results = tool._parse_results(html, num=5)

    assert len(results) == 1
    title, snippet, url = results[0]
    assert title == "Python 官网"
    assert snippet == "Python 编程语言"
    assert url == "https://python.org"


def test_parse_results_respects_num_limit() -> None:
    """应限制返回结果数量。"""
    html = ""
    for i in range(5):
        html += _make_search_html(
            f"标题{i}", f"摘要{i}", f"https://example.com/{i}"
        )
    tool = WebSearchTool()

    results = tool._parse_results(html, num=3)

    assert len(results) == 3


def test_parse_results_empty_html_returns_empty() -> None:
    """空 HTML 应返回空列表。"""
    tool = WebSearchTool()

    results = tool._parse_results("", num=5)

    assert results == []


def test_parse_results_skips_empty_title() -> None:
    """标题为空（清理后）的结果应被跳过。"""
    html = '<a class="result__a" href="https://example.com"></a>'
    tool = WebSearchTool()

    results = tool._parse_results(html, num=5)

    assert results == []


def test_parse_results_cleans_html_in_title() -> None:
    """标题中的 HTML 标签应被清理。"""
    html = _make_search_html(
        "<b>加粗标题</b>", "摘要", "https://example.com"
    )
    tool = WebSearchTool()

    results = tool._parse_results(html, num=5)

    assert len(results) == 1
    assert results[0][0] == "加粗标题"


# ============================================================
# execute 测试
# ============================================================


@pytest.mark.asyncio
async def test_execute_network_error_returns_failure(monkeypatch) -> None:
    """网络错误时应返回 failure_result。"""
    tool = WebSearchTool()

    def _raise_url_error(query: str) -> str:
        raise urllib.error.URLError("网络不可达")

    monkeypatch.setattr(tool, "_fetch_html", _raise_url_error)

    result = await tool.execute({"query": "测试查询"})

    assert result.success is False
    assert "搜索请求失败" in result.error
    assert result.metadata.get("query") == "测试查询"


@pytest.mark.asyncio
async def test_execute_success_returns_formatted_results(monkeypatch) -> None:
    """成功时应返回格式化的搜索结果文本。"""
    tool = WebSearchTool()
    html = _make_search_html(
        "Python 官网", "Python 语言", "//duckduckgo.com/l/?uddg=https%3A%2F%2Fpython.org"
    )

    monkeypatch.setattr(tool, "_fetch_html", lambda query: html)

    result = await tool.execute({"query": "Python"})

    assert result.success is True
    assert "Python 官网" in result.output
    assert "python.org" in result.output
    assert "Python 语言" in result.output
    assert result.metadata.get("result_count") == 1
    assert result.metadata.get("query") == "Python"


@pytest.mark.asyncio
async def test_execute_no_results_returns_empty_message(monkeypatch) -> None:
    """无搜索结果时应返回"无搜索结果"。"""
    tool = WebSearchTool()

    monkeypatch.setattr(tool, "_fetch_html", lambda query: "")

    result = await tool.execute({"query": "无匹配查询"})

    assert result.success is True
    assert "无搜索结果" in result.output
    assert result.metadata.get("result_count") == 0


@pytest.mark.asyncio
async def test_execute_oserror_returns_failure(monkeypatch) -> None:
    """OSError 也应返回 failure_result。"""
    tool = WebSearchTool()

    def _raise_os_error(query: str) -> str:
        raise OSError("系统错误")

    monkeypatch.setattr(tool, "_fetch_html", _raise_os_error)

    result = await tool.execute({"query": "查询"})

    assert result.success is False
