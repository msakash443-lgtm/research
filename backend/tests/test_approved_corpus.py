"""X.292: once a person approves G3, nothing changes the corpus until the screening stage is reopened."""

import json
import threading
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app import task_handlers, task_runner
from app.agent import executor
from app.agent.arc_client import ArcRetrievalResult, ArcRetrievedSource
from app.agent.llm import OpenAICompatibleLLM
from app.config import get_settings
from app.connectors.base import ConnectorBase, PaperRecord, SearchPage
from app.database import SessionLocal
from app.models import (
    AuditEvent, AutoExcludeAudit, Gate, GateCode, GateStatus, OwnPaperLookup, Project, ProjectStage, ScreeningDecision,
    SearchAlert, SearchQuery, SnowballRun, Source, Task, TaskStatus, utcnow,
)
from app.query_alerts import sweep_due_alerts
from app.source_gate_guard import CorpusLocked
from app.source_merge import merge_sources
from app.task_queue import enqueue_task
from gate_helpers import approve_earlier_gates
from tests.api_helpers import create_project, create_source, owner_id, sign_in

LOCKED = "Reopen the project at the screening stage first."
SEARCH = {"database": "openalex", "blocks": [{"label": "a", "terms": ["remote work"]}, {"label": "b", "terms": ["output"]}]}


def _approve_g3(pid):
    approve_earlier_gates(pid, "G4")


def _count(model, pid):
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(model).where(model.project_id == uuid.UUID(pid)))


def _payloads(pid, action):
    with SessionLocal() as db:
        return list(db.scalars(
            select(AuditEvent.payload_json).where(AuditEvent.project_id == uuid.UUID(pid), AuditEvent.action == action)
        ))


def _corpus(client, pid):
    """Everything the approval covers, as the app reports it."""
    base = f"/api/projects/{pid}"
    prisma = client.get(f"{base}/prisma")
    assert prisma.status_code == 200, prisma.text
    return {
        "included": [i["source_id"] for i in client.get(f"{base}/screening/included").json()["items"]],
        "sources": sorted(s["id"] for s in client.get(f"{base}/sources").json()),
        "prisma": prisma.json(),
        "auto_exclude": client.get(f"{base}/screening/auto-exclude").json(),
        "decisions": _count(ScreeningDecision, pid),
        "searches": _count(SearchQuery, pid),
    }


class FakeOpenAlex(ConnectorBase):
    """Finds one new paper. `during_call` runs while the service is 'answering'."""

    name = "openalex"
    calls = 0
    during_call = None

    def _answer(self):
        FakeOpenAlex.calls += 1
        if FakeOpenAlex.during_call:
            FakeOpenAlex.during_call()
        return PaperRecord(
            connector="openalex", external_id="W9", title="A distinct and long enough title on work",
            doi="10.1000/new", year=2021, authors=("Ada Lovelace",),
        )

    def search(self, request):
        return SearchPage(records=(self._answer(),), total=1, next_cursor=None)

    def get_by_id(self, external_id):
        return self._answer()

    def get_references(self, external_id):
        return (self._answer(),)


@pytest.fixture
def openalex(monkeypatch):
    monkeypatch.setattr(get_settings(), "connectors_enabled", ["openalex"])
    monkeypatch.setattr(task_handlers, "build_connector", lambda name: FakeOpenAlex())
    monkeypatch.setattr(FakeOpenAlex, "calls", 0)
    monkeypatch.setattr(FakeOpenAlex, "during_call", None)
    return FakeOpenAlex


@pytest.fixture
def world():
    """Two copies of one paper: `kept` is undecided, `copy` is in the included set."""
    client = sign_in(f"corpus-{uuid.uuid4().hex[:8]}@example.com")
    pid = create_project(client, "Approved corpus")
    kept = create_source(client, pid, "Remote work and output", doi="10.1234/rw")
    copy = create_source(client, pid, "Remote work and output", doi="10.1234/rw")
    for stage in ("title_abstract", "full_text"):
        _decide(client, pid, copy, "include", stage)
    return client, pid, kept, copy


def _decide(client, pid, source_id, decision, stage):
    response = client.post(
        f"/api/projects/{pid}/screening/decisions", json={"source_id": source_id, "stage": stage, "decision": decision}
    )
    assert response.status_code == 201, response.text


# --- requests ----------------------------------------------------------------


