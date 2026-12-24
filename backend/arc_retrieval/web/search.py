"""Web search powered by Tavily AI Search API.

Tavily is the primary search engine (installed as a dependency).
A DuckDuckGo HTML scrape fallback exists for when no API key is set.

Usage::

    client = WebSearchClient(api_key="tvly-...")
    results = client.search("knowledge distillation survey 2024")
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote_plus
from urllib.request import Request

from arc_retrieval.web._ssrf import read_capped, safe_urlopen

logger = logging.getLogger(__name__)

# Cap on the DuckDuckGo results page (it is normally well under 100 KB).
DDG_MAX_BYTES = 2 * 1024 * 1024
_DDG_NO_RESULTS = re.compile(
    r"""\bclass\s*=\s*["'][^"']*(?<![^\s"'])(?:no-results|no-results__message|result--no-result)(?=[\s"'])""",
    re.IGNORECASE,
)


@dataclass
class SearchResult:
    """A single web search result."""

    title: str
    url: str
    snippet: str = ""
    content: str = ""
    score: float = 0.0
    source: str = ""  # "tavily" | "duckduckgo"

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet,
            "content": self.content,
            "score": self.score,
            "source": self.source,
        }


@dataclass
class WebSearchResponse:
    """Response from a web search query."""

    query: str
    results: list[SearchResult] = field(default_factory=list)
    answer: str = ""  # Tavily can provide a direct AI answer
    elapsed_seconds: float = 0.0
    source: str = ""  # "tavily" | "duckduckgo"
    failed: bool = False

    @property
    def has_results(self) -> bool:
        return len(self.results) > 0


