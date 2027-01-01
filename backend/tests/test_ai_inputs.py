"""Which model each AI step's text may reach, and what a "never for this item" lock keeps out of a prompt (X.288)."""

import json
import uuid

import httpx
import pytest
from sqlalchemy import func, select

import app.task_handlers as handlers
from app import research_types
from app.ai_controls import AIOffError, embedder_for_project, llm_for_project
from app.ai_inputs import AiInputs
from app.config import get_settings
from app.database import SessionLocal
from app.models import (
    AiItemLock, AiSuggestion, AuditEvent, ClusterRun, DatasetVersion, Document, Extraction, Note, NoteKind, Project,
    QualExcerpt, Task, TaskStatus, UploadedDocument, utcnow,
)
from app.task_runner import run_one_task
from tests import test_ai_extraction, test_arc_retrieval, test_claims, test_figure_accuracy_task
from tests import test_figure_correct_task, test_figure_edit, test_section_draft_api
from tests.api_helpers import create_project, create_source, insert_source, sign_in
from tests.test_requester_access import _message, _queue, fake_embeddings  # noqa: F401  (a fixture)

LOCAL_HOST, STANDARD_HOST = "local-llm.test", "llm.test"


@pytest.fixture(autouse=True)
def _scratch_object_store_and_flags(tmp_path, monkeypatch):
    for name, value in (
        ("object_storage_root", str(tmp_path / "objects")), ("research_figures_enabled", True),
        ("research_assistant_enabled", True), ("run_research_inline", False),
        ("local_llm_api_base_url", None), ("local_llm_model", None),
    ):
        monkeypatch.setattr(get_settings(), name, value)


@pytest.fixture
def local_model(monkeypatch):
    monkeypatch.setattr(get_settings(), "local_llm_api_base_url", f"http://{LOCAL_HOST}/v1")
    monkeypatch.setattr(get_settings(), "local_llm_model", "local-model")


def _new_project():
    client = sign_in(f"inputs-{uuid.uuid4().hex}@example.com")
    return client, create_project(client, "AI inputs")


def _hosts(fake_llm):
    return [request.url.host for request in fake_llm.requests]