@pytest.mark.parametrize("method,path,body", [
    pytest.param("post", "sources/merge", lambda a, b: {"source_ids": [a, b], "keep": a}, id="merge"),
    pytest.param("post", "sources", lambda a, b: {"title": "Late paper"}, id="add-source"),
    pytest.param("post", "sources/import", lambda a, b: {"format": "bibtex", "text": "@article{x, title={Late paper}}"}, id="import"),
    pytest.param("post", "sources/own", lambda a, b: {"title": "My late paper"}, id="own-paper"),
    pytest.param("post", "searches", lambda a, b: SEARCH, id="search"),
    pytest.param("post", "snowball", lambda a, b: {"connector": "openalex", "source_ids": [b]}, id="snowball"),
    pytest.param("post", "screening/decisions", lambda a, b: {"source_id": a, "decision": "include"}, id="decide"),
    pytest.param("post", "screening/decisions/undo", lambda a, b: {"source_id": b, "stage": "full_text"}, id="undo"),
    pytest.param("put", "screening/dual-screen", lambda a, b: {"enabled": True}, id="dual-screen"),
    pytest.param("put", "screening/auto-exclude", lambda a, b: {"enabled": True}, id="auto-exclude"),
    pytest.param("put", "screening/ai-prescreen", lambda a, b: {"disabled": True}, id="ai-prescreen"),
    pytest.param("post", "screening/prescreen", lambda a, b: None, id="prescreen"),
])
def test_a_request_that_would_change_the_approved_corpus_is_refused(world, openalex, method, path, body):
    client, pid, kept, copy = world
    _approve_g3(pid)
    before, tasks = _corpus(client, pid), _count(Task, pid)
    assert before["included"] == [copy]

    response = getattr(client, method)(f"/api/projects/{pid}/{path}", json=body(kept, copy))

    assert response.status_code == 409, response.text
    assert LOCKED in response.json()["detail"]
    assert _corpus(client, pid) == before and _count(Task, pid) == tasks


def test_the_approved_audit_sample_cannot_be_reviewed_afterwards(world):
    client, pid, kept, _ = world
    with SessionLocal() as db:
        ai = ScreeningDecision(
            project_id=uuid.UUID(pid), source_id=uuid.UUID(kept), stage="title_abstract", seq=1, decision="exclude",
            reason_code="E1", decided_by="ai", decider="agent:prescreen", confidence=0.95,
        )
        db.add(ai)
        db.flush()
        sample = AutoExcludeAudit(
            project_id=uuid.UUID(pid), source_id=uuid.UUID(kept), stage="title_abstract", decision_id=ai.id, confidence=0.95,
        )
        db.add(sample)
        db.commit()
        sample_id = sample.id
    _approve_g3(pid)

    response = client.post(f"/api/projects/{pid}/screening/auto-exclude/audits/{sample_id}/review", json={"outcome": "overturn"})

    assert response.status_code == 409 and LOCKED in response.json()["detail"]
    with SessionLocal() as db:
        assert db.get(AutoExcludeAudit, sample_id).status == "pending"


# --- queued work ---------------------------------------------------------------


def _queue(pid, task_type, payload):
    with SessionLocal() as db:
        task = enqueue_task(db, uuid.UUID(pid), task_type, {"project_id": pid, "actor": owner_id(pid), **payload}, actor="tester")
        db.commit()
        return task.id


def _alert(client, pid):
    """A finished first search with an alert on it; its re-run is queued."""
    assert client.post(f"/api/projects/{pid}/searches", json=SEARCH).status_code == 202
    assert task_runner.run_one_task()
    with SessionLocal() as db:
        search_id = db.scalar(select(SearchQuery.search_id).where(SearchQuery.project_id == uuid.UUID(pid)))
    response = client.post(f"/api/projects/{pid}/searches/{search_id}/alerts")
    assert response.status_code == 201, response.text
    return response.json()["alert_id"]


def _queue_retrieval(client, pid, copy, kind):
    if kind == "search":
        return _queue(pid, "search_run", {"search_id": str(uuid.uuid4()), "version": 1, "database": "openalex", "blocks": SEARCH["blocks"]})
    if kind == "alert":
        return _queue(pid, "query_alert", {"alert_id": _alert(client, pid)})
    return _queue(pid, "snowball_run", {
        "run_id": str(uuid.uuid4()), "connector": "openalex", "directions": ["backward"], "rounds": 1,
        "max_per_paper": 10, "max_new": 10, "source_ids": [copy],
    })


