"""Web 搜索工具：用 DuckDuckGo HTML 版本搜索网络信息。

设计依据：
- 风险等级 READONLY：搜索操作无副作用
- 仅依赖 Python 标准库 urllib，零额外依赖
- 异步执行用 asyncio.to_thread 包装同步网络请求，避免阻塞事件循环
- 用正则解析 HTML，不依赖 BeautifulSoup
- 网络错误时返回失败 ToolResult，不抛异常给上层
- DuckDuckGo HTML 版本不需要 API Key，适合内置工具
"""

from __future__ import annotations

import asyncio
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from src.tools.base import RiskLevel, ToolBase, ToolResult


class WebSearchTool(ToolBase):
    """Web 搜索工具：用搜索引擎搜索网络信息。

    使用 DuckDuckGo HTML 版本（不需要 API Key）。
    风险等级：READONLY。

    参数：
    - query: 搜索查询关键词（必填）
    - num: 返回结果数量，默认 5
    """

    name = "web_search"
    description = (
        "搜索互联网获取实时信息。返回搜索结果摘要和链接。"
        "适用于需要最新信息、文档查询、技术调研的场景。"
    )
    parameters_schema = {
        "query": {
            "type": "string",
            "description": "搜索查询关键词",
            "required": True,
        },
        "num": {
            "type": "integer",
            "description": "返回结果数量，默认 5",
            "required": False,
        },
    }
    risk_level = RiskLevel.READONLY

    # DuckDuckGo HTML 搜索端点（无需 API Key）
    SEARCH_URL = "https://html.duckduckgo.com/html/"
    # 默认返回结果数
    DEFAULT_NUM: int = 5
    # 请求超时（秒）
    TIMEOUT: float = 10.0
    # 模拟浏览器 User-Agent，避免被搜索引擎拒绝
    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """执行 Web 搜索。

        Args:
            args: 含 query / num 的参数 dict（已通过 validate_args 校验）。

        Returns:
            ToolResult，output 为格式化的搜索结果文本。
            网络错误时返回 failure_result。
        """
        query: str = args["query"]
        num = int(args.get("num") or self.DEFAULT_NUM)
        if num <= 0:
            num = self.DEFAULT_NUM

        # 用 asyncio.to_thread 包装同步网络请求，避免阻塞事件循环
        try:
            html = await asyncio.to_thread(self._fetch_html, query)
        except (urllib.error.URLError, OSError) as error:
            return ToolResult.failure_result(
                f"搜索请求失败：{error}",
                exit_code=1,
                query=query,
                retry_kind="transient",
            )

        results = self._parse_results(html, num)
        if not results:
            return ToolResult.success_result(
                "无搜索结果",
                query=query,
                result_count=0,
            )

        lines: list[str] = []
        for index, (title, snippet, url) in enumerate(results, start=1):
            lines.append(f"{index}. {title}")
            lines.append(f"   链接：{url}")
            if snippet:
                lines.append(f"   摘要：{snippet}")
        output = "\n".join(lines)
        return ToolResult.success_result(
            output,
            query=query,
            result_count=len(results),
        )

    def _fetch_html(self, query: str) -> str:
        """同步获取 DuckDuckGo 搜索结果 HTML。

        以 POST 方式提交查询关键词，返回 HTML 字符串。

        Args:
            query: 搜索关键词。

        Returns:
            HTML 字符串（UTF-8 解码）。
        """
        data = urllib.parse.urlencode({"q": query}).encode("utf-8")
        request = urllib.request.Request(
            self.SEARCH_URL,
            data=data,
            method="POST",
        )
        request.add_header("User-Agent", self.USER_AGENT)
        request.add_header(
            "Content-Type", "application/x-www-form-urlencoded"
        )

        with urllib.request.urlopen(request, timeout=self.TIMEOUT) as response:
            body = response.read()
        return body.decode("utf-8", errors="replace")

    def _parse_results(
        self, html: str, num: int
    ) -> list[tuple[str, str, str]]:
        """用正则解析 DuckDuckGo HTML 提取搜索结果。

        DuckDuckGo HTML 版本结果块结构：
        - 标题链接：<a class="result__a" href="...">标题文本</a>
        - 摘要：<a class="result__snippet" ...>摘要文本</a>

        href 通常为 DuckDuckGo 跳转链接（含 uddg 参数），需还原为真实 URL。

        Args:
            html: HTML 字符串。
            num: 最多返回的结果数。

        Returns:
            (title, snippet, url) 元组列表。
        """
        # 提取所有标题链接（href 与标题文本）
        link_pattern = re.compile(
            r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
            re.DOTALL,
        )
        # 提取所有摘要文本
        snippet_pattern = re.compile(
            r'<a[^>]+class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>',
            re.DOTALL,
        )

        links = link_pattern.findall(html)
        snippets = snippet_pattern.findall(html)

        results: list[tuple[str, str, str]] = []
        for index, (raw_url, raw_title) in enumerate(links):
            if len(results) >= num:
                break
            url = self._resolve_url(raw_url)
            title = self._clean_html(raw_title)
            if not title:
                continue
            snippet = ""
            if index < len(snippets):
                snippet = self._clean_html(snippets[index])
            results.append((title, snippet, url))
        return results

    @staticmethod
    def _resolve_url(raw_url: str) -> str:
        """解析 DuckDuckGo 跳转链接，还原真实 URL。

        DuckDuckGo HTML 版本的 href 形如：
        //duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com&rut=...
        需要提取 uddg 参数并解码得到真实 URL。

        Args:
            raw_url: 原始 href。

        Returns:
            还原后的真实 URL，无法解析时返回原值（补全协议头）。
        """
        if not raw_url:
            return raw_url
        # 尝试解析 uddg 跳转参数
        parsed = urllib.parse.urlparse(raw_url)
        if parsed.query:
            params = urllib.parse.parse_qs(parsed.query)
            uddg_list = params.get("uddg")
            if uddg_list:
                return urllib.parse.unquote(uddg_list[0])
        # 非跳转链接：补全协议相对路径
        if raw_url.startswith("//"):
            return "https:" + raw_url
        return raw_url

    @staticmethod
    def _clean_html(text: str) -> str:
        """移除 HTML 标签与常见实体，保留纯文本。

        Args:
            text: 含 HTML 标签的字符串。

        Returns:
            纯文本字符串（压缩多余空白）。
        """
        # 移除所有 HTML 标签
        no_tags = re.sub(r"<[^>]+>", "", text)
        # 解码常见 HTML 实体
        no_tags = no_tags.replace("&amp;", "&").replace("&lt;", "<")
        no_tags = no_tags.replace("&gt;", ">").replace("&quot;", '"')
        no_tags = no_tags.replace("&#39;", "'").replace("&nbsp;", " ")
        # 压缩连续空白
        return re.sub(r"\s+", " ", no_tags).strip()