def _upload(client, pid, declared):
    answer = {} if declared is None else {"contains_participant_data": declared}
    response = client.post(
        f"/api/projects/{pid}/uploaded-documents/upload", params={"filename": "paper.pdf", **answer},
        content=test_figure_correct_task.PDF, headers={"content-type": "application/pdf"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["contains_participant_data"] is declared
    return response.json()["id"]


def _add(row):
    with SessionLocal() as db:
        db.add(row)
        db.commit()


def _add_excerpt(pid):
    _add(QualExcerpt(project_id=uuid.UUID(pid), text="I stopped asking.", created_by="test"))


def _add_dataset(pid):
    _add(DatasetVersion(
        project_id=uuid.UUID(pid), version_no=1, kind="raw", name="d.csv", content="a\n1\n", sha256="0" * 64,
        row_count=1, column_names=["a"], created_by="test",
    ))


def _task_error(task_id):
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == TaskStatus.failed and task.attempts == 1, task.error
        return task.error


FIGURE_TASKS = [
    (handlers.FIGURE_GENERATE, test_figure_correct_task.SPEC, test_figure_correct_task.SPEC),
    (handlers.FIGURE_CORRECT, test_figure_correct_task.DANGLING, test_figure_correct_task.SPEC),
    (handlers.FIGURE_EDIT, test_figure_correct_task.SPEC, test_figure_edit.RENAMED),
    (
        handlers.FIGURE_ACCURACY_CHECK, test_figure_accuracy_task.SPEC,
        test_figure_accuracy_task._labelled({"trust": "supported", "collab": "unsupported", "edge:0": "supported"}),
    ),
]


# ---- uploaded documents ---------------------------------------------------------------------------------

@pytest.mark.parametrize("declared,host", [(True, LOCAL_HOST), (None, LOCAL_HOST), (False, STANDARD_HOST)])
@pytest.mark.parametrize("task_type,spec,reply", FIGURE_TASKS)
def test_a_figure_task_sends_an_upload_only_to_a_model_allowed_to_read_it(
    fake_llm, local_model, task_type, spec, reply, declared, host
):
    client, pid = _new_project()
    figure_id = test_figure_correct_task._figure(pid, _upload(client, pid, declared), spec)
    fake_llm.handler = lambda request: _message(reply)
    task_id = _queue(pid, task_type, {"figure_id": figure_id, "number": 1, "instruction": "Rename Trust"})
    run_one_task(task_id=task_id)
    with SessionLocal() as db:
        assert db.get(Task, task_id).status == TaskStatus.completed
    assert _hosts(fake_llm) == [host]


@pytest.mark.parametrize("task_type,spec,_reply", FIGURE_TASKS)
def test_a_queued_figure_task_sends_nothing_when_there_is_no_local_model(fake_llm, task_type, spec, _reply):
    client, pid = _new_project()
    figure_id = test_figure_correct_task._figure(pid, _upload(client, pid, None), spec)
    task_id = _queue(pid, task_type, {"figure_id": figure_id, "number": 1, "instruction": "Rename Trust"})
    run_one_task(task_id=task_id)
    assert "llm_not_configured" in _task_error(task_id)
    assert fake_llm.requests == []


@pytest.mark.parametrize("declared", [True, None])
def test_figure_requests_are_refused_at_once_when_there_is_no_local_model(fake_llm, declared):
    client, pid = _new_project()
    upload_id = _upload(client, pid, declared)
    figure_id = test_figure_correct_task._figure(pid, upload_id, test_figure_correct_task.SPEC)
    figures = f"/api/projects/{pid}/figures"
    for response in (
        client.post(figures, json={"uploaded_document_id": upload_id, "kind": "conceptual_framework"}),
        client.post(f"{figures}/{figure_id}/versions/1/check"),
        client.post(f"{figures}/{figure_id}/versions/1/correct"),
        client.post(f"{figures}/{figure_id}/edit-requests", json={"base_version": 1, "instruction": "Rename Trust"}),
    ):
        assert response.status_code == 409 and response.json()["detail"]["code"] == "local_model_required"
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Task).where(Task.project_id == uuid.UUID(pid))) == 0
    assert fake_llm.requests == []


@pytest.mark.real_db  # a person classifies the document from another connection while the task runs
def test_a_classification_is_recorded_and_reclassifying_stops_a_retry(fake_llm):
    client, pid = _new_project()
    upload_id = _upload(client, pid, False)
    figure_id = test_figure_correct_task._figure(pid, upload_id, test_figure_correct_task.SPEC)

    def classify(_request):
        url = f"/api/projects/{pid}/uploaded-documents/{upload_id}/classification"
        for _ in range(2):  # repeating the same answer adds no second record
            response = client.post(url, json={"contains_participant_data": True})
            assert response.status_code == 200 and response.json()["contains_participant_data"] is True
        return httpx.Response(503, json={})

    fake_llm.handler = classify
    task_id = _queue(pid, handlers.FIGURE_GENERATE, {"figure_id": figure_id})
    run_one_task(task_id=task_id)
    _task_error(task_id)
    assert _hosts(fake_llm) == [STANDARD_HOST]
    with SessionLocal() as db:
        events = db.scalars(select(AuditEvent).where(AuditEvent.action == "uploaded_document.classified")).all()
        answers = {(e.payload_json["from"], e.payload_json["contains_participant_data"]) for e in events}
        assert len(events) == 2 and answers == {(None, False), (False, True)}
        assert {e.payload_json["upload_id"] for e in events} == {upload_id}


# ---- text people write in a project that holds participant data -----------------------------------------

def _excerpt_project():
    client, pid = _new_project()
    _add_excerpt(pid)
    return client, pid


def _dataset_project():
    client, pid = _new_project()
    _add_dataset(pid)
    return client, pid


