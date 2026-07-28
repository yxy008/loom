"""Web 抓取工具：获取指定 URL 的网页内容。

设计依据：
- 风险等级 READONLY：只读取网页内容，无副作用
- 仅依赖 Python 标准库 urllib，零额外依赖
- 异步执行用 asyncio.to_thread 包装同步网络请求，避免阻塞事件循环
- HTML 清理用正则，不依赖 BeautifulSoup
- URL 协议校验：必须 http:// 或 https:// 开头，避免 file:// 等协议
- 网络错误时返回失败 ToolResult，不抛异常给上层
"""

from __future__ import annotations

import asyncio
import re
import urllib.error
import urllib.request
from typing import Any

from src.tools.base import (
    ParameterValidationError,
    RiskLevel,
    ToolBase,
    ToolResult,
)


class WebFetchTool(ToolBase):
    """Web 抓取工具：获取指定 URL 的网页内容。

    获取网页后转为纯文本返回（移除 script/style/HTML 标签）。
    风险等级：READONLY。

    参数：
    - url: 要抓取的 URL（必填，必须 http:// 或 https:// 开头）
    - max_length: 返回内容最大字符数，默认 5000
    """

    name = "web_fetch"
    description = (
        "获取指定 URL 的网页内容，转为文本返回。"
        "适用于读取文档、API 响应、网页内容。"
    )
    parameters_schema = {
        "url": {
            "type": "string",
            "description": "要抓取的 URL（必须 http:// 或 https:// 开头）",
            "required": True,
        },
        "max_length": {
            "type": "integer",
            "description": "返回内容最大字符数，默认 5000",
            "required": False,
        },
    }
    risk_level = RiskLevel.READONLY

    # 默认最大字符数
    DEFAULT_MAX_LENGTH: int = 5000
    # 请求超时（秒）
    TIMEOUT: float = 15.0
    # 模拟浏览器 User-Agent，避免被部分站点拒绝
    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )

    def validate_args(self, args: dict[str, Any]) -> None:
        """校验 URL 协议合法性。

        在基类 type / required 校验之上追加：url 必须以 http:// 或 https:// 开头，
        避免 file:// 等本地协议带来的安全风险。

        Args:
            args: 待校验的参数 dict。

        Raises:
            ParameterValidationError: URL 协议非法时。
        """
        super().validate_args(args)
        url = str(args.get("url") or "")
        if not (url.startswith("http://") or url.startswith("https://")):
            raise ParameterValidationError(
                "参数 'url' 必须以 http:// 或 https:// 开头"
            )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        """抓取网页内容并转为文本。

        Args:
            args: 含 url / max_length 的参数 dict（已通过 validate_args 校验）。

        Returns:
            ToolResult，output 为清理后的网页文本（截断到 max_length）。
            网络错误时返回 failure_result。
        """
        url: str = args["url"]
        max_length = int(args.get("max_length") or self.DEFAULT_MAX_LENGTH)
        if max_length <= 0:
            max_length = self.DEFAULT_MAX_LENGTH

        # 用 asyncio.to_thread 包装同步网络请求，避免阻塞事件循环
        try:
            raw = await asyncio.to_thread(self._fetch_url, url)
        except (urllib.error.URLError, OSError) as error:
            return ToolResult.failure_result(
                f"抓取网页失败：{error}",
                exit_code=1,
                url=url,
                retry_kind="transient",
            )

        text = self._clean_html(raw)
        if len(text) > max_length:
            text = text[:max_length]
            truncated = True
        else:
            truncated = False

        return ToolResult.success_result(
            text,
            url=url,
            length=len(text),
            truncated=truncated,
        )

    def _fetch_url(self, url: str) -> str:
        """同步获取 URL 内容。

        Args:
            url: 目标 URL。

        Returns:
            原始 HTML 字符串（按响应头声明的编码解码，回退 UTF-8）。
        """
        request = urllib.request.Request(url, method="GET")
        request.add_header("User-Agent", self.USER_AGENT)

        with urllib.request.urlopen(request, timeout=self.TIMEOUT) as response:
            body = response.read()
        # 优先用响应头声明的编码，回退 UTF-8
        encoding = "utf-8"
        charset = response.headers.get_content_charset()
        if charset:
            encoding = charset
        return body.decode(encoding, errors="replace")

    @staticmethod
    def _clean_html(html: str) -> str:
        """清理 HTML：移除 script/style/HTML 标签，保留纯文本。

        处理步骤：
        1. 移除 <script> 与 <style> 块（含内容）
        2. 移除 HTML 注释
        3. 把块级标签（p/div/li/h1-6/tr/br）转为换行，保留文本结构
        4. 移除其余 HTML 标签
        5. 解码常见 HTML 实体
        6. 压缩多余空白

        Args:
            html: 原始 HTML 字符串。

        Returns:
            清理后的纯文本字符串。
        """
        # 移除 script 与 style 块（含内容）
        text = re.sub(
            r"<script[^>]*>.*?</script>",
            "",
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        text = re.sub(
            r"<style[^>]*>.*?</style>",
            "",
            text,
            flags=re.DOTALL | re.IGNORECASE,
        )
        # 移除 HTML 注释
        text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
        # 块级标签闭合处插入换行，保留可读结构
        text = re.sub(
            r"</(p|div|li|h[1-6]|tr|br)>",
            "\n",
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
        # 移除其余 HTML 标签
        text = re.sub(r"<[^>]+>", "", text)
        # 解码常见 HTML 实体
        text = text.replace("&amp;", "&").replace("&lt;", "<")
        text = text.replace("&gt;", ">").replace("&quot;", '"')
        text = text.replace("&#39;", "'").replace("&nbsp;", " ")
        # 压缩水平空白与多余空行
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()
