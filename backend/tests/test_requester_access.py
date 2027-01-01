"""Queued AI work stops when its requester loses access (X.330): nothing more is sent and nothing is stored.

`test_workspace_ai_api.py` covers each way access can be lost (removed, reduced role, erased account, archived
project). Here the project is archived, and what varies is the kind of task and the moment access ends.
"""

import json
import types
import uuid

import httpx
import pytest
from sqlalchemy import func, select

import app.task_handlers as handlers
from app.agent import embeddings as embeddings_module
from app.config import get_settings
from app.database import SessionLocal
from app.models import (
    AiCall, AiSuggestion, AuditEvent, ClusterRun, Extraction, FigureCheck, Gate, GateCode, GateStatus,
    ManuscriptOutput, Project, ResearchRun, ScreeningDecision, SeedCheckRun, Source, SourceEmbedding, Task, TaskStatus,
    utcnow,
)
from app.requester_access import RequesterAccessLost
from app.task_queue import enqueue_task
from app.task_registry import ClaimedTask, get_handler
from app.task_runner import run_one_task
from tests import test_ai_extraction, test_arc_retrieval, test_figure_accuracy_task, test_figure_correct_task, test_figure_edit
from tests import test_front_matter_integration, test_section_draft_api
from tests.api_helpers import create_project, create_source, owner_id, sign_in, start_research_run


@pytest.fixture(autouse=True)
def _scratch_object_store_and_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "object_storage_root", str(tmp_path / "objects"))
    monkeypatch.setattr(get_settings(), "research_figures_enabled", True)
    monkeypatch.setattr(get_settings(), "run_research_inline", False)


def _signed_in_project():
    client = sign_in(f"access-{uuid.uuid4().hex}@example.com")
    return client, create_project(client, "Requester access")


def _archive(pid):
    with SessionLocal() as db:
        db.get(Project, uuid.UUID(pid)).archived_at = utcnow()
        db.commit()


def _message(payload):
    return {"choices": [{"message": {"content": json.dumps(payload)}}]}


def _archive_then_answer(fake_llm, pid, payload):
    def respond(_request):
        _archive(pid)
        return _message(payload)

    fake_llm.handler = respond


def _queue(pid, task_type, payload):
    """Queue a task as its route does, but with G2 approved so a gated type runs at once."""
    with SessionLocal() as db:
        gate = db.scalar(select(Gate).where(Gate.project_id == uuid.UUID(pid), Gate.code == GateCode.G2))
        if gate is None:
            db.add(Gate(project_id=uuid.UUID(pid), code=GateCode.G2, status=GateStatus.approved))
        else:
            gate.status = GateStatus.approved
        db.flush()
        task = enqueue_task(db, uuid.UUID(pid), task_type, {"project_id": pid, "actor": owner_id(pid), **payload})
        db.commit()
        return task.id


def _count(model, pid):
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(model).where(model.project_id == uuid.UUID(pid)))


def _assert_refused(pid, action, stage):
    with SessionLocal() as db:
        events = db.scalars(
            select(AuditEvent).where(AuditEvent.project_id == uuid.UUID(pid), AuditEvent.action == "ai.failed")
        ).all()
        assert [(e.actor, e.payload_json) for e in events] == [
            (owner_id(pid), {"action": action, "code": "project_archived", "stage": stage})
        ]


def _assert_task_failed(task_id):
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == TaskStatus.failed and task.attempts == 1, task.error


# ---- access lost while the task waited ------------------------------------------------------------------

@pytest.mark.parametrize("task_type,action", [
    (handlers.SECTION_DRAFT, "draft"),
    (handlers.FRONT_MATTER, "front_matter"),
    (handlers.FIGURE_GENERATE, "figure_generate"),
    (handlers.FIGURE_ACCURACY_CHECK, "figure_accuracy_check"),
    (handlers.FIGURE_CORRECT, "figure_correct"),
    (handlers.FIGURE_EDIT, "figure_edit"),
    (handlers.AI_EXTRACTION, "ai_extraction"),
    (handlers.SCREENING_PRESCREEN, "screening_prescreen"),
    (handlers.SEED_FALSE_EXCLUSION_CHECK, "seed_false_exclusion_check"),
    (handlers.THEMATIC_CLUSTERING, "thematic_clustering"),
])
def test_a_queued_task_sends_nothing_after_its_project_was_archived(fake_llm, monkeypatch, task_type, action):
    monkeypatch.setattr("app.task_queue.owns_task", lambda *a, **k: True)
    _, pid = _signed_in_project()
    ids = {key: str(uuid.uuid4()) for key in ("document_id", "source_version_id", "figure_id", "source_id", "run_id")}
    payload = {
        **ids, "project_id": pid, "actor": owner_id(pid), "requested_by": owner_id(pid),
        "kind": "abstract", "number": 1, "instruction": "Rename it", "schema_name": "default", "k": 2, "seed": 0,
    }
    _archive(pid)
    with pytest.raises(RequesterAccessLost, match="archived"):
        get_handler(task_type)(ClaimedTask(uuid.uuid4(), uuid.UUID(pid), task_type, payload, attempt=1))
    assert fake_llm.requests == []
    _assert_refused(pid, action, "before_send")