class WebSearchClient:
    """General-purpose web search client.

    Uses Tavily (installed) as primary engine. Falls back to DuckDuckGo
    HTML scraping only if no Tavily API key is available.

    Parameters
    ----------
    api_key:
        Tavily API key. Falls back to ``TAVILY_API_KEY`` env var.
    max_results:
        Default number of results per query.
    search_depth:
        Tavily search depth: "basic" or "advanced".
    include_answer:
        Whether to request Tavily's AI-generated answer.
    """

    def __init__(
        self,
        *,
        api_key: str = "",
        max_results: int = 10,
        search_depth: str = "advanced",
        include_answer: bool = True,
    ) -> None:
        self.api_key = api_key or os.environ.get("TAVILY_API_KEY", "")
        self.max_results = max_results
        self.search_depth = search_depth
        self.include_answer = include_answer

    def search(
        self,
        query: str,
        *,
        max_results: int | None = None,
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
    ) -> WebSearchResponse:
        """Search the web for a query."""
        limit = max_results or self.max_results
        t0 = time.monotonic()

        # Tavily is the primary engine
        if self.api_key:
            try:
                return self._search_tavily(query, limit, include_domains, exclude_domains, t0)
            except Exception:  # noqa: BLE001
                logger.warning("Tavily search failed, falling back to DuckDuckGo")

        try:
            return self._search_duckduckgo(query, limit, t0)
        except Exception:  # noqa: BLE001
            logger.warning("DuckDuckGo search failed")
            return WebSearchResponse(
                query=query, elapsed_seconds=time.monotonic() - t0, source="duckduckgo", failed=True,
            )

    def search_multi(
        self,
        queries: list[str],
        *,
        max_results: int | None = None,
        inter_query_delay: float = 1.0,
    ) -> Iterator[WebSearchResponse]:
        """Yield search responses with cross-query deduplication."""
        seen_urls: set[str] = set()

        for i, query in enumerate(queries):
            if i > 0:
                time.sleep(inter_query_delay)
            resp = self.search(query, max_results=max_results)
            unique_results = [r for r in resp.results if r.url not in seen_urls]
            seen_urls.update(r.url for r in unique_results)
            resp.results = unique_results
            yield resp

    # ------------------------------------------------------------------
    # Tavily backend (primary — uses installed tavily-python SDK)
    # ------------------------------------------------------------------

    def _search_tavily(
        self,
        query: str,
        limit: int,
        include_domains: list[str] | None,
        exclude_domains: list[str] | None,
        t0: float,
    ) -> WebSearchResponse:
        """Search using Tavily API (installed SDK)."""
        from tavily import TavilyClient

        client = TavilyClient(api_key=self.api_key)

        kwargs: dict[str, Any] = {
            "query": query,
            "max_results": limit,
            "search_depth": self.search_depth,
            "include_answer": self.include_answer,
        }
        if include_domains:
            kwargs["include_domains"] = include_domains
        if exclude_domains:
            kwargs["exclude_domains"] = exclude_domains

        response = client.search(**kwargs)
        elapsed = time.monotonic() - t0

        items = response.get("results")
        if not isinstance(items, list):
            raise ValueError("Unrecognized Tavily search response")
        results = []
        failed = False
        for item in items:
            if not isinstance(item, dict):
                failed = True
                continue
            url, title, content = item.get("url"), item.get("title"), item.get("content") or ""
            if not (
                isinstance(url, str) and url.strip()
                and isinstance(title, str) and title.strip()
                and isinstance(content, str)
            ):
                failed = True
                continue
            results.append(SearchResult(
                title=title,
                url=url,
                snippet=content[:500],
                content=content,
                score=item.get("score", 0.0),
                source="tavily",
            ))
        if failed and not results:
            raise ValueError("Unrecognized Tavily search results")

        return WebSearchResponse(
            query=query,
            results=results,
            answer=response.get("answer") or "",
            elapsed_seconds=elapsed,
            source="tavily",
            failed=failed,
        )

    # ------------------------------------------------------------------
    # DuckDuckGo fallback (no API key needed)
    # ------------------------------------------------------------------

    def _search_duckduckgo(
        self, query: str, limit: int, t0: float
    ) -> WebSearchResponse:
        """Fallback: scrape DuckDuckGo HTML search results."""
        encoded = quote_plus(query)
        url = f"https://html.duckduckgo.com/html/?q={encoded}"
        req = Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/120.0.0.0 Safari/537.36",
        })

        resp = safe_urlopen(req, timeout=15)
        try:
            content_type = resp.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if content_type and content_type not in {"text/html", "application/xhtml+xml"}:
                raise ValueError("Unsupported DuckDuckGo search response")
            html = read_capped(resp, DDG_MAX_BYTES).decode("utf-8", errors="replace")
        finally:
            resp.close()

        results = self._parse_ddg_html(html, limit)
        if not results and not _DDG_NO_RESULTS.search(html):
            raise ValueError("Unrecognized DuckDuckGo search response")
        elapsed = time.monotonic() - t0
        return WebSearchResponse(query=query, results=results, elapsed_seconds=elapsed, source="duckduckgo")

    @staticmethod
    def _parse_ddg_html(html: str, limit: int) -> list[SearchResult]:
        """Parse DuckDuckGo HTML results page."""
        results = []
        link_pattern = re.compile(
            r'<a[^>]*class="result__a"[^>]*href="([^"]*)"[^>]*>(.*?)</a>', re.DOTALL,
        )
        snippet_pattern = re.compile(
            r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>', re.DOTALL,
        )

        links = link_pattern.findall(html)
        snippets = snippet_pattern.findall(html)

        for i, (url, title_html) in enumerate(links[:limit]):
            title = re.sub(r"<[^>]+>", "", title_html).strip()
            snippet = re.sub(r"<[^>]+>", "", snippets[i]).strip() if i < len(snippets) else ""
            if "duckduckgo.com" in url:
                # Extract actual URL from DDG redirect: //duckduckgo.com/l/?uddg=https%3A...
                from urllib.parse import urlparse as _urlparse, parse_qs as _parse_qs, unquote as _unquote
                _parsed_ddg = _urlparse(url)
                _uddg = _parse_qs(_parsed_ddg.query).get("uddg")
                if _uddg:
                    url = _unquote(_uddg[0])
                else:
                    continue
            if url and title:
                results.append(SearchResult(title=title, url=url, snippet=snippet, source="duckduckgo"))

        return results