@pytest.mark.parametrize("when", ["before", "during"])
@pytest.mark.parametrize("kind", ["search", "alert", "snowball"])
def test_queued_retrieval_saves_nothing_once_g3_is_approved(world, openalex, kind, when):
    client, pid, _, copy = world
    approve_earlier_gates(pid, "G3")
    task_id = _queue_retrieval(client, pid, copy, kind)
    before, snowballs, openalex.calls = _corpus(client, pid), _count(SnowballRun, pid), 0
    if when == "before":
        _approve_g3(pid)
    else:
        openalex.during_call = lambda: _approve_g3(pid)

    task_runner.run_one_task(task_id=task_id)

    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == TaskStatus.failed and LOCKED in task.error  # ended at once, with the reason
    assert (openalex.calls == 0) is (when == "before")  # nothing is asked of the service for a result nobody may save
    assert _corpus(client, pid) == before and _count(SnowballRun, pid) == snowballs


def test_a_scheduled_alert_waits_for_the_reopen_and_says_why(world, openalex):
    client, pid, _, _ = world
    approve_earlier_gates(pid, "G3")
    alert_id = _alert(client, pid)
    with SessionLocal() as db:
        db.get(SearchAlert, uuid.UUID(alert_id)).next_run_at = utcnow() - timedelta(hours=1)
        db.commit()
    _approve_g3(pid)

    with SessionLocal() as db:
        assert sweep_due_alerts(db) == 0
        db.commit()
    [listed] = client.get(f"/api/projects/{pid}/alerts").json()
    assert LOCKED in listed["paused_reason"]
    assert client.post(f"/api/projects/{pid}/alerts/{alert_id}/run").status_code == 409

    assert client.post(f"/api/projects/{pid}/gates/G3/reopen", json={"reason": "New papers"}).status_code == 200
    assert client.get(f"/api/projects/{pid}/alerts").json()[0]["paused_reason"] is None
    with SessionLocal() as db:
        assert sweep_due_alerts(db) == 1  # still due, not skipped


def test_a_zotero_pull_queued_before_approval_adds_nothing(world, monkeypatch):
    client, pid, _, _ = world
    approve_earlier_gates(pid, "G3")
    monkeypatch.setattr(get_settings(), "zotero_allowed_project_ids", [uuid.UUID(pid)])

    class Library:
        user_id = "1"

        def list_items(self, collection_key=None):
            _approve_g3(pid)  # while Zotero is answering
            return [{"key": "Z1", "itemType": "journalArticle", "title": "Late paper"}]

    monkeypatch.setattr(task_handlers, "build_zotero_client", Library)
    before = _corpus(client, pid)
    task_id = _queue(pid, "zotero_pull", {})

    task_runner.run_one_task(task_id=task_id)

    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == TaskStatus.failed and LOCKED in task.error
    assert _corpus(client, pid) == before


def test_an_own_paper_lookup_approved_past_reports_the_lock(world, openalex):
    client, pid, _, _ = world
    task_id = _queue(pid, "own_paper_lookup", {"doi": "10.1000/new"})
    before = _corpus(client, pid)
    openalex.during_call = lambda: _approve_g3(pid)

    task_runner.run_one_task(task_id=task_id)

    with SessionLocal() as db:
        outcome = db.scalar(select(OwnPaperLookup).where(OwnPaperLookup.task_id == task_id))
        assert outcome.status == "failed" and LOCKED in outcome.detail
    assert _corpus(client, pid) == before


def test_prescreen_stops_when_g3_is_approved_while_the_model_answers(world, fake_llm):
    client, pid, _, _ = world
    criteria = [{"kind": "include", "text": "Empirical studies"}, {"kind": "exclude", "text": "Opinion pieces"}]
    assert client.put(f"/api/projects/{pid}/criteria", json={"framework": "custom", "criteria": criteria}).status_code == 200
    approve_earlier_gates(pid, "G3")
    before = _corpus(client, pid)
    reply = {"decision": "exclude", "reason_code": "E1", "confidence": 0.95, "rationale": "Opinion.", "evidence_quote": "Remote work"}

    def answer(self, *args, **kwargs):
        _approve_g3(pid)
        return json.dumps(reply)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(OpenAICompatibleLLM, "complete", answer)
        task_id = _queue(pid, "screening_prescreen", {})
        task_runner.run_one_task(task_id=task_id)

    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == TaskStatus.failed and LOCKED in task.error
    assert _corpus(client, pid) == before


