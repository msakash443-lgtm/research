"""Web page → Markdown extraction powered by Crawl4AI.

Crawl4AI is the primary extraction engine (installed as a dependency).
A lightweight urllib fallback exists for environments where Crawl4AI's
browser dependency is not set up.

Usage::

    crawler = WebCrawler()
    result = await crawler.crawl("https://arxiv.org/abs/2301.00001")
    print(result.markdown)
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.request import Request

from arc_retrieval.web._ssrf import check_url_ssrf, read_capped, safe_urlopen

logger = logging.getLogger(__name__)


@dataclass
class CrawlResult:
    """Result of crawling a single URL."""

    url: str
    markdown: str = ""
    title: str = ""
    success: bool = False
    error: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    elapsed_seconds: float = 0.0

    @property
    def has_content(self) -> bool:
        return bool(self.markdown and len(self.markdown.strip()) > 50)


class WebCrawler:
    """Web page → Markdown crawler powered by Crawl4AI.

    Parameters
    ----------
    timeout:
        Request timeout in seconds.
    max_content_length:
        Maximum content length in characters (truncate beyond this).
    max_download_bytes:
        Maximum raw response size for the urllib fallback; larger pages fail.
    """

    def __init__(
        self,
        *,
        timeout: int = 30,
        max_content_length: int = 50_000,
        max_download_bytes: int = 5_000_000,
        user_agent: str = "ResearchClaw/0.5 (Academic Research Bot)",
    ) -> None:
        self.timeout = timeout
        self.max_content_length = max_content_length
        self.max_download_bytes = max_download_bytes
        self.user_agent = user_agent

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def crawl(self, url: str) -> CrawlResult:
        """Crawl a URL and return Markdown content (async)."""
        err = check_url_ssrf(url)
        if err:
            return CrawlResult(url=url, success=False, error=err, elapsed_seconds=0.0)
        t0 = time.monotonic()
        try:
            return await self._crawl_with_crawl4ai(url, t0)
        except Exception:  # noqa: BLE001
            logger.debug("Crawl4AI failed, trying urllib fallback")
            try:
                return self._crawl_with_urllib(url, t0)
            except Exception as exc2:  # noqa: BLE001
                elapsed = time.monotonic() - t0
                logger.warning("All crawl backends failed")
                return CrawlResult(url=url, success=False, error=str(exc2), elapsed_seconds=elapsed)

    def crawl_sync(self, url: str) -> CrawlResult:
        """Synchronous crawl — tries Crawl4AI via asyncio.run, falls back to urllib."""
        err = check_url_ssrf(url)
        if err:
            return CrawlResult(url=url, success=False, error=err, elapsed_seconds=0.0)
        t0 = time.monotonic()
        try:
            return asyncio.run(self._crawl_with_crawl4ai(url, t0))
        except Exception:  # noqa: BLE001
            try:
                return self._crawl_with_urllib(url, t0)
            except Exception as exc:  # noqa: BLE001
                elapsed = time.monotonic() - t0
                return CrawlResult(url=url, success=False, error=str(exc), elapsed_seconds=elapsed)

    async def crawl_many(self, urls: list[str]) -> list[CrawlResult]:
        """Crawl multiple URLs using Crawl4AI's async engine."""
        results = []
        try:
            from crawl4ai import AsyncWebCrawler, CrawlerRunConfig, BrowserConfig

            browser_config = BrowserConfig(headless=True)
            run_config = CrawlerRunConfig(
                word_count_threshold=10,
                excluded_tags=["nav", "footer", "header", "sidebar"],
                remove_overlay_elements=True,
            )

            async with AsyncWebCrawler(config=browser_config) as crawler:
                for url in urls:
                    err = check_url_ssrf(url)
                    if err:
                        results.append(CrawlResult(url=url, success=False, error=err, elapsed_seconds=0.0))
                        continue
                    t0 = time.monotonic()
                    try:
                        raw = await crawler.arun(url=url, config=run_config)
                        elapsed = time.monotonic() - t0
                        error = self._crawl4ai_response_error(raw)
                        if error:
                            results.append(CrawlResult(
                                url=url, success=False, error=error, elapsed_seconds=elapsed,
                            ))
                        elif raw.success:
                            md = self._extract_markdown(raw)
                            results.append(CrawlResult(
                                url=url, markdown=md,
                                title=getattr(raw, "title", "") or "",
                                success=True, elapsed_seconds=elapsed,
                                metadata=raw.metadata if hasattr(raw, "metadata") and raw.metadata else {},
                            ))
                        else:
                            results.append(CrawlResult(
                                url=url, success=False,
                                error=getattr(raw, "error_message", "crawl failed"),
                                elapsed_seconds=elapsed,
                            ))
                    except Exception as exc:  # noqa: BLE001
                        elapsed = time.monotonic() - t0
                        results.append(CrawlResult(url=url, success=False, error=str(exc), elapsed_seconds=elapsed))
        except ImportError:
            # Crawl4AI browser not set up — use urllib for each
            for url in urls:
                err = check_url_ssrf(url)
                if err:
                    results.append(CrawlResult(url=url, success=False, error=err, elapsed_seconds=0.0))
                    continue
                t0 = time.monotonic()
                try:
                    results.append(self._crawl_with_urllib(url, t0))
                except Exception as exc:  # noqa: BLE001
                    elapsed = time.monotonic() - t0
                    results.append(CrawlResult(url=url, success=False, error=str(exc), elapsed_seconds=elapsed))
        return results

    # ------------------------------------------------------------------
    # Crawl4AI backend (primary)
    # ------------------------------------------------------------------

    async def _crawl_with_crawl4ai(self, url: str, t0: float) -> CrawlResult:
        """Use Crawl4AI for high-quality extraction."""
        from crawl4ai import AsyncWebCrawler, CrawlerRunConfig, BrowserConfig

        browser_config = BrowserConfig(headless=True)
        run_config = CrawlerRunConfig(
            word_count_threshold=10,
            excluded_tags=["nav", "footer", "header", "sidebar"],
            remove_overlay_elements=True,
        )

        async with AsyncWebCrawler(config=browser_config) as crawler:
            raw = await crawler.arun(url=url, config=run_config)

        elapsed = time.monotonic() - t0
        error = self._crawl4ai_response_error(raw)
        if error:
            return CrawlResult(url=url, success=False, error=error, elapsed_seconds=elapsed)
        if raw.success:
            md = self._extract_markdown(raw)
            return CrawlResult(
                url=url, markdown=md,
                title=getattr(raw, "title", "") or "",
                success=True, elapsed_seconds=elapsed,
                metadata=raw.metadata if hasattr(raw, "metadata") and raw.metadata else {},
            )
        return CrawlResult(
            url=url, success=False,
            error=getattr(raw, "error_message", "Unknown crawl4ai error"),
            elapsed_seconds=elapsed,
        )

    @staticmethod
    def _crawl4ai_response_error(raw: Any) -> str:
        """Refuse HTTP error pages and responses redirected to a blocked URL."""
        status = getattr(raw, "status_code", None)
        if isinstance(status, int) and status >= 400:
            return f"HTTP {status}"

        # The browser follows redirects itself, so this can only refuse the
        # result after the fetch; the urllib fallback checks before each hop.
        final_url = getattr(raw, "redirected_url", None)
        if not isinstance(final_url, str) or not final_url:
            return ""
        err = check_url_ssrf(final_url)
        return f"Redirect blocked: {err}" if err else ""

    def _extract_markdown(self, raw: Any) -> str:
        """Extract markdown from a Crawl4AI result object."""
        # Crawl4AI v0.8+ uses markdown_v2.raw_markdown
        md = ""
        if hasattr(raw, "markdown_v2") and raw.markdown_v2:
            md = getattr(raw.markdown_v2, "raw_markdown", "") or ""
        if not md and hasattr(raw, "markdown"):
            md = raw.markdown or ""
        if len(md) > self.max_content_length:
            md = md[: self.max_content_length] + "\n\n[... truncated]"
        return md

    # ------------------------------------------------------------------
    # urllib fallback (lightweight, no browser needed)
    # ------------------------------------------------------------------

    def _crawl_with_urllib(self, url: str, t0: float) -> CrawlResult:
        """Lightweight fallback: fetch HTML and strip tags."""
        req = Request(url, headers={"User-Agent": self.user_agent})
        resp = safe_urlopen(req, timeout=self.timeout)
        try:
            content_type = resp.headers.get("Content-Type", "")
            media_type = content_type.partition(";")[0].strip().lower()
            is_json = media_type in {"application/json", "application/ld+json"}
            if media_type and not (media_type.startswith("text/") or media_type == "application/xhtml+xml" or is_json):
                # Not a page (e.g. a PDF at a URL without ".pdf"): nothing to read, so keep the search
                # snippet. Not a crawl failure, which would stop synthesis.
                return CrawlResult(url=url, success=True, elapsed_seconds=time.monotonic() - t0)
            raw = read_capped(resp, self.max_download_bytes)
        finally:
            resp.close()

        encoding = "utf-8"
        if "charset=" in content_type:
            encoding = content_type.split("charset=")[-1].split(";")[0].strip()
        html = raw.decode(encoding, errors="replace")

        title_match = None if is_json else re.search(r"<title[^>]*>(.*?)</title>", html, re.DOTALL | re.IGNORECASE)
        title = title_match.group(1).strip() if title_match else ""

        # JSON is not markup: stripping "tags" would delete the text between "<" and ">", as in "p < 0.05 and x > 2".
        markdown = html.strip() if is_json else self._html_to_markdown(html)
        if len(markdown) > self.max_content_length:
            markdown = markdown[: self.max_content_length] + "\n\n[... truncated]"

        elapsed = time.monotonic() - t0
        return CrawlResult(
            url=url, markdown=markdown, title=title,
            success=bool(markdown.strip()), elapsed_seconds=elapsed,
        )

    @staticmethod
    def _html_to_markdown(html: str) -> str:
        """Best-effort HTML → Markdown conversion via regex."""
        text = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", "", html, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<h1[^>]*>(.*?)</h1>", r"\n# \1\n", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<h2[^>]*>(.*?)</h2>", r"\n## \1\n", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<h3[^>]*>(.*?)</h3>", r"\n### \1\n", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<li[^>]*>(.*?)</li>", r"\n- \1", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<p[^>]*>(.*?)</p>", r"\n\1\n", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<a[^>]*href=[\"']([^\"']*)[\"'][^>]*>(.*?)</a>", r"[\2](\1)", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "", text)
        import html as _html
        text = _html.unescape(text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        text = re.sub(r" {2,}", " ", text)
        return text.strip()