def test_a_queued_research_run_fails_without_a_call_after_its_project_was_archived(fake_llm):
    client, pid = _signed_in_project()
    run_id = uuid.UUID(start_research_run(client, pid)["id"])
    _archive(pid)
    assert run_one_task() is True
    with SessionLocal() as db:
        run = db.get(ResearchRun, run_id)
        assert run.status.value == "failed" and "archived" in run.error_message and run.completed_at is not None
    assert fake_llm.requests == []
    _assert_refused(pid, "research_run", "before_send")


# ---- access lost while the model was answering ----------------------------------------------------------

def test_a_section_draft_is_discarded(fake_llm):
    client, pid = _signed_in_project()
    doc = test_section_draft_api._document(client, pid)
    test_section_draft_api._claim(client, pid, doc)
    task_id = _queue(pid, handlers.SECTION_DRAFT, {"document_id": doc})
    _archive_then_answer(fake_llm, pid, {"draft": "Trust predicts collaboration."})
    run_one_task(task_id=task_id)
    _assert_task_failed(task_id)
    assert len(fake_llm.requests) == 1 and _count(AiSuggestion, pid) == 0
    _assert_refused(pid, "draft", "before_save")


def test_front_matter_is_discarded(fake_llm):
    _, pid, doc, version, _ = test_front_matter_integration._world()
    task_id = _queue(pid, handlers.FRONT_MATTER, {"document_id": doc, "source_version_id": version, "kind": "abstract"})
    _archive_then_answer(fake_llm, pid, {"text": "An abstract of the saved section."})
    run_one_task(task_id=task_id)
    _assert_task_failed(task_id)
    assert len(fake_llm.requests) == 1
    assert _count(AiSuggestion, pid) == 0 and _count(ManuscriptOutput, pid) == 0
    _assert_refused(pid, "front_matter", "before_save")


@pytest.mark.parametrize("task_type,spec,reply", [
    (handlers.FIGURE_GENERATE, test_figure_correct_task.SPEC, test_figure_correct_task.SPEC),
    (handlers.FIGURE_CORRECT, test_figure_correct_task.DANGLING, test_figure_correct_task.SPEC),
    (handlers.FIGURE_EDIT, test_figure_correct_task.SPEC, test_figure_edit.RENAMED),
    (
        handlers.FIGURE_ACCURACY_CHECK, test_figure_accuracy_task.SPEC,
        test_figure_accuracy_task._labelled({"trust": "supported", "collab": "unsupported", "edge:0": "supported"}),
    ),
])
def test_a_figure_result_is_discarded(fake_llm, task_type, spec, reply):
    client, pid = _signed_in_project()
    figure_id = test_figure_correct_task._figure(pid, test_figure_correct_task._upload(client, pid), spec)
    task_id = _queue(pid, task_type, {"figure_id": figure_id, "number": 1, "instruction": "Rename Trust"})
    _archive_then_answer(fake_llm, pid, reply)
    run_one_task(task_id=task_id)
    _assert_task_failed(task_id)
    assert len(fake_llm.requests) == 1
    assert _count(AiSuggestion, pid) == 0 and _count(FigureCheck, pid) == 0
    _assert_refused(pid, task_type, "before_save")


