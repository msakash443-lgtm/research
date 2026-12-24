"""Retrieval API auth, caps, wire outcomes, and provider failure propagation."""

from __future__ import annotations

import sys
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from arc_retrieval import retrieval_api
from arc_retrieval.retrieval_api import (
    MAX_CRAWL_URLS,
    MAX_FIELD_CHARS,
    MAX_ITEMS_PER_KIND,
    MAX_SCHOLAR_RESULTS,
    MAX_WEB_RESULTS,
    create_retrieval_app,
)
from arc_retrieval.web import agent as agent_module
from arc_retrieval.web import crawler as crawler_module
from arc_retrieval.web import pdf_extractor as pdf_module
from arc_retrieval.web import scholar as scholar_module
from arc_retrieval.web import search as search_module
from arc_retrieval.web.agent import WebSearchAgentResult
from arc_retrieval.web.crawler import CrawlResult
from arc_retrieval.web.pdf_extractor import PDFContent
from arc_retrieval.web.search import SearchResult

TOKEN = "s3cret-token-of-16+chars"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BODY = {"topic": "female labour participation"}


class FakeAgent:
    """Replaces WebSearchAgent; records constructor args and the topic searched."""

    instances: list["FakeAgent"] = []
    result: WebSearchAgentResult | None = None
    error: Exception | None = None

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.topics: list[str] = []
        FakeAgent.instances.append(self)

    def search_and_extract(self, topic):
        self.topics.append(topic)
        if FakeAgent.error:
            raise FakeAgent.error
        return FakeAgent.result or WebSearchAgentResult(topic=topic)


@pytest.fixture(autouse=True)
def fake_agent(monkeypatch):
    FakeAgent.instances, FakeAgent.result, FakeAgent.error = [], None, None
    monkeypatch.setattr(retrieval_api, "WebSearchAgent", FakeAgent)
    return FakeAgent


@pytest.fixture
def client():
    return TestClient(create_retrieval_app(TOKEN), raise_server_exceptions=False)


@pytest.fixture
def real_agent(fake_agent, monkeypatch):
    monkeypatch.setattr(retrieval_api, "WebSearchAgent", agent_module.WebSearchAgent)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setattr(search_module, "time", SimpleNamespace(
        monotonic=search_module.time.monotonic, sleep=lambda _: None,
    ))


def _response(body):
    response = BytesIO(body.encode() if isinstance(body, str) else body)
    response.headers = {}
    return response


def _ddg_hits(*urls):
    return _response("".join(f'<a class="result__a" href="{url}">{url}</a>' for url in urls))


def _assert_outcome(response, status, *failed_stages):
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == status
    assert sorted(data["failed_stages"]) == sorted(failed_stages)
    if status in {"failed", "no_hits"}:
        for key in ("web_results", "scholar_papers", "crawled_pages", "pdf_extractions"):
            assert data[key] == []
    return data


# --- auth -----------------------------------------------------------------