def _unclassified_upload_project():
    client, pid = _new_project()
    _upload(client, pid, None)
    return client, pid


def _ask_assistant(client, pid, **body):
    conversation = client.post(f"/api/projects/{pid}/assistant/conversations", json={"title": "t"}).json()["id"]
    return conversation, _ask_again(client, pid, conversation, **body)


def _ask_again(client, pid, conversation, **body):
    return client.post(
        f"/api/projects/{pid}/assistant/conversations/{conversation}/messages", json={"content": "What next?", **body}
    )


@pytest.mark.parametrize("make", [_excerpt_project, _dataset_project, _unclassified_upload_project])
def test_project_text_stays_local_once_the_project_holds_participant_data(fake_llm, monkeypatch, make):
    client, pid = make()
    fake_llm.handler = lambda request: _message({"answer": "ok"})
    _, refused = _ask_assistant(client, pid)
    assert refused.status_code == 503 and "holds participant data" in refused.json()["detail"]["message"]
    assert fake_llm.requests == []
    monkeypatch.setattr(get_settings(), "local_llm_api_base_url", f"http://{LOCAL_HOST}/v1")
    monkeypatch.setattr(get_settings(), "local_llm_model", "local-model")
    _, answered = _ask_assistant(client, pid)
    assert answered.status_code == 200 and answered.json()["model_id"] == "local-model"
    assert _hosts(fake_llm) == [LOCAL_HOST]


def test_projects_without_participant_data_keep_the_standard_model(fake_llm, local_model):
    fake_llm.handler = lambda request: _message({"answer": "ok"})
    plain = _new_project()
    declared_free = _new_project()
    _upload(*declared_free, False)
    no_participants = _new_project()
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(no_participants[1]))
        project.research_type = "literature_review"
        project.stage_plan_json = research_types.load_research_type("literature_review").model_dump(mode="json")
        db.commit()
    _add_dataset(no_participants[1])
    for client, pid in (plain, declared_free, no_participants):
        assert _ask_assistant(client, pid)[1].status_code == 200
    assert _hosts(fake_llm) == [STANDARD_HOST] * 3


def test_literature_steps_keep_the_standard_model_and_the_owner_opt_out_still_applies(fake_llm, monkeypatch):
    _, pid = _excerpt_project()
    fake_llm.handler = lambda request: _message({})
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(pid))
        llm_for_project(get_settings(), project, purpose="prescreen", inputs=AiInputs.literature()).complete("s", "u")
        monkeypatch.setattr(get_settings(), "participant_data_requires_local_model", False)
        llm_for_project(get_settings(), project, purpose="chat", inputs=AiInputs.project_text()).complete("s", "u")
    assert _hosts(fake_llm) == [STANDARD_HOST] * 2


def test_embeddings_and_web_retrieval_are_refused_for_a_project_holding_participant_data(monkeypatch, fake_embeddings):  # noqa: F811
    client, pid = _excerpt_project()
    assert client.post(f"/api/projects/{pid}/idea-brief/semantic-novelty").status_code == 409
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(pid))
        with pytest.raises(AIOffError, match="participant data"):
            embedder_for_project(get_settings(), project, purpose="t", inputs=AiInputs.project_text())
        embedder_for_project(get_settings(), project, purpose="t", inputs=AiInputs.literature())
    monkeypatch.setattr(get_settings(), "arc_retrieval_enabled", True)
    run = client.post(
        f"/api/projects/{pid}/research-runs", json={"question": "Did output rise at all?", "use_web_retrieval": True}
    )
    assert run.status_code == 409 and "participant data" in run.json()["detail"]
    assert fake_embeddings.batches == []