@pytest.mark.parametrize("quote,stage", [
    pytest.param("We study burnout among nurses.", "before_save", id="a-usable-answer-is-not-stored"),
    pytest.param("Not in the PDF", "before_send", id="a-rejected-answer-is-not-sent-to-the-fallback-model"),
])
def test_an_extraction_is_discarded(fake_llm, monkeypatch, quote, stage):
    def answer(model, _request):
        with SessionLocal() as db:
            _archive(str(db.scalar(select(Task.project_id).where(Task.type == handlers.AI_EXTRACTION))))
        return test_ai_extraction._reply(quote, {"quote": quote, "page": 1, "section": "Abstract"})

    pid, task_id = test_ai_extraction._fallback_run(fake_llm, monkeypatch, answer)
    _assert_task_failed(task_id)
    assert [json.loads(r.content)["model"] for r in fake_llm.requests] == ["primary-x"]
    assert _count(Extraction, pid) == 0 and _count(AiSuggestion, pid) == 0
    _assert_refused(pid, "ai_extraction", stage)


def _screening_project(sources=3):
    client, pid = _signed_in_project()
    criteria = [{"kind": "include", "text": "Empirical studies"}, {"kind": "exclude", "text": "Opinion pieces"}]
    assert client.put(
        f"/api/projects/{pid}/criteria", json={"framework": "custom", "criteria": criteria}
    ).status_code == 200
    for n in range(sources):
        create_source(client, pid, f"Paper {n}", doi=f"10.1234/paper{n}")
    return client, pid


SCREENING_ANSWER = {
    "decision": "include", "reason_code": "I1", "confidence": 0.9, "rationale": "Empirical.", "evidence_quote": "Paper",
}


def test_prescreening_keeps_what_it_saved_and_stops_at_the_record_in_hand(fake_llm):
    _, pid = _screening_project()

    def respond(_request):
        if len(fake_llm.requests) == 2:
            _archive(pid)
        return _message(SCREENING_ANSWER)

    fake_llm.handler = respond
    task_id = _queue(pid, handlers.SCREENING_PRESCREEN, {})
    run_one_task(task_id=task_id)
    _assert_task_failed(task_id)
    assert len(fake_llm.requests) == 2  # the third record was never sent
    assert _count(ScreeningDecision, pid) == 1 and _count(AiSuggestion, pid) == 1
    _assert_refused(pid, "screening_prescreen", "before_save")


@pytest.mark.parametrize("archive_on,stage", [(1, "before_send"), (2, "before_save")])
def test_a_seed_check_stores_no_run(fake_llm, archive_on, stage):
    client, pid = _screening_project(sources=2)
    for n in range(2):
        seed = client.post(f"/api/projects/{pid}/seeds", json={"title": f"Seed {n}", "doi": f"10.1234/paper{n}"})
        assert seed.status_code == 201, seed.text

    def respond(_request):
        if len(fake_llm.requests) == archive_on:
            _archive(pid)
        return _message(SCREENING_ANSWER)

    fake_llm.handler = respond
    task_id = _queue(pid, handlers.SEED_FALSE_EXCLUSION_CHECK, {"run_id": str(uuid.uuid4())})
    run_one_task(task_id=task_id)
    _assert_task_failed(task_id)
    assert len(fake_llm.requests) == archive_on and _count(SeedCheckRun, pid) == 0
    _assert_refused(pid, "seed_false_exclusion_check", stage)


@pytest.fixture
def fake_embeddings(monkeypatch):
    """The real embedding adapter over an in-process endpoint. `on_request(n)` runs during the n-th request."""
    settings = get_settings()
    for name, value in (
        ("embedding_model", "test-embedding"), ("embedding_model_revision", "r1"),
        ("embedding_api_base_url", "http://embed.test/v1"), ("embedding_batch_size", 2),
    ):
        monkeypatch.setattr(settings, name, value)
    endpoint = types.SimpleNamespace(batches=[], on_request=lambda n: None)

    def respond(request):
        texts = json.loads(request.content)["input"]
        endpoint.batches.append(len(texts))
        endpoint.on_request(len(endpoint.batches))
        return httpx.Response(200, json={
            "data": [{"index": i, "embedding": [1.0, len(text) / 100 + i]} for i, text in enumerate(texts)],
        })

    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(embeddings_module, "httpx", types.SimpleNamespace(
        Client=lambda **kwargs: httpx.Client(transport=transport, **kwargs), HTTPError=httpx.HTTPError,
    ))
    return endpoint