def test_retrieve_requires_token(client, fake_agent):
    assert client.post("/v1/retrieve", json=BODY).status_code == 401
    assert client.post("/v1/retrieve", json=BODY, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert fake_agent.instances == []  # nothing was fetched for an unauthenticated caller


def test_health_needs_no_token(client):
    assert client.get("/api/health").json() == {"status": "ok"}


@pytest.mark.parametrize("token", ["", "short", "x" * 15])
def test_service_refuses_to_start_without_a_strong_token(token, monkeypatch):
    monkeypatch.delenv("ARC_RETRIEVAL_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        create_retrieval_app(token)


def test_token_is_read_from_environment(monkeypatch):
    monkeypatch.setenv("ARC_RETRIEVAL_TOKEN", TOKEN)
    assert TestClient(create_retrieval_app()).post("/v1/retrieve", json=BODY, headers=AUTH).status_code == 200


def test_docs_endpoints_are_not_exposed(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path, headers=AUTH).status_code == 404


# --- request validation & server-side caps ----------------------------------


@pytest.mark.parametrize(
    "body",
    [{}, {"topic": "ab"}, {"topic": "x" * 2001}, {**BODY, "max_web_results": -1}, {**BODY, "max_crawl_urls": "many"}],
)
def test_invalid_requests_are_422(client, body, fake_agent):
    assert client.post("/v1/retrieve", json=body, headers=AUTH).status_code == 422
    assert fake_agent.instances == []


def test_caller_limits_are_capped_server_side(client, fake_agent):
    body = {**BODY, "max_web_results": 1000, "max_scholar_results": 1000, "max_crawl_urls": 1000}
    assert client.post("/v1/retrieve", json=body, headers=AUTH).status_code == 200
    (agent,) = fake_agent.instances
    assert agent.kwargs["max_web_results"] == MAX_WEB_RESULTS
    assert agent.kwargs["max_scholar_results"] == MAX_SCHOLAR_RESULTS
    assert agent.kwargs["max_crawl_urls"] == MAX_CRAWL_URLS
    assert agent.topics == [BODY["topic"]]


def test_smaller_caller_limits_are_respected(client, fake_agent):
    body = {**BODY, "max_web_results": 2, "max_scholar_results": 0, "max_crawl_urls": 1}
    client.post("/v1/retrieve", json=body, headers=AUTH)
    kwargs = fake_agent.instances[0].kwargs
    assert (kwargs["max_web_results"], kwargs["max_scholar_results"], kwargs["max_crawl_urls"]) == (2, 0, 1)


def test_response_items_and_fields_are_truncated(client, fake_agent):
    long = "a" * (MAX_FIELD_CHARS + 500)
    n = MAX_ITEMS_PER_KIND + 10
    fake_agent.result = WebSearchAgentResult(
        topic="t",
        web_results=[SearchResult(title=f"w{i}", url=f"https://e.test/{i}", content=long) for i in range(n)],
    )
    data = _assert_outcome(client.post("/v1/retrieve", json=BODY, headers=AUTH), "completed")
    assert len(data["web_results"]) == MAX_ITEMS_PER_KIND
    assert len(data["web_results"][0]["content"]) == MAX_FIELD_CHARS


# --- serialisation ------------------------------------------------------------


def test_unusable_rows_do_not_turn_a_no_hit_response_into_completed(client, fake_agent):
    fake_agent.result = WebSearchAgentResult(
        topic="t",
        web_results=[SearchResult(title="Paper", url=""), SearchResult(title=" ", url="https://e.test")],
        scholar_papers=[SimpleNamespace(title=" ", url="https://e.test")],
        crawled_pages=[CrawlResult(url="https://e.test/thin", markdown="tiny", success=True)],
        pdf_extractions=[PDFContent(path="not a URL", success=True)],
    )
    _assert_outcome(client.post("/v1/retrieve", json=BODY, headers=AUTH), "no_hits")


def test_missing_scholarly_is_reported_without_discarding_web_results(client, real_agent, monkeypatch):
    monkeypatch.setattr(scholar_module, "HAS_SCHOLARLY", False)
    monkeypatch.setattr(search_module, "safe_urlopen", lambda *a, **kw: _ddg_hits("https://e.test/web"))
    response = client.post("/v1/retrieve", json={**BODY, "max_crawl_urls": 0}, headers=AUTH)
    data = _assert_outcome(response, "partial", "google_scholar")
    assert data["google_scholar_status"] == "unavailable"
    assert data["scholar_papers"] == []
    assert [r["url"] for r in data["web_results"]] == ["https://e.test/web"]


def test_disabled_stages_do_not_make_requests(client, real_agent, monkeypatch):
    def unexpected_request(*args, **kwargs):
        raise AssertionError("disabled search must not contact a provider")

    monkeypatch.setattr(agent_module, "GoogleScholarClient", unexpected_request)
    monkeypatch.setattr(search_module, "safe_urlopen", unexpected_request)
    response = client.post("/v1/retrieve", json={**BODY, "max_web_results": 0, "max_scholar_results": 0}, headers=AUTH)
    data = _assert_outcome(response, "no_hits")
    assert data["google_scholar_status"] == "not_requested"


@pytest.mark.parametrize("outcome", ["no_hits", "failed", "partial", "completed"])
def test_scholarly_iterator_outcomes(client, real_agent, monkeypatch, caplog, outcome):
    def publications(query):
        if outcome in {"partial", "completed"}:
            yield {"bib": {"title": "Retained paper", "author": "Jane Smith"}, "pub_url": "https://e.test/paper"}
        if outcome != "no_hits":
            raise RuntimeError("provider detail must not leak")

    monkeypatch.setattr(scholar_module, "HAS_SCHOLARLY", True)
    monkeypatch.setattr(scholar_module, "scholarly", SimpleNamespace(search_pubs=publications))
    monkeypatch.setattr(scholar_module.GoogleScholarClient, "_rate_limit", lambda self: None)
    response = client.post("/v1/retrieve", json={
        **BODY, "max_web_results": 0, "max_scholar_results": 1 if outcome == "completed" else 5,
    }, headers=AUTH)
    failed = outcome in {"failed", "partial"}
    data = _assert_outcome(response, outcome, *(["google_scholar"] if failed else []))
    assert data["google_scholar_status"] == ("failed" if failed else "completed")
    assert [p["title"] for p in data["scholar_papers"]] == (
        ["Retained paper"] if outcome in {"partial", "completed"} else []
    )
    assert "provider detail" not in response.text
    assert "provider detail" not in caplog.text


@pytest.mark.parametrize(
    "provider_response,status",
    [("transport", "failed"), ("unsupported", "failed"), ("no_results", "no_hits")],
)
def test_duckduckgo_failure_is_distinct_from_no_hits(client, real_agent, monkeypatch, provider_response, status):
    def fetch(request, *, timeout):
        if provider_response == "transport":
            raise TimeoutError("private provider URL")
        if provider_response == "unsupported":
            return _response("<html><h1>Verify that you are human</h1></html>")
        return _response('<html><div class="results no-results__message">No results found.</div></html>')

    monkeypatch.setattr(search_module, "safe_urlopen", fetch)
    response = client.post("/v1/retrieve", json={**BODY, "max_scholar_results": 0}, headers=AUTH)
    _assert_outcome(response, status, *(["web_search"] if status == "failed" else []))
    assert "private provider URL" not in response.text


def test_web_query_failures_keep_hits_from_other_queries(client, real_agent, monkeypatch):
    first = "https://e.test/first"
    last = "https://e.test/last"
    responses = iter([_ddg_hits(first), TimeoutError(), _ddg_hits(first, last)])

    def fetch(request, *, timeout):
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(search_module, "safe_urlopen", fetch)

    async def unexpected_crawl(*args, **kwargs):
        raise AssertionError("disabled crawling must not contact a provider")

    monkeypatch.setattr(crawler_module.WebCrawler, "crawl_many", unexpected_crawl)
    response = client.post("/v1/retrieve", json={**BODY, "max_scholar_results": 0, "max_crawl_urls": 0}, headers=AUTH)
    data = _assert_outcome(response, "partial", "web_search")
    assert [r["url"] for r in data["web_results"]] == [first, last]


@pytest.mark.parametrize(
    "tavily_response, fallback_html, status, web_urls",
    [
        ({"results": []}, None, "no_hits", []),
        ({"unexpected": []}, "<h1>Failed upstream</h1>", "failed", []),
        ({"unexpected": []}, '<div class="no-results">No results found.</div>', "no_hits", []),
        ({"results": [{"title": "Paper", "url": "https://e.test/paper"}, {}]}, None, "partial", ["https://e.test/paper"]),
    ],
)
def test_tavily_empty_results_and_unsupported_responses(
    client, real_agent, monkeypatch, tavily_response, fallback_html, status, web_urls,
):
    def fallback(*args, **kwargs):
        assert fallback_html is not None
        return _response(fallback_html)

    monkeypatch.setenv("TAVILY_API_KEY", "mock-key")
    monkeypatch.setitem(sys.modules, "tavily", SimpleNamespace(
        TavilyClient=lambda **kw: SimpleNamespace(search=lambda **query: tavily_response),
    ))
    monkeypatch.setattr(search_module, "safe_urlopen", fallback)
    response = client.post("/v1/retrieve", json={**BODY, "max_scholar_results": 0, "max_crawl_urls": 0}, headers=AUTH)
    data = _assert_outcome(response, status, *(["web_search"] if status in {"failed", "partial"} else []))
    assert [r["url"] for r in data["web_results"]] == web_urls


def test_returned_crawl_and_pdf_failures_are_unique_and_do_not_discard_hits(client, real_agent, monkeypatch, caplog):
    web_url, pdf_url = "https://e.test/web", "https://e.test/paper.pdf"
    urls = [
        web_url, "https://e.test/failed", "https://e.test/unavailable",
        pdf_url, "https://e.test/invalid.pdf", "https://e.test/timeout.pdf",
    ]
    monkeypatch.setattr(search_module, "safe_urlopen", lambda *a, **kw: _ddg_hits(*urls))
    monkeypatch.setattr(crawler_module, "check_url_ssrf", lambda url: "")
    monkeypatch.setattr(pdf_module, "check_url_ssrf", lambda url: "")

    class Crawl4AI:
        def __init__(self, *, config):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def arun(self, *, url, config):
            if url == web_url:
                return SimpleNamespace(success=True, markdown="A useful section. " * 10, title="Crawled")
            if url.endswith("/unavailable"):
                return SimpleNamespace(success=True, status_code=503, markdown="Service unavailable. " * 10)
            return SimpleNamespace(success=False, error_message="private crawl detail")

    def download(request, *, timeout):
        if request.full_url.endswith("/timeout.pdf"):
            raise OSError("private download detail")
        return _response(b"paper" if request.full_url == pdf_url else b"not a PDF")

    pdf_text = "Successfully extracted content. " * 10

    class Document:
        page_count = 1
        metadata = {"title": "Extracted paper"}

        def __getitem__(self, index):
            return SimpleNamespace(get_text=lambda: pdf_text)

    def open_pdf(path):
        if Path(path).read_bytes() != b"paper":
            raise ValueError("private parse detail")
        return nullcontext(Document())

    monkeypatch.setitem(sys.modules, "crawl4ai", SimpleNamespace(
        AsyncWebCrawler=Crawl4AI, CrawlerRunConfig=SimpleNamespace, BrowserConfig=SimpleNamespace,
    ))
    monkeypatch.setattr(pdf_module, "safe_urlopen", download)
    monkeypatch.setattr(pdf_module, "HAS_FITZ", True)
    monkeypatch.setattr(pdf_module, "fitz", SimpleNamespace(open=open_pdf))
    response = client.post("/v1/retrieve", json={**BODY, "max_scholar_results": 0}, headers=AUTH)
    data = _assert_outcome(response, "partial", "crawl", "pdf_extraction")
    assert [r["url"] for r in data["web_results"]] == urls
    assert [r["url"] for r in data["crawled_pages"]] == [web_url]
    assert [(r["url"], r["text"]) for r in data["pdf_extractions"]] == [(pdf_url, pdf_text)]
    assert "private" not in response.text
    assert "private" not in caplog.text


def test_pdf_url_comes_from_path_and_failed_extractions_are_dropped(client, fake_agent):
    fake_agent.result = WebSearchAgentResult(
        topic="t",
        pdf_extractions=[
            PDFContent(path="https://e.test/a.pdf", text="body", title="A", authors=["X"], abstract="abs", success=True),
            PDFContent(path="https://e.test/bad.pdf", success=False, error="boom"),
        ],
    )
    pdfs = client.post("/v1/retrieve", json=BODY, headers=AUTH).json()["pdf_extractions"]
    assert pdfs == [
        {"url": "https://e.test/a.pdf", "title": "A", "authors": ["X"], "abstract": "abs", "text": "body", "doi": None}
    ]


def test_empty_optional_fields_become_null_and_thin_pages_are_dropped(client, fake_agent):
    fake_agent.result = WebSearchAgentResult(
        topic="t",
        scholar_papers=[SimpleNamespace(title="P", url="", authors=[], year=0, abstract="")],
        crawled_pages=[
            CrawlResult(url="https://e.test/ok", markdown="m" * 80, title="", success=True),
            CrawlResult(url="https://e.test/thin", markdown="tiny", success=True),
        ],
    )
    data = client.post("/v1/retrieve", json=BODY, headers=AUTH).json()
    assert data["scholar_papers"] == [{"title": "P", "url": None, "authors": None, "year": None, "abstract": None, "doi": None}]
    assert [c["url"] for c in data["crawled_pages"]] == ["https://e.test/ok"]
    assert data["crawled_pages"][0]["title"] is None


# --- DOI (research-main M0.2.2a) ------------------------------------------------


@pytest.mark.parametrize(
    "url,doi",
    [
        ("https://doi.org/10.1000/XYZ.123", "10.1000/xyz.123"),
        ("http://dx.doi.org/10.1000%2Fenc", "10.1000/enc"),
        ("https://onlinelibrary.wiley.com/doi/abs/10.1111/joop.12345?af=R", "10.1111/joop.12345"),
        ("https://www.tandfonline.com/doi/full/10.1080/0001.2020.1/abstract", "10.1080/0001.2020.1"),
        ("https://dl.acm.org/doi/10.1145/3290605.3300233", "10.1145/3290605.3300233"),
        ("https://link.springer.com/article/10.1007/s11135-020-01012-3", "10.1007/s11135-020-01012-3"),
        ("https://link.springer.com/chapter/10.1007/978-3-030-12345-6_5/fulltext.html", "10.1007/978-3-030-12345-6_5"),
        ("https://link.springer.com/content/pdf/10.1007/s111.pdf", "10.1007/s111"),
        # No DOI, or nothing that safely identifies this paper's DOI:
        ("https://www.sciencedirect.com/science/article/pii/S0001879120300011", None),
        ("https://x.test/paper?doi=10.1000/abc", None),
        ("https://x.test/cites/10.1000/abc", None),
        ("https://citeseerx.ist.psu.edu/viewdoc/summary?doi=10.1.1.1.1", None),
        ("https://doi.org/not-a-doi", None),
        ("javascript:alert('10.1000/x')", None),
        ("", None),
        (None, None),
    ],
)
def test_doi_is_taken_only_from_urls_that_identify_the_paper(url, doi):
    assert retrieval_api._doi_from_url(url) == doi


@pytest.mark.parametrize(
    "metadata,doi",
    [
        ({"subject": "J. Econ 12 (2020) 1-9. doi:10.1016/j.jeco.2020.01.002."}, "10.1016/j.jeco.2020.01.002"),
        ({"keywords": "labour; https://doi.org/10.1000/XYZ"}, "10.1000/xyz"),
        ({"DOI": "10.5555/abc"}, "10.5555/abc"),
        ({"subject": "two: 10.1000/a and 10.1000/b"}, None),  # ambiguous -> none
        ({"subject": "110.1000/x"}, None),
        ({"title": "10.1000/in-the-title"}, None),  # only doi/subject/keywords count
        ({}, None),
        (None, None),
    ],
)
def test_doi_from_pdf_metadata(metadata, doi):
    assert retrieval_api._doi_from_pdf_metadata(metadata) == doi


def test_response_carries_doi_for_scholar_and_pdf_items_but_never_from_body_text(client, fake_agent):
    fake_agent.result = WebSearchAgentResult(
        topic="t",
        scholar_papers=[
            SimpleNamespace(title="S", url="https://doi.org/10.1000/s1", authors=[], year=0, abstract=""),
            SimpleNamespace(title="N", url="https://x.test/p", authors=[], year=0, abstract="cites 10.1000/zzz"),
        ],
        pdf_extractions=[
            PDFContent(path="https://x.test/a.pdf", text="References: 10.9999/cited", success=True,
                       metadata={"subject": "doi:10.1000/meta"}),
            PDFContent(path="https://link.springer.com/content/pdf/10.1007/fromurl.pdf", text="t", success=True),
            PDFContent(path="https://x.test/b.pdf", text="see doi:10.9999/cited", abstract="10.9999/x", success=True),
        ],
    )
    data = client.post("/v1/retrieve", json=BODY, headers=AUTH).json()
    assert [p["doi"] for p in data["scholar_papers"]] == ["10.1000/s1", None]
    assert [d["doi"] for d in data["pdf_extractions"]] == ["10.1000/meta", "10.1007/fromurl", None]


# --- failure ----------------------------------------------------------------


def test_agent_failure_is_502_without_leaking_details(client, fake_agent):
    fake_agent.error = RuntimeError("secret internal path /srv/x")
    response = client.post("/v1/retrieve", json=BODY, headers=AUTH)
    assert response.status_code == 502
    assert response.json() == {"detail": "Retrieval failed"}
    assert "secret" not in response.text


def test_a_failed_retrieval_never_logs_the_research_topic(client, fake_agent, caplog):
    fake_agent.error = RuntimeError("boom")
    with caplog.at_level("DEBUG"):
        response = client.post("/v1/retrieve", json=BODY, headers=AUTH)
    assert response.status_code == 502
    assert "female labour participation" not in caplog.text
    assert "Retrieval failed" in caplog.text


def test_non_text_response_is_skipped_but_json_pages_are_crawled(client, real_agent, monkeypatch):
    pdf_url, page_url, json_url, ld_json_url = (
        "https://e.test/pdf/2301.00001", "https://e.test/page", "https://e.test/data", "https://e.test/linked-data",
    )
    monkeypatch.setattr(search_module, "safe_urlopen", lambda *a, **kw: _ddg_hits(pdf_url, page_url, json_url, ld_json_url))
    monkeypatch.setattr(crawler_module, "check_url_ssrf", lambda url: "")
    monkeypatch.setitem(sys.modules, "crawl4ai", None)  # the urllib fallback
    json_body = '{"abstract": "Sleep improved recall (p < 0.05), and the effect held for ages > 60 in every site."}'

    def fetch(request, *, timeout):
        media_type = {
            pdf_url: "application/pdf",
            page_url: "text/html; charset=utf-8",
            json_url: "application/json; charset=utf-8",
            ld_json_url: "application/ld+json; charset=utf-8",
        }[request.full_url]
        body = "%PDF-1.5 \x00 binary " * 20 if request.full_url == pdf_url else (
            "<p>A useful section.</p>" * 20 if request.full_url == page_url else json_body
        )
        response = _response(body)
        response.headers = {"Content-Type": media_type}
        return response

    monkeypatch.setattr(crawler_module, "safe_urlopen", fetch)

    data = _assert_outcome(client.post("/v1/retrieve", json={**BODY, "max_scholar_results": 0}, headers=AUTH), "completed")

    assert [page["url"] for page in data["crawled_pages"]] == [page_url, json_url, ld_json_url]
    # Comparisons in JSON text are not HTML tags: nothing between "<" and ">" may be dropped.
    assert [page["markdown"] for page in data["crawled_pages"][1:]] == [json_body, json_body]
    assert [hit["url"] for hit in data["web_results"]].count(pdf_url) >= 1
