"""An opted-in research run consumes the vendored ARC service's actual outcome envelope."""

from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.agent import arc_client
from app.config import get_settings
from arc_retrieval.retrieval_api import create_retrieval_app
from arc_retrieval.web import agent
from arc_retrieval.web.search import SearchResult
from tests.api_helpers import create_project, create_source, sign_in

TOKEN = "local-test-token-length"


def test_vendored_arc_partial_response_saves_discovery_and_stops_synthesis(monkeypatch, fake_llm):
    def unavailable_scholar():
        raise ImportError("Scholar not installed")

    def search_web(self, result, queries):
        result.web_results.append(SearchResult("Found report", "https://example.org/report", snippet="New excerpt."))

    monkeypatch.setattr(agent, "GoogleScholarClient", unavailable_scholar)
    monkeypatch.setattr(agent.WebSearchAgent, "_run_web_search", search_web)
    settings = get_settings()
    monkeypatch.setattr(settings, "arc_retrieval_enabled", True)
    monkeypatch.setattr(settings, "arc_retrieval_base_url", "http://arc.test")
    monkeypatch.setattr(settings, "arc_retrieval_token", SecretStr(TOKEN))
    monkeypatch.setattr(settings, "arc_max_scholar_results", 5)
    monkeypatch.setattr(settings, "arc_max_crawl_urls", 0)
    with TestClient(create_retrieval_app(TOKEN)) as arc:
        def request_arc(request):
            response = arc.post(request.url.path, content=request.content, headers=dict(request.headers))
            return httpx.Response(response.status_code, json=response.json())

        monkeypatch.setattr(arc_client, "httpx", SimpleNamespace(
            Client=lambda **kwargs: httpx.Client(transport=httpx.MockTransport(request_arc), **kwargs),
            HTTPError=httpx.HTTPError,
            HTTPStatusError=httpx.HTTPStatusError,
        ))
        client = sign_in("arc-boundary@example.com")
        project_id = create_project(client)
        project = f"/api/projects/{project_id}"
        source = create_source(client, project_id, "Verified report", evidence_excerpt="Existing evidence.")
        assert client.post(f"{project}/sources/{source}/verify").status_code == 200
        response = client.post(f"{project}/research-runs", json={
            "question": "What does the evidence say?", "use_web_retrieval": True,
        })

    assert response.status_code == 202
    run = response.json()
    assert run["status"] == "failed" and run["answer"] is None
    retrieval = run["input_snapshot"]["web_retrieval"]
    assert retrieval["status"] == "partial" and retrieval["failed_stages"] == ["google_scholar"]
    assert fake_llm.requests == []
    discoveries = [row for row in client.get(f"{project}/sources").json() if row["title"] == "Found report"]
    assert [(row["metadata_verified"], row["evidence_excerpt"]) for row in discoveries] == [(False, "New excerpt.")]
