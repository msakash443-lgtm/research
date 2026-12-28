import hashlib
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agent import arc_client, executor
from app.agent.arc_client import ArcRetrievalError, ArcRetrievalResult, ArcRetrievedSource, _normalize, _parse_result
from app.agent.llm import LLMConfigurationError, OpenAICompatibleLLM
from app.config import Settings, get_settings
from app.database import SessionLocal
from app.main import app
from app.models import ARC_SOURCE_TYPES, AuditEvent, Project, ResearchRun, Source, SourceExcerpt
from app.prompt_registry import load_prompt
from app.task_registry import TaskOwnershipLost
from app.task_runner import run_one_task
from app.thematic_clusters import source_text
from app.requester_access import RequesterAccess
from tests.api_helpers import create_source, start_research_run

QUESTION = "What does the evidence say about female labour participation?"


def development_client() -> tuple[TestClient, str]:
    client = TestClient(app)
    login = client.post("/api/auth/development/login", json={"email": "arc@example.com", "display_name": "ARC Tester"})
    assert login.status_code == 200
    project = client.post("/api/projects", json={"title": "Retrieval research"})
    assert project.status_code == 201
    return client, project.json()["id"]


@pytest.fixture
def arc_enabled(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "arc_retrieval_enabled", True)
    monkeypatch.setattr(settings, "arc_retrieval_base_url", "http://arc.test")
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_api_base_url", "http://llm.test/v1")
    monkeypatch.setattr(settings, "llm_model", "test-model")

    def fail_model_call(self, *_args, **_kwargs):
        raise LLMConfigurationError("The agent is not connected to an LLM yet.")

    monkeypatch.setattr(OpenAICompatibleLLM, "complete_json", fail_model_call)
    return settings


def _envelope(status, **overrides):
    return {
        "status": status,
        "failed_stages": [],
        "google_scholar_status": "completed",
        "web_results": [],
        "scholar_papers": [],
        "crawled_pages": [],
        "pdf_extractions": [],
        **overrides,
    }


def _mock_arc_http(monkeypatch, payload, *, status_code=200):
    settings = get_settings()
    monkeypatch.setattr(settings, "arc_retrieval_enabled", True)
    monkeypatch.setattr(settings, "arc_retrieval_base_url", "http://arc.test")
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(status_code, json=payload)

    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(
        arc_client, "httpx",
        SimpleNamespace(
            Client=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
            HTTPError=httpx.HTTPError,
            HTTPStatusError=httpx.HTTPStatusError,
        ),
    )
    return requests