def test_a_queued_web_run_does_not_contact_arc_after_participant_data_arrives(fake_llm, monkeypatch):
    client, pid = _new_project()
    test_arc_retrieval._mock_arc_http(monkeypatch, test_arc_retrieval._envelope("completed"))
    contacted = []
    monkeypatch.setattr(test_arc_retrieval.executor.ArcRetrievalClient, "retrieve", lambda self, topic: contacted.append(topic))
    url = f"/api/projects/{pid}/research-runs"
    assert client.post(url, json={"question": "Did output rise at all?", "use_web_retrieval": True}).status_code == 202
    _add_excerpt(pid)
    assert run_one_task() is True
    [run] = client.get(url).json()
    assert run["status"] == "failed" and "participant data" in run["error_message"]
    assert contacted == [] and fake_llm.requests == []


@pytest.mark.parametrize("settings_change", [{"ai_model_route": "local"}, {"ai_involvement": "off"}])
def test_a_changed_project_setting_stops_the_next_request(fake_llm, local_model, settings_change):
    client, pid = _new_project()
    doc = test_section_draft_api._document(client, pid)
    test_section_draft_api._claim(client, pid, doc)

    def change(_request):
        assert client.put(f"/api/projects/{pid}/ai-settings", json=settings_change).status_code == 200
        return httpx.Response(503, json={})

    fake_llm.handler = change
    task_id = _queue(pid, handlers.SECTION_DRAFT, {"document_id": doc})
    run_one_task(task_id=task_id)
    _task_error(task_id)
    assert _hosts(fake_llm) == [STANDARD_HOST]


# ---- "never for this item" ------------------------------------------------------------------------------

def _lock(pid, kind, target_id):
    _add(AiItemLock(project_id=uuid.UUID(pid), target_kind=kind, target_id=str(target_id), locked_by="test"))


def test_a_section_draft_leaves_out_claims_that_rest_on_a_locked_paper(fake_llm):
    client, pid = _new_project()
    doc = test_section_draft_api._document(client, pid)
    test_section_draft_api._claim(client, pid, doc, text="OPEN-CLAIM")
    cited, excerpt_id = test_claims._source_and_excerpt(client, pid)
    linked = client.post(f"/api/projects/{pid}/claims", json={
        "text": "CITED-CLAIM", "section_id": doc,
        "evidence": [{"source_id": cited, "excerpt_id": excerpt_id, "quote": "The observed effect increased."}],
    })
    assert linked.status_code == 201, linked.text
    extracted = insert_source(pid, title="Extracted")
    with SessionLocal() as db:
        extraction = Extraction(
            project_id=uuid.UUID(pid), source_id=uuid.UUID(extracted), schema_version="default@1", fields_json={},
            evidence_spans={}, extracted_by="human", extractor="test",
        )
        db.add(extraction)
        db.commit()
        extraction_id = str(extraction.id)
    derived = client.post(
        f"/api/projects/{pid}/claims", json={"text": "EXTRACTED-CLAIM", "section_id": doc, "extraction_id": extraction_id}
    )
    assert derived.status_code == 201, derived.text
    fake_llm.handler = lambda request: _message({"draft": "Trust predicts collaboration."})

    def prompt():
        run_one_task(task_id=_queue(pid, handlers.SECTION_DRAFT, {"document_id": doc}))
        return fake_llm.requests[-1].content.decode()

    before = prompt()
    assert all(text in before for text in ("OPEN-CLAIM", "CITED-CLAIM", "EXTRACTED-CLAIM"))
    _lock(pid, "source", cited)
    _lock(pid, "source", extracted)
    after = prompt()
    assert "OPEN-CLAIM" in after and "CITED-CLAIM" not in after and "EXTRACTED-CLAIM" not in after