@pytest.mark.parametrize("when", ["requested", "queued", "during"])
def test_web_retrieval_adds_no_source_after_g3(world, monkeypatch, fake_llm, when):
    client, pid, _, _ = world
    settings = get_settings()
    monkeypatch.setattr(settings, "arc_retrieval_enabled", True)
    monkeypatch.setattr(settings, "arc_retrieval_base_url", "http://arc.test")
    monkeypatch.setattr(settings, "run_research_inline", False)
    calls = []

    def retrieve(self, question):
        calls.append(question)
        _approve_g3(pid)
        found = ArcRetrievedSource(
            title="Late web page", url="https://example.org/late", doi=None, authors=None, year=None, abstract=None,
            source_type="web", excerpt="Late evidence.", locator=None,
        )
        return ArcRetrievalResult(status="completed", failed_stages=[], sources=[found])

    monkeypatch.setattr(executor.ArcRetrievalClient, "retrieve", retrieve)
    if when == "requested":
        _approve_g3(pid)
    before = _corpus(client, pid)
    response = client.post(f"/api/projects/{pid}/research-runs", json={"question": "Did output rise?", "use_web_retrieval": True})
    if when == "requested":
        assert response.status_code == 409 and LOCKED in response.json()["detail"]
        return
    assert response.status_code == 202, response.text
    if when == "queued":
        _approve_g3(pid)

    assert task_runner.run_one_task()

    [run] = client.get(f"/api/projects/{pid}/research-runs").json()
    assert run["status"] == "failed" and LOCKED in run["error_message"] and run["answer"] is None
    assert len(calls) == (1 if when == "during" else 0) and fake_llm.requests == []
    assert _payloads(pid, "research_run.refused_corpus_locked") == [{"run_id": run["id"]}]
    assert _corpus(client, pid) == before


# --- concurrency -----------------------------------------------------------------


@pytest.mark.real_db  # two connections: the merge must wait for the approval, then be refused
def test_a_merge_that_races_the_approval_is_refused():
    client = sign_in("corpus-race@example.com")
    pid = create_project(client, "Race")
    ids = [uuid.UUID(create_source(client, pid, "Remote work and output", doi="10.1234/rw")) for _ in range(2)]
    approve_earlier_gates(pid, "G3")
    outcome = []

    def merge():
        with SessionLocal() as db:
            try:
                merge_sources(db, project=db.get(Project, uuid.UUID(pid)), source_ids=ids, actor="tester")
                db.commit()
                outcome.append("merged")
            except CorpusLocked:
                db.rollback()
                outcome.append("locked")

    with SessionLocal() as approving:  # as decide_gate does: lock the project, then write the gate
        approving.scalar(select(Project).where(Project.id == uuid.UUID(pid)).with_for_update())
        gate = approving.scalar(select(Gate).where(Gate.project_id == uuid.UUID(pid), Gate.code == GateCode.G3))
        gate.status = GateStatus.approved
        approving.flush()
        thread = threading.Thread(target=merge)
        thread.start()
        thread.join(timeout=1)
        assert outcome == []  # waiting for the approval to commit
        approving.commit()
    thread.join(timeout=10)

    assert outcome == ["locked"]
    with SessionLocal() as db:
        assert db.scalars(select(Source.merged_into).where(Source.id.in_(ids))).all() == [None, None]


# --- explicit re-entry -------------------------------------------------------------


def test_reentry_reopens_the_corpus_and_keeps_what_was_decided(world):
    client, pid, kept, copy = world
    base = f"/api/projects/{pid}"
    approve_earlier_gates(pid, "G3")
    assert client.post(f"{base}/gates/G3/approve", json={"note": "Checked the set"}).status_code == 200
    [approval] = _payloads(pid, "gate.approved")
    assert approval["included_source_ids"] == [copy]
    with SessionLocal() as db:
        db.get(Project, uuid.UUID(pid)).stage = ProjectStage.screened
        decided_at = db.scalar(select(Gate.decided_at).where(Gate.project_id == uuid.UUID(pid), Gate.code == GateCode.G3))
        db.commit()
    decisions = client.get(f"{base}/screening/decisions").json()
    assert len(decisions) == 2

    response = client.post(f"{base}/stage/reenter", json={"stage": "screened", "reason": "Duplicate found"})
    assert response.status_code == 200, response.text
    assert client.get(f"{base}/screening/decisions").json() == decisions
    [reset] = _payloads(pid, "gate.reset")
    assert (reset["previous_note"], reset["previous_decided_at"]) == ("Checked the set", decided_at.isoformat())

    assert client.post(f"{base}/sources/merge", json={"source_ids": [kept, copy], "keep": kept}).status_code == 200
    assert client.get(f"{base}/screening/decisions").json() == decisions  # the hidden copy's history is still there
    assert client.get(f"{base}/screening/included").json()["items"] == []  # the kept record needs its own decision
    for stage in ("title_abstract", "full_text"):
        _decide(client, pid, kept, "include", stage)
    assert client.post(f"{base}/gates/G3/approve").status_code == 200
    recorded = [p["included_source_ids"] for p in _payloads(pid, "gate.approved")]
    assert len(recorded) == 2 and [copy] in recorded and [kept] in recorded  # both approvals, each with its own set