def test_web_retrieval_is_rejected_when_not_enabled():
    client, project_id = development_client()

    response = client.post(
        f"/api/projects/{project_id}/research-runs", json={"question": QUESTION, "use_web_retrieval": True}
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Web retrieval is not enabled on this deployment."


def test_question_limits_are_2000_trimmed_characters_with_arc_and_4000_without(arc_enabled, monkeypatch):
    monkeypatch.setattr(arc_enabled, "run_research_inline", False)
    client, project_id = development_client()
    runs = f"/api/projects/{project_id}/research-runs"

    def ask(question, web):
        return client.post(runs, json={"question": question, "use_web_retrieval": web})

    assert ask("q" * 2001, True).status_code == 422
    assert ask("q" * 4001, False).status_code == 422
    assert client.get(runs).json() == []  # refused before anything was queued
    accepted = ask(f"  {'q' * 2000}\n", True)
    assert accepted.status_code == 202 and accepted.json()["question"] == "q" * 2000
    assert ask("q" * 4000, False).status_code == 202


def test_a_scholar_abstract_is_stored_for_embedding_without_verifying_anything(arc_enabled, monkeypatch):
    client, project_id = development_client()
    existing = create_source(client, project_id, "Known paper", url="https://example.org/known")
    found = [
        ArcRetrievedSource(
            title=title, url=url, authors=None, year=2023, source_type=kind, excerpt=text, locator=locator, abstract=text,
        )
        for title, url, kind, text, locator in (
            ("Scholar paper", "https://example.org/scholar", "scholar", "Participation rose between surveys.", "Google Scholar abstract"),
            ("Known paper", "https://example.org/known", "scholar", "Must not be added to the stored record.", "Google Scholar abstract"),
        )
    ]
    monkeypatch.setattr(executor.ArcRetrievalClient, "retrieve", lambda self, topic: ArcRetrievalResult("completed", found))
    assert client.post(
        f"/api/projects/{project_id}/research-runs", json={"question": QUESTION, "use_web_retrieval": True}
    ).status_code == 202
    with SessionLocal() as db:
        new = db.query(Source).filter_by(url="https://example.org/scholar").one()
        # Clustering and semantic novelty both embed `source_text`.
        assert source_text(new) == "Scholar paper\n\nParticipation rose between surveys."
        assert new.metadata_verified is False
        [excerpt] = new.excerpts
        assert (excerpt.locator, excerpt.created_by, excerpt.verified_by) == ("Google Scholar abstract", "agent:arc-retrieval", None)
        assert db.get(Source, uuid.UUID(existing)).abstract is None


def test_local_route_rejects_web_retrieval_before_queueing(arc_enabled, monkeypatch):
    monkeypatch.setattr(arc_enabled, "local_llm_api_base_url", "http://127.0.0.1:11434/v1")
    monkeypatch.setattr(arc_enabled, "local_llm_model", "local-model")
    retrieve = Mock()
    monkeypatch.setattr(executor.ArcRetrievalClient, "retrieve", retrieve)
    client, project_id = development_client()
    project_url = f"/api/projects/{project_id}"
    assert client.put(f"{project_url}/ai-settings", json={"ai_model_route": "local"}).status_code == 200

    response = client.post(f"{project_url}/research-runs", json={"question": QUESTION, "use_web_retrieval": True})

    assert response.status_code == 409, response.text
    assert "Run without web retrieval" in response.json()["detail"]
    assert client.get(f"{project_url}/research-runs").json() == []
    retrieve.assert_not_called()


def test_queued_web_retrieval_is_refused_after_switching_to_local(arc_enabled, monkeypatch):
    monkeypatch.setattr(arc_enabled, "run_research_inline", False)
    monkeypatch.setattr(arc_enabled, "local_llm_api_base_url", "http://127.0.0.1:11434/v1")
    monkeypatch.setattr(arc_enabled, "local_llm_model", "local-model")
    retrieve = Mock()
    monkeypatch.setattr(executor.ArcRetrievalClient, "retrieve", retrieve)
    client, project_id = development_client()
    project_url = f"/api/projects/{project_id}"

    response = client.post(f"{project_url}/research-runs", json={"question": QUESTION, "use_web_retrieval": True})
    assert response.status_code == 202 and response.json()["status"] == "queued"
    run_id = response.json()["id"]
    assert client.put(f"{project_url}/ai-settings", json={"ai_model_route": "local"}).status_code == 200
    assert run_one_task()

    retrieve.assert_not_called()
    [run] = client.get(f"{project_url}/research-runs").json()
    assert run["status"] == "failed" and run["answer"] is None
    assert "Run without web retrieval" in run["error_message"]
    with SessionLocal() as db:
        event = db.query(AuditEvent).filter_by(
            project_id=uuid.UUID(project_id), action="research_run.refused_local_web_retrieval"
        ).one()
        assert event.payload_json == {"run_id": run_id}


def test_queued_web_retrieval_fails_if_deployment_disables_it(monkeypatch, fake_llm):
    requests = _mock_arc_http(monkeypatch, _envelope("no_hits"))
    settings = get_settings()
    monkeypatch.setattr(settings, "run_research_inline", False)
    client, project_id = development_client()
    project_url = f"/api/projects/{project_id}"
    source = create_source(client, project_id, evidence_excerpt="Verified local evidence.")
    assert client.post(f"{project_url}/sources/{source}/verify").status_code == 200
    response = client.post(f"{project_url}/research-runs", json={"question": QUESTION, "use_web_retrieval": True})
    assert response.status_code == 202 and response.json()["status"] == "queued"

    monkeypatch.setattr(settings, "arc_retrieval_enabled", False)
    assert run_one_task()

    [run] = client.get(f"{project_url}/research-runs").json()
    assert run["status"] == "failed" and run["answer"] is None and run["completed_at"] is not None
    assert "no longer enabled" in run["error_message"]
    assert requests == fake_llm.requests == []
    with SessionLocal() as db:
        event = db.query(AuditEvent).filter_by(
            project_id=uuid.UUID(project_id), action="retrieval.failed",
        ).one()
        assert event.payload_json["run_id"] == run["id"]
        assert event.payload_json["reason"] == "deployment_disabled"


@pytest.mark.parametrize("route", ["standard", "local"])
def test_default_run_does_not_call_retrieval(arc_enabled, monkeypatch, route):
    def fail(*_args, **_kwargs):
        raise AssertionError("retrieval must not run unless the run opts in")

    monkeypatch.setattr(executor.ArcRetrievalClient, "retrieve", fail)
    monkeypatch.setattr(arc_enabled, "local_llm_api_base_url", "http://127.0.0.1:11434/v1")
    monkeypatch.setattr(arc_enabled, "local_llm_model", "local-model")
    client, project_id = development_client()
    assert client.put(f"/api/projects/{project_id}/ai-settings", json={"ai_model_route": route}).status_code == 200

    response = client.post(f"/api/projects/{project_id}/research-runs", json={"question": QUESTION})

    assert response.status_code == 202
    assert response.json()["use_web_retrieval"] is False
    assert response.json()["status"] == "needs_sources"


def test_missing_llm_configuration_skips_arc_retrieval_and_source_ingestion(arc_enabled, monkeypatch):
    for setting in ("llm_api_key", "llm_api_base_url", "llm_model"):
        monkeypatch.setattr(arc_enabled, setting, None)

    def fail(*_args, **_kwargs):
        raise AssertionError("retrieval must not run without an LLM configuration")

    monkeypatch.setattr(executor.ArcRetrievalClient, "retrieve", fail)
    client, project_id = development_client()

    response = client.post(
        f"/api/projects/{project_id}/research-runs", json={"question": QUESTION, "use_web_retrieval": True}
    )

    assert response.status_code == 202
    assert response.json()["status"] == "needs_configuration"
    with SessionLocal() as db:
        run = db.get(ResearchRun, uuid.UUID(response.json()["id"]))
        assert run.input_snapshot["sources"] == []
        assert "web_retrieval" not in run.input_snapshot
        assert db.query(Source).filter(Source.project_id == uuid.UUID(project_id)).count() == 0


def test_retrieved_sources_are_saved_deduplicated_and_unverified(arc_enabled, monkeypatch):
    client, project_id = development_client()
    existing = client.post(
        f"/api/projects/{project_id}/sources",
        json={"title": "Existing report", "url": "https://example.gov/report", "evidence_excerpt": "Manual note."},
    )
    assert existing.status_code == 201

    retrieved = [
        ArcRetrievedSource(
            title="Duplicate of existing", url="https://example.gov/report", authors=None, year=None,
            source_type="web_search", excerpt="Should be skipped.", locator="Web search result",
        ),
        ArcRetrievedSource(
            title="Labour survey paper", url="https://example.org/paper", authors=["A. Author"], year=2023,
            source_type="scholar", excerpt="Participation rose   between surveys.", locator="Google Scholar abstract",
        ),
    ]
    monkeypatch.setattr(executor.ArcRetrievalClient, "retrieve", lambda self, topic: ArcRetrievalResult("completed", retrieved))

    response = client.post(
        f"/api/projects/{project_id}/research-runs", json={"question": QUESTION, "use_web_retrieval": True}
    )

    assert response.status_code == 202
    body = response.json()
    assert body["use_web_retrieval"] is True
    assert body["status"] == "needs_sources"

    with SessionLocal() as db:
        project_key = uuid.UUID(project_id)
        sources = db.query(Source).filter(Source.project_id == project_key).all()
        assert len(sources) == 2
        new = next(source for source in sources if source.url == "https://example.org/paper")
        assert new.metadata_verified is False
        assert new.source_type == "scholar"
        assert new.authors == ["A. Author"]
        excerpt = db.query(SourceExcerpt).filter(SourceExcerpt.source_id == new.id).one()
        assert excerpt.content == "Participation rose between surveys."
        assert excerpt.content_hash == hashlib.sha256(excerpt.content.encode("utf-8")).hexdigest()

        run = db.get(ResearchRun, uuid.UUID(body["id"]))
        assert run.input_snapshot["web_retrieval"] == {
            "status": "completed", "added": 1, "retrieved": 2, "failed_stages": [],
        }
        assert run.input_snapshot["sources"] == []

    listed = client.get(f"/api/projects/{project_id}/sources").json()
    assert {source["source_type"] for source in listed} == {"article", "scholar"}


def test_arc_keeps_fetched_text_before_the_ingest_cap_without_touching_existing_sources(arc_enabled, monkeypatch):
    manual_url = "https://example.org/manual"
    page_url = "https://example.org/report"
    pdf_url = "https://example.org/paper.pdf"
    payload = {
        **_envelope("completed"),
        "web_results": [
            {"url": url, "title": title, "snippet": "Search snippet."}
            for url, title in [(manual_url, "Manual hit"), (page_url, "Page hit"), (pdf_url, "PDF hit")]
        ],
        "scholar_papers": [{"title": "Another result"}],
        "crawled_pages": [
            {"url": manual_url, "title": "Crawled manual", "markdown": "Do not replace the manual excerpt."},
            {"url": page_url, "markdown": "Fetched page text."},
        ],
        "pdf_extractions": [{
            "url": pdf_url, "title": "PDF title", "abstract": "Only the abstract.", "text": "Fetched PDF text.",
            "doi": "10.1000/paper", "authors": ["A. Author"],
        }],
    }
    monkeypatch.setattr(executor.ArcRetrievalClient, "retrieve", lambda self, topic: _parse_result(payload))
    monkeypatch.setattr(executor, "MAX_ARC_SOURCES_PER_RUN", 2)
    client, project_id = development_client()
    project_url = f"/api/projects/{project_id}"
    manual = client.post(
        f"{project_url}/sources", json={"title": "Manual title", "url": manual_url, "evidence_excerpt": "Manual excerpt."},
    )
    assert manual.status_code == 201
    response = client.post(f"{project_url}/research-runs", json={"question": QUESTION, "use_web_retrieval": True})
    assert response.status_code == 202

    with SessionLocal() as db:
        run = db.get(ResearchRun, uuid.UUID(response.json()["id"]))
        assert run.input_snapshot["web_retrieval"]["added"] == 2
        # Leave room below the cap on retry so the existing matches must actually be deduplicated.
        monkeypatch.setattr(executor, "MAX_ARC_SOURCES_PER_RUN", 3)
        payload["scholar_papers"] = []
        requester = RequesterAccess(run.project_id, run.created_by, "research_run")
        assert executor._ingest_arc_sources(db, db.get(Project, run.project_id), run, arc_enabled, requester)["added"] == 0
        sources = db.query(Source).filter_by(project_id=run.project_id).all()
        assert len(sources) == 3
        by_url = {source.url: source for source in sources}
        saved_manual = by_url[manual_url]
        assert str(saved_manual.id) == manual.json()["id"] and saved_manual.title == "Manual title"
        assert [e.content for e in saved_manual.excerpts] == ["Manual excerpt."]
        page, pdf = by_url[page_url], by_url[pdf_url]
        assert (page.title, page.source_type) == ("Page hit", "crawled_page")
        assert (pdf.title, pdf.source_type, pdf.doi, pdf.authors) == ("PDF title", "pdf_extract", "10.1000/paper", ["A. Author"])
        for source, body, locator in (
            (page, "Fetched page text.", "Crawled page content"),
            (pdf, "Fetched PDF text.", "PDF full-text extraction"),
        ):
            assert source.is_automated and not source.metadata_verified
            [excerpt] = source.excerpts
            assert (excerpt.content, excerpt.locator) == (body, locator)


def test_arc_falls_back_to_the_snippet_or_labels_a_pdf_abstract_accurately():
    page_url, pdf_url = "https://example.org/blank", "https://example.org/abstract.pdf"
    page, pdf = _normalize({
        "web_results": [
            {"url": page_url, "title": "Page", "snippet": "A snippet."},
            {"url": pdf_url, "title": "PDF", "snippet": "Another snippet."},
        ],
        "crawled_pages": [{"url": page_url, "markdown": " "}],
        "pdf_extractions": [{"url": pdf_url, "text": " ", "abstract": "An abstract."}],
    })
    assert (page.source_type, page.excerpt, page.locator) == ("web_search", "A snippet.", "Web search result")
    assert (pdf.source_type, pdf.excerpt, pdf.locator) == ("pdf_extract", "An abstract.", "PDF abstract")


def test_unverified_arc_excerpt_is_withheld_until_verified(monkeypatch, fake_llm):
    settings = get_settings()
    monkeypatch.setattr(settings, "arc_retrieval_enabled", True)
    monkeypatch.setattr(settings, "arc_retrieval_base_url", "http://arc.test")
    retrieved = [
        ArcRetrievedSource(
            title="Only retrieved paper", url="https://example.org/only", authors=None, year=2024,
            source_type="scholar", excerpt="Retrieved   finding text.", locator="Google Scholar abstract",
        ),
    ]
    monkeypatch.setattr(executor.ArcRetrievalClient, "retrieve", lambda self, topic: ArcRetrievalResult("completed", retrieved))
    client, project_id = development_client()

    response = client.post(
        f"/api/projects/{project_id}/research-runs", json={"question": QUESTION, "use_web_retrieval": True}
    )

    assert response.status_code == 202
    run = response.json()
    assert run["status"] == "needs_sources" and run["answer"] is None
    assert fake_llm.requests == []
    [saved] = client.get(f"/api/projects/{project_id}/sources").json()
    assert saved["evidence_excerpt"] == "Retrieved finding text."
    assert saved["metadata_verified"] is False

    assert client.post(f"/api/projects/{project_id}/sources/{saved['id']}/verify").status_code == 200
    rerun = start_research_run(client, project_id, QUESTION)

    assert rerun["status"] == "completed"
    [source] = rerun["input_snapshot"]["sources"]
    assert source["id"] == saved["id"]
    assert source["excerpts"][0]["locator"] == "Google Scholar abstract"
    assert b"Retrieved finding text." in fake_llm.requests[0].content


def test_unverified_arc_results_do_not_consume_synthesis_budgets(monkeypatch, fake_llm):
    settings = get_settings()
    monkeypatch.setattr(settings, "arc_retrieval_enabled", True)
    monkeypatch.setattr(settings, "arc_retrieval_base_url", "http://arc.test")
    monkeypatch.setattr(executor, "MAX_SOURCES", 2)
    monkeypatch.setattr(executor, "MAX_TOTAL_EVIDENCE_CHARS", 30)
    client, project_id = development_client()
    for title in ("Manual one", "Manual two", "Unchecked manual"):
        source_id = create_source(client, project_id, title, evidence_excerpt="Manual evidence.")
        if title != "Unchecked manual":
            assert client.post(f"/api/projects/{project_id}/sources/{source_id}/verify").status_code == 200

    retrieved = [
        ArcRetrievedSource(
            title=f"Found {index}", url=f"https://example.org/{index}", authors=None, year=None,
            source_type="web_search", excerpt="Retrieved evidence.", locator="Web search result",
        )
        for index in range(5)
    ]
    monkeypatch.setattr(executor.ArcRetrievalClient, "retrieve", lambda self, topic: ArcRetrievalResult("completed", retrieved))

    response = client.post(
        f"/api/projects/{project_id}/research-runs", json={"question": QUESTION, "use_web_retrieval": True}
    )

    assert response.status_code == 202
    with SessionLocal() as db:
        run = db.get(ResearchRun, uuid.UUID(response.json()["id"]))
        snapshot = run.input_snapshot["sources"]
    assert response.json()["status"] == "completed"
    assert {source["title"] for source in snapshot} == {"Manual one", "Manual two"}
    assert sorted(source["excerpts"][0]["excerpt"] for source in snapshot) == ["Manual evidenc", "Manual evidence."]
    [request] = fake_llm.requests
    assert b"Manual one" in request.content and b"Manual two" in request.content
    assert b"Unchecked manual" not in request.content
    assert b"Found 0" not in request.content and b"Retrieved evidence." not in request.content


def test_a_verified_source_with_only_hidden_text_is_not_synthesis_evidence(fake_llm):
    client, project_id = development_client()
    source_id = create_source(client, project_id, evidence_excerpt="<!-- no visible evidence -->")
    assert client.post(f"/api/projects/{project_id}/sources/{source_id}/verify").status_code == 200

    run = start_research_run(client, project_id, QUESTION)

    assert run["status"] == "needs_sources" and run["answer"] is None
    assert fake_llm.requests == []


@pytest.mark.parametrize(
    ("payload", "http_status", "outcome", "stages"),
    [
        pytest.param(
            _envelope(
                "partial", failed_stages=["crawl", "pdf_extraction"],
                web_results=[{"title": "Discovered", "url": "https://example.org/found", "snippet": "Discovery text."}],
            ),
            200, "partial", ["crawl", "pdf_extraction"], id="partial",
        ),
        pytest.param(
            _envelope("failed", failed_stages=["web_search", "google_scholar"], google_scholar_status="unavailable"),
            200, "failed", ["web_search", "google_scholar"], id="failed",
        ),
        pytest.param(_envelope("no_hits"), 200, "no_hits", [], id="no-hits"),
        pytest.param(
            {key: value for key, value in _envelope("no_hits").items() if key not in {"status", "failed_stages"}},
            200, "failed", [], id="legacy-empty",
        ),
        pytest.param(
            _envelope("completed", web_results=[{"title": "Malformed", "url": "file:///local"}]),
            200, "failed", [], id="malformed-success",
        ),
        pytest.param({}, 502, "failed", [], id="http-failure"),
    ],
)
def test_opted_in_run_uses_http_retrieval_outcome(monkeypatch, fake_llm, payload, http_status, outcome, stages):
    raw_error = "private upstream provider exception"
    requests = _mock_arc_http(monkeypatch, {**payload, "detail": raw_error}, status_code=http_status)
    client, project_id = development_client()
    project_url = f"/api/projects/{project_id}"
    source = create_source(client, project_id, evidence_excerpt="Verified local evidence.")
    assert client.post(f"{project_url}/sources/{source}/verify").status_code == 200

    response = client.post(f"{project_url}/research-runs", json={"question": QUESTION, "use_web_retrieval": True})

    assert response.status_code == 202
    run = response.json()
    [request] = requests
    assert request.method == "POST" and request.url.path == "/v1/retrieve"
    assert run["completed_at"] is not None
    assert raw_error not in response.text
    stats = run["input_snapshot"]["web_retrieval"]
    assert stats == {
        "status": outcome, "failed_stages": stages, "retrieved": int(outcome == "partial"),
        "added": int(outcome == "partial"),
    }
    if outcome == "no_hits":
        assert run["status"] == "completed"
        [llm_request] = fake_llm.requests
        assert b"Verified local evidence." in llm_request.content
    else:
        assert run["status"] == "failed" and run["answer"] is None
        assert run["provider_model"] is None and "Web retrieval" in run["error_message"]
        assert fake_llm.requests == []

    discoveries = [s for s in client.get(f"{project_url}/sources").json() if s["id"] != source]
    if outcome == "partial":
        [saved] = discoveries
        assert saved["title"] == "Discovered" and saved["metadata_verified"] is False
        assert saved["origin"] == "retrieved" and saved["evidence_excerpt"] == "Discovery text."
    else:
        assert discoveries == []

    with SessionLocal() as db:
        events = db.query(AuditEvent).filter_by(project_id=uuid.UUID(project_id))
        [retrieval] = [event for event in events if event.action.startswith("retrieval.")]
        assert retrieval.action == f"retrieval.{outcome}"
        assert retrieval.payload_json["failed_stages"] == stages
        assert retrieval.payload_json["run_id"] == run["id"]
        assert raw_error not in str(retrieval.payload_json)
        finished = events.filter_by(action="research_run.finished").one()
        assert finished.payload_json == {"run_id": run["id"], "status": run["status"], "attempt": 1}


@pytest.mark.parametrize(
    "payload",
    [
        _envelope("no_hits", failed_stages=["crawl"]),
        _envelope("no_hits", crawled_pages=[{"url": "https://example.org/found"}]),
        _envelope("no_hits", web_results=[{"title": "Malformed"}]),
        _envelope("partial", scholar_papers=[{"title": "Found"}]),
        _envelope(
            "failed", failed_stages=["google_scholar"], google_scholar_status="failed",
            scholar_papers=[{"title": "Found"}],
        ),
        _envelope("no_hits", google_scholar_status="unavailable"),
        _envelope("failed", failed_stages=["web_search", "web_search"]),
        _envelope("failed", failed_stages=[["web_search"]]),
        _envelope("failed", failed_stages=["unknown"]),
        _envelope("no_hits", web_results=None),
        _envelope("no_hits", google_scholar_status=None),
    ],
)
def test_client_rejects_malformed_outcomes(payload):
    with pytest.raises(ArcRetrievalError, match="invalid outcome"):
        _parse_result(payload)


def test_partial_discoveries_roll_back_if_worker_loses_ownership_before_finishing(monkeypatch, fake_llm):
    _mock_arc_http(monkeypatch, _envelope(
        "partial", failed_stages=["crawl"],
        web_results=[{"title": "Discovered", "url": "https://example.org/found"}],
    ))
    monkeypatch.setattr(get_settings(), "run_research_inline", False)
    client, project_id = development_client()
    project_url = f"/api/projects/{project_id}"
    response = client.post(f"{project_url}/research-runs", json={"question": QUESTION, "use_web_retrieval": True})
    assert response.status_code == 202
    run_id = uuid.UUID(response.json()["id"])

    def ensure_owned(db=None):
        if db is not None and db.get(ResearchRun, run_id).completed_at is not None:
            raise TaskOwnershipLost("lease transferred")

    with pytest.raises(TaskOwnershipLost):
        executor.execute_research_run(run_id, ensure_owned=ensure_owned)

    assert fake_llm.requests == []
    assert client.get(f"{project_url}/sources").json() == []
    with SessionLocal() as db:
        assert db.get(ResearchRun, run_id).completed_at is None
        events = db.query(AuditEvent).filter_by(project_id=uuid.UUID(project_id))
        assert not {"retrieval.partial", "sources.retrieved", "research_run.finished"} & {event.action for event in events}


def test_prompt_labels_automated_sources():
    run = ResearchRun(question=QUESTION)
    sources = [
        {"title": "Manual", "excerpt": "A.", "automated": False},
        {"title": "Found online", "excerpt": "B.", "automated": True},
    ]

    prompt = load_prompt(*executor.EVIDENCE_SYNTHESIS_PROMPT)
    _system, user = executor._agent_prompts(prompt, run, [], sources)

    assert "<<<SOURCE [S1] id=" in user and "Title: Manual\nStatus: added by a researcher | NOT VERIFIED — do not cite this source." in user
    assert "<<<SOURCE [S2] id=" in user and "Title: Found online\nStatus: automatically retrieved | NOT VERIFIED — do not cite this source." in user


def test_normalize_drops_malformed_and_non_http_items():
    items = _normalize(
        {
            "web_results": [
                {"title": "Good", "url": "https://example.org/a", "snippet": "snippet", "content": None},
                {"title": "Local file", "url": "file:///etc/passwd", "snippet": "x"},
                {"title": "", "url": "https://example.org/b"},
                "not a dict",
            ],
            "scholar_papers": [{"title": "Paper", "url": "", "authors": ["X", 3], "year": 0, "abstract": "abs"}],
            "crawled_pages": [{"url": "javascript:alert(1)", "markdown": "x"}],
            "pdf_extractions": [{"url": "https://example.org/p.pdf", "title": None, "abstract": "", "text": "body"}],
        }
    )

    assert [(item.title, item.source_type, item.excerpt) for item in items] == [
        ("Good", "web_search", "snippet"),
        ("Paper", "scholar", "abs"),
        ("https://example.org/p.pdf", "pdf_extract", "body"),
    ]
    assert items[1].url is None and items[1].authors == ["X"] and items[1].year is None
    assert _normalize({"web_results": "nope"}) == []


def test_production_requires_https_and_token_when_retrieval_enabled():
    production = dict(
        environment="production",
        session_secret="x" * 40,
        database_url="postgresql+psycopg://user:pass@db/research?sslmode=require",
        auto_create_schema=False,
        public_origin="https://research.example",
        google_client_id="id",
        google_client_secret="secret",
        google_redirect_uri="https://research.example/api/auth/callback",
    )
    assert Settings(**production).arc_retrieval_enabled is False

    with pytest.raises(ValueError, match="ARC_RETRIEVAL_BASE_URL"):
        Settings(**production, arc_retrieval_enabled=True, arc_retrieval_base_url="http://arc.internal")
    with pytest.raises(ValueError, match="ARC_RETRIEVAL_TOKEN"):
        Settings(**production, arc_retrieval_enabled=True, arc_retrieval_base_url="https://arc.internal")
    assert Settings(
        **production, arc_retrieval_enabled=True, arc_retrieval_base_url="https://arc.internal", arc_retrieval_token="t" * 16
    ).arc_retrieval_enabled


def test_every_normalized_source_type_counts_as_automated():
    data = {
        "web_results": [{"title": "W", "url": "https://w.example"}],
        "scholar_papers": [{"title": "S"}],
        "crawled_pages": [{"url": "https://c.example"}],
        "pdf_extractions": [{"url": "https://p.example/a.pdf"}],
    }
    emitted = {item.source_type for item in _normalize(data)}
    # One item per ARC result kind; a new kind must be added to ARC_SOURCE_TYPES too.
    assert len(emitted) == 4
    assert emitted <= ARC_SOURCE_TYPES


def test_source_api_reports_is_automated_until_verified():
    client, project_id = development_client()
    manual = client.post(f"/api/projects/{project_id}/sources", json={"title": "Manual report"})
    assert manual.json()["is_automated"] is False
    with SessionLocal() as db:
        retrieved = Source(project_id=uuid.UUID(project_id), title="Retrieved", source_type="scholar", origin="retrieved", metadata_verified=False)
        db.add(retrieved)
        db.commit()
        retrieved_id = str(retrieved.id)

    listed = {s["id"]: s["is_automated"] for s in client.get(f"/api/projects/{project_id}/sources").json()}
    assert listed == {manual.json()["id"]: False, retrieved_id: True}
    verified = client.post(f"/api/projects/{project_id}/sources/{retrieved_id}/verify")
    assert verified.status_code == 200 and verified.json()["is_automated"] is False


@pytest.mark.parametrize("source_type", sorted(ARC_SOURCE_TYPES) + [" Scholar "])
def test_manual_sources_cannot_use_retrieval_types(source_type):
    client, project_id = development_client()

    response = client.post(f"/api/projects/{project_id}/sources", json={"title": "Typed", "source_type": source_type})

    assert response.status_code == 422
    assert client.get(f"/api/projects/{project_id}/sources").json() == []


def test_nul_bytes_in_retrieved_text_are_stripped_instead_of_failing_the_run(arc_enabled, monkeypatch):
    _mock_arc_http(monkeypatch, _envelope(
        "completed",
        web_results=[{"title": "Ti\x00tle", "url": "https://e.test/pdf/1", "content": "snippet"}],
        crawled_pages=[{"url": "https://e.test/pdf/1", "markdown": "%PDF \x00\x01 text"}],
        scholar_papers=[{"title": "Paper", "authors": ["A\x00 Author", "\x00"], "abstract": "\x00"}],
    ))
    client, project_id = development_client()

    response = client.post(
        f"/api/projects/{project_id}/research-runs", json={"question": QUESTION, "use_web_retrieval": True}
    )

    assert response.status_code == 202
    assert response.json()["status"] == "needs_sources"  # the run finished; the discoveries await review
    with SessionLocal() as db:
        sources = {s.title: s for s in db.query(Source).filter(Source.project_id == uuid.UUID(project_id))}
        assert set(sources) == {"Title", "Paper"}
        assert sources["Paper"].authors == ["A Author"]
        excerpt = db.query(SourceExcerpt).filter(SourceExcerpt.source_id == sources["Title"].id).one()
        assert excerpt.content == "%PDF \x01 text"