def test_clustering_keeps_saved_batches_and_stores_no_run(fake_embeddings):
    client, pid = _signed_in_project()
    for n in range(5):
        create_source(client, pid, f"Paper {n}")
    fake_embeddings.on_request = lambda n: _archive(pid) if n == 2 else None
    task_id = _queue(pid, handlers.THEMATIC_CLUSTERING, {"run_id": str(uuid.uuid4()), "k": 2, "seed": 0})
    run_one_task(task_id=task_id)
    _assert_task_failed(task_id)
    assert fake_embeddings.batches == [2, 2]  # the third batch was never sent
    assert _count(SourceEmbedding, pid) == 2 and _count(ClusterRun, pid) == 0
    _assert_refused(pid, "thematic_clustering", "before_save")


def _verified_source(client, pid):
    source = create_source(client, pid, evidence_excerpt="Output rose by 12 percent.", locator="p1")
    assert client.post(f"/api/projects/{pid}/sources/{source}/verify").status_code == 200


def test_a_research_answer_is_discarded_and_the_run_says_why(fake_llm):
    client, pid = _signed_in_project()
    _verified_source(client, pid)
    run_id = uuid.UUID(start_research_run(client, pid)["id"])
    _archive_then_answer(fake_llm, pid, {
        "answer": "Output rose [S1].", "confidence": 0.8, "insufficient_evidence": {"insufficient": False, "reason": ""},
    })
    assert run_one_task() is True
    assert len(fake_llm.requests) == 1
    with SessionLocal() as db:
        run = db.get(ResearchRun, run_id)
        assert run.status.value == "failed" and run.answer is None and "archived" in run.error_message
    _assert_refused(pid, "research_run", "before_save")


def test_web_discoveries_are_discarded_and_no_answer_is_asked_for(fake_llm, monkeypatch):
    client, pid = _signed_in_project()
    _verified_source(client, pid)
    test_arc_retrieval._mock_arc_http(monkeypatch, test_arc_retrieval._envelope(
        "completed", web_results=[{"title": "Found", "url": "https://example.org/found"}],
    ))
    retrieve = test_arc_retrieval.executor.ArcRetrievalClient.retrieve

    def archive_during_retrieval(self, topic):
        result = retrieve(self, topic)
        _archive(pid)
        return result

    monkeypatch.setattr(test_arc_retrieval.executor.ArcRetrievalClient, "retrieve", archive_during_retrieval)
    response = client.post(
        f"/api/projects/{pid}/research-runs", json={"question": "Did output rise at all?", "use_web_retrieval": True}
    )
    assert response.status_code == 202, response.text
    assert run_one_task() is True
    assert fake_llm.requests == [] and _count(Source, pid) == 1
    _assert_refused(pid, "research_run", "before_save")


# ---- between requests -----------------------------------------------------------------------------------

def test_a_failed_request_is_not_retried_after_access_was_lost(fake_llm):
    client, pid = _signed_in_project()
    doc = test_section_draft_api._document(client, pid)
    test_section_draft_api._claim(client, pid, doc)
    task_id = _queue(pid, handlers.SECTION_DRAFT, {"document_id": doc})

    def fail(_request):
        _archive(pid)
        return httpx.Response(503, json={})

    fake_llm.handler = fail
    run_one_task(task_id=task_id)
    _assert_task_failed(task_id)
    assert len(fake_llm.requests) == 1
    _assert_refused(pid, "draft", "before_send")
    with SessionLocal() as db:
        assert db.scalars(select(AiCall.outcome).where(AiCall.project_id == uuid.UUID(pid))).all() == ["refused"]


@pytest.mark.real_db  # the token meter locks the project row from a second connection
def test_the_access_check_does_not_block_the_token_meter(fake_llm, fake_embeddings):
    """The check before saving locks the project row, which the next call's budget check needs."""
    client, pid = _screening_project(sources=5)
    with SessionLocal() as db:
        db.get(Project, uuid.UUID(pid)).token_budget_override = 1_000_000
        db.commit()
    fake_llm.handler = lambda request: _message(SCREENING_ANSWER)
    prescreen = _queue(pid, handlers.SCREENING_PRESCREEN, {})
    clustering = _queue(pid, handlers.THEMATIC_CLUSTERING, {"run_id": str(uuid.uuid4()), "k": 2, "seed": 0})
    for task_id in (prescreen, clustering):
        run_one_task(task_id=task_id)
        with SessionLocal() as db:
            task = db.get(Task, task_id)
            assert task.status == TaskStatus.completed, task.error
    assert _count(ScreeningDecision, pid) == 5
    assert fake_embeddings.batches == [2, 2, 1] and _count(ClusterRun, pid) == 1