def test_assistant_history_drops_answers_that_were_given_a_paper_or_note_locked_since(fake_llm):
    client, pid = _new_project()
    paper = insert_source(pid, title="PAPER-TITLE", metadata_verified=True)
    with SessionLocal() as db:
        note = Note(owner_id=uuid.UUID(client.user_id), project_id=uuid.UUID(pid), client_id=f"t-{uuid.uuid4()}",
                    kind=NoteKind.typed, body="NOTE-BODY", revision=1, captured_at=utcnow())
        db.add(note)
        db.commit()
        note_id = str(note.id)
    answers = iter(["FIRST-ANSWER", "SECOND-ANSWER", "THIRD-ANSWER", "FOURTH-ANSWER"])
    fake_llm.handler = lambda request: _message({"answer": next(answers)})
    conversation, first = _ask_assistant(client, pid, note_ids=[note_id])
    assert first.status_code == 200

    def prompt():
        assert _ask_again(client, pid, conversation).status_code == 200
        return fake_llm.requests[-1].content.decode()

    assert "FIRST-ANSWER" in prompt()
    with SessionLocal() as db:
        db.get(Note, uuid.UUID(note_id)).ai_locked = True
        db.commit()
    # The second answer never had the note itself, but it was given the first answer, which did.
    third = prompt()
    assert "FIRST-ANSWER" not in third and "SECOND-ANSWER" not in third and "NOTE-BODY" not in third
    _lock(pid, "source", paper)
    fourth = prompt()
    assert "THIRD-ANSWER" not in fourth and "PAPER-TITLE" not in fourth


@pytest.mark.parametrize("lock", ["item_lock", "document_flag"])
def test_a_section_locked_during_a_call_is_not_sent_again(fake_llm, lock):
    client, pid = _new_project()
    doc = test_section_draft_api._document(client, pid)
    test_section_draft_api._claim(client, pid, doc)

    def lock_section(_request):
        if lock == "item_lock":
            _lock(pid, "document", doc)
        else:
            with SessionLocal() as db:
                db.get(Document, uuid.UUID(doc)).ai_locked = True
                db.commit()
        return httpx.Response(503, json={})

    fake_llm.handler = lock_section
    task_id = _queue(pid, handlers.SECTION_DRAFT, {"document_id": doc})
    run_one_task(task_id=task_id)
    assert "never send to AI" in _task_error(task_id)
    assert len(fake_llm.requests) == 1
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(AiSuggestion)) == 0


def test_a_paper_locked_during_extraction_is_not_sent_to_the_fallback_model(fake_llm, monkeypatch):
    def answer(_model, _request):
        with SessionLocal() as db:
            task = db.scalar(select(Task).where(Task.type == handlers.AI_EXTRACTION))
            pid, source_id = str(task.project_id), task.payload["source_id"]
        _lock(pid, "source", source_id)
        return test_ai_extraction._reply("Invented", {"quote": "Not in the PDF", "page": 1, "section": "Abstract"})

    _, task_id = test_ai_extraction._fallback_run(fake_llm, monkeypatch, answer)
    assert "never send to AI" in _task_error(task_id)
    assert [json.loads(r.content)["model"] for r in fake_llm.requests] == ["primary-x"]


def test_a_paper_locked_during_clustering_is_not_embedded(fake_embeddings):  # noqa: F811
    client, pid = _new_project()
    papers = [create_source(client, pid, f"Paper {n}") for n in range(5)]

    def lock_all(n):
        if n == 1:
            for paper in papers:
                _lock(pid, "source", paper)

    fake_embeddings.on_request = lock_all
    task_id = _queue(pid, handlers.THEMATIC_CLUSTERING, {"run_id": str(uuid.uuid4()), "k": 2, "seed": 0})
    run_one_task(task_id=task_id)
    assert "never send to AI" in _task_error(task_id)
    assert fake_embeddings.batches == [2]
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(ClusterRun)) == 0


def test_a_withdrawn_upload_can_still_be_classified():
    client, pid = _new_project()
    upload_id = _upload(client, pid, None)
    url = f"/api/projects/{pid}/uploaded-documents/{upload_id}"
    assert client.post(f"{url}/withdraw").status_code == 200
    assert client.post(f"{url}/classification", json={"contains_participant_data": False}).status_code == 200
    with SessionLocal() as db:
        assert db.get(UploadedDocument, uuid.UUID(upload_id)).contains_participant_data is False
