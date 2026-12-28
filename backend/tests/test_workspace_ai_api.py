"""Workspace AI side panel (X.31.11): refusals, the queued task, the preview, and the handler's stored suggestions."""

import hashlib
import json
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.database import SessionLocal
from app.models import AiSuggestion, AuditEvent, Project, Task, TaskStatus, User
from app.requester_access import RequesterAccess
from app.task_handlers import WORKSPACE_AI_ACTION
from app.task_registry import PermanentTaskError, get_handler
from app.task_runner import run_one_task
from tests.api_helpers import create_project, owner_id, sign_in, sign_in_user


def _project_with_ai_mode(email, *, ai="suggestions_only"):
    client = sign_in(email)
    pid = create_project(client, "Workspace AI")
    if ai != "suggestions_only":
        assert client.put(f"/api/projects/{pid}/ai-settings", json={"ai_involvement": ai}).status_code == 200
    return client, pid


def _document(client, pid, title="Introduction"):
    return client.post(f"/api/projects/{pid}/documents", json={"title": title, "position": 0}).json()["id"]


def _source_with_excerpt(client, pid, title="Trial A", text="Output rose by 12 percent.", verified=True):
    sid = client.post(f"/api/projects/{pid}/sources", json={"title": title, "evidence_excerpt": text, "locator": "p1"}).json()["id"]
    if verified:
        client.post(f"/api/projects/{pid}/sources/{sid}/verify")
    return sid


def _excerpt_id(source_id):
    from app.models import SourceExcerpt

    with SessionLocal() as db:
        return str(db.scalars(select(SourceExcerpt.id).where(SourceExcerpt.source_id == uuid.UUID(source_id))).first())


def _request(client, pid, **overrides):
    body = {"action": "challenge", "text": "Output rose in every country studied.", "document_id": None}
    body.update(overrides)
    return client.post(f"/api/projects/{pid}/ai/suggestions", json=body)


def _reply(fake_llm, payload):
    fake_llm.handler = lambda request: {"choices": [{"message": {"content": json.dumps(payload)}}]}


def _run_workspace_task(payload):
    """Run the task as the project's owner unless the payload names another requester."""
    handler = get_handler(WORKSPACE_AI_ACTION)
    handler(SimpleNamespace(payload={"actor": owner_id(payload["project_id"]), **payload}, ensure_owned=lambda _db=None: None, finish=lambda _db: None))


def _suggestions(pid):
    with SessionLocal() as db:
        return db.scalars(select(AiSuggestion).where(AiSuggestion.project_id == uuid.UUID(pid)).order_by(AiSuggestion.created_at)).all()


def _audit(pid, action):
    with SessionLocal() as db:
        rows = db.scalars(select(AuditEvent).where(AuditEvent.project_id == uuid.UUID(pid), AuditEvent.action == action)).all()
        return [dict(r.payload_json or {}) for r in rows]


def test_with_ai_off_nothing_is_queued_and_the_code_says_why(fake_llm):
    client, pid = _project_with_ai_mode("wai-off@example.com", ai="off")
    doc = _document(client, pid)
    response = _request(client, pid, document_id=doc)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "ai_off"
    assert fake_llm.requests == []


@pytest.mark.parametrize(
    "email,action,code",
    [
        pytest.param(
            "wai-level@example.com", "clearer_sentence", "ai_level_too_low",
            id="clearer-sentence-needs-the-full-level",
        ),
        pytest.param(
            "wai-nosrc@example.com", "find_evidence", "no_sources",
            id="find-evidence-refuses-a-project-with-no-sources",
        ),
    ],
)
def test_an_action_a_project_cannot_satisfy_is_refused_with_its_code(fake_llm, email, action, code):
    client, pid = _project_with_ai_mode(email)
    doc = _document(client, pid)
    response = _request(client, pid, action=action, document_id=doc)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == code


def test_a_locked_document_is_never_sent(fake_llm):
    client, pid = _project_with_ai_mode("wai-lock@example.com")
    doc = _document(client, pid)
    assert client.patch(f"/api/projects/{pid}/documents/{doc}", json={"ai_locked": True}).status_code == 200
    response = _request(client, pid, document_id=doc)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "ai_locked"
    assert fake_llm.requests == []


def test_text_must_be_present_and_capped(fake_llm):
    client, pid = _project_with_ai_mode("wai-text@example.com")
    doc = _document(client, pid)
    assert _request(client, pid, text="   ", document_id=doc).status_code == 422
    assert _request(client, pid, text="x" * 2001, document_id=doc).status_code == 422


def test_exactly_one_target_is_required(fake_llm):
    client, pid = _project_with_ai_mode("wai-target@example.com")
    assert _request(client, pid).status_code == 422
    doc = _document(client, pid)
    note = str(uuid.uuid4())
    assert _request(client, pid, document_id=doc, note_id=note).status_code == 422


def test_a_valid_request_queues_one_task_and_audits_without_the_text(fake_llm):
    client, pid = _project_with_ai_mode("wai-queue@example.com")
    doc = _document(client, pid)
    response = _request(client, pid, document_id=doc)
    assert response.status_code == 202
    task_id = uuid.UUID(response.json()["task_id"])
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.type == WORKSPACE_AI_ACTION and task.status.value == "queued"
    [requested] = _audit(pid, "ai.requested")
    assert requested["action"] == "challenge" and requested["input_chars"] == len("Output rose in every country studied.")
    assert "Output rose" not in json.dumps(requested)
    assert fake_llm.requests == []  # queued, not yet sent


def test_preview_says_where_the_text_would_go_and_sends_nothing(fake_llm):
    client, pid = _project_with_ai_mode("wai-preview@example.com")
    doc = _document(client, pid)
    before = len(_suggestions(pid))
    response = client.post(f"/api/projects/{pid}/ai/suggestions/preview", json={"action": "challenge", "text": "One two three.", "document_id": doc})
    assert response.status_code == 200
    body = response.json()
    assert body["words"] == 3 and body["model_route"] == "standard" and body["sends_to"] == "the project's standard model"
    assert fake_llm.requests == []
    assert len(_suggestions(pid)) == before


def test_the_handler_stores_one_suggestion_per_comment_with_the_record_of_what_was_sent(fake_llm):
    client, pid = _project_with_ai_mode("wai-handler@example.com")
    doc = _document(client, pid)
    text = "Output rose in every country studied."
    _reply(fake_llm, {"items": [{"text": "Which countries, and how many?"}, {"text": "Does this hold outside the trial?"}]})
    _run_workspace_task({"project_id": pid, "action": "challenge", "text": text, "document_id": doc})

    rows = _suggestions(pid)
    assert [r.content for r in rows] == ["Which countries, and how many?", "Does this hold outside the trial?"]
    for row in rows:
        assert row.action == "challenge" and row.target_kind == "document" and row.target_id == doc
        assert row.input_hash == hashlib.sha256(text.encode()).hexdigest() and row.input_chars == len(text)
        assert row.model_id == "fake-model" and row.prompt_version == "workspace_challenge@1"
    [sent] = fake_llm.requests
    body = json.loads(sent.content)
    assert "SELECTED TEXT" in body["messages"][-1]["content"] and text in body["messages"][-1]["content"]
    assert len(_audit(pid, "ai.proposed")) == 1


def test_a_reply_naming_an_unsent_source_stores_nothing_and_fails_loudly(fake_llm):
    client, pid = _project_with_ai_mode("wai-unknown@example.com")
    doc = _document(client, pid)
    _source_with_excerpt(client, pid)
    _reply(fake_llm, {"items": [{"source_id": str(uuid.uuid4()), "excerpt_id": str(uuid.uuid4()), "stance": "supports", "why": "Trust me."}]})
    with pytest.raises(PermanentTaskError):
        _run_workspace_task({"project_id": pid, "action": "find_evidence", "text": "Output rose.", "document_id": doc})
    assert _suggestions(pid) == []
    [failed] = _audit(pid, "ai.failed")
    assert failed["code"] == "unknown_source"


def test_evidence_suggestions_keep_the_source_and_stance_and_the_model_sees_only_sent_excerpts(fake_llm):
    client, pid = _project_with_ai_mode("wai-evidence@example.com")
    doc = _document(client, pid)
    sid = _source_with_excerpt(client, pid)
    excerpt_id = _excerpt_id(sid)
    _reply(fake_llm, {"items": [{"source_id": sid, "excerpt_id": excerpt_id, "stance": "supports", "why": "Same direction of effect."}]})
    _run_workspace_task({"project_id": pid, "action": "find_evidence", "text": "Output rose.", "document_id": doc})
    [row] = _suggestions(pid)
    assert row.evidence_json == [{"source_id": sid, "excerpt_id": excerpt_id, "stance": "supports"}]
    [sent] = fake_llm.requests
    assert "Output rose by 12 percent." in json.dumps(json.loads(sent.content))


def test_a_reply_that_repeats_the_prompt_is_refused(fake_llm):
    client, pid = _project_with_ai_mode("wai-leak@example.com")
    doc = _document(client, pid)
    from app.prompt_registry import load_prompt

    system = load_prompt("workspace_challenge", 1).system
    _reply(fake_llm, {"items": [{"text": system[:200]}]})
    with pytest.raises(PermanentTaskError):
        _run_workspace_task({"project_id": pid, "action": "challenge", "text": "A claim.", "document_id": doc})
    assert _suggestions(pid) == []
    [failed] = _audit(pid, "ai.failed")
    assert failed["code"] == "leaked_prompt"


def test_a_stored_workspace_suggestion_is_decided_through_the_shared_accept_endpoint(fake_llm):
    client, pid = _project_with_ai_mode("wai-accept@example.com")
    doc = _document(client, pid)
    _reply(fake_llm, {"items": [{"text": "Which countries?"}]})
    _run_workspace_task({"project_id": pid, "action": "challenge", "text": "A claim.", "document_id": doc})
    [row] = _suggestions(pid)
    accepted = client.post(f"/api/projects/{pid}/suggestions/{row.id}/accept")
    assert accepted.status_code == 200
    assert accepted.json()["state"] == "accepted"


def test_the_list_says_which_workspace_action_made_each_suggestion(fake_llm):
    client, pid = _project_with_ai_mode("wai-list@example.com")
    doc = _document(client, pid)
    _reply(fake_llm, {"items": [{"text": "Which countries?"}]})
    _run_workspace_task({"project_id": pid, "action": "challenge", "text": "A claim.", "document_id": doc})
    [row] = client.get(f"/api/projects/{pid}/suggestions?target_kind=document&target_id={doc}").json()
    assert row["action"] == "challenge"


def _join(owner, member, pid, email, role):
    invited = owner.post(f"/api/projects/{pid}/members", json={"email": email, "role": role})
    assert invited.status_code == 202
    path = f"/api/projects/{pid}/members/invitations/{invited.json()['invitation_id']}/accept"
    assert member.post(path).status_code == 201


def _queued_by_a_co_author(prefix):
    """A request queued by a co-author, so the owner can take their access away."""
    owner, pid = _project_with_ai_mode(f"{prefix}-owner@example.com")
    email = f"{prefix}-author@example.com"
    member, member_id = sign_in_user(email)
    _join(owner, member, pid, email, "co_author")
    queued = _request(member, pid, document_id=_document(owner, pid))
    assert queued.status_code == 202
    return SimpleNamespace(
        owner=owner, member=member, member_id=member_id, email=email, pid=pid, task_id=uuid.UUID(queued.json()["task_id"]),
    )


def _remove(case):
    assert case.owner.delete(f"/api/projects/{case.pid}/members/{case.member_id}").status_code == 204


def _make_reviewer(case):
    _remove(case)
    _join(case.owner, case.member, case.pid, case.email, "reviewer")


def _archive(case):
    assert case.owner.post(f"/api/projects/{case.pid}/archive").status_code == 200


def _erase(case):
    assert case.member.post("/api/auth/erase-account", json={"confirm_email": case.email}).status_code == 204


REVOCATIONS = [
    pytest.param(_remove, "requester_access_revoked", id="removed"),
    pytest.param(_make_reviewer, "requester_access_revoked", id="reduced-to-reviewer"),
    pytest.param(_erase, "requester_access_revoked", id="account-erased"),
    pytest.param(_archive, "project_archived", id="project-archived"),
]


def _assert_denied(case, code, *, stage):
    with SessionLocal() as db:
        task = db.get(Task, case.task_id)
        assert task.status == TaskStatus.failed and task.attempts == 1  # not retried
        assert "text" not in task.payload
        events = db.scalars(
            select(AuditEvent).where(AuditEvent.project_id == uuid.UUID(case.pid), AuditEvent.action == "ai.failed")
        ).all()
        assert [(e.actor, e.payload_json) for e in events] == [
            (case.member_id, {"action": "challenge", "code": code, "stage": stage})
        ]
    assert _suggestions(case.pid) == []
    assert _audit(case.pid, "ai.proposed") == []


@pytest.mark.parametrize("revoke,code", REVOCATIONS)
def test_a_queued_request_sends_nothing_once_its_requester_lost_access(fake_llm, request, revoke, code):
    case = _queued_by_a_co_author(f"wai-pre-{request.node.callspec.id}")
    revoke(case)
    assert run_one_task(task_id=case.task_id) is True
    assert fake_llm.requests == []
    _assert_denied(case, code, stage="before_send")


@pytest.mark.real_db  # the revocation must commit from a second connection while the task is running
@pytest.mark.parametrize("revoke,code", REVOCATIONS)
def test_an_answer_is_discarded_when_access_is_lost_during_the_model_call(fake_llm, request, revoke, code):
    case = _queued_by_a_co_author(f"wai-mid-{request.node.callspec.id}")

    def revoke_then_answer(_request):
        revoke(case)  # would hang here if the task held a lock during the call
        return {"choices": [{"message": {"content": json.dumps({"items": [{"text": "Which countries?"}]})}}]}

    fake_llm.handler = revoke_then_answer
    assert run_one_task(task_id=case.task_id) is True
    assert len(fake_llm.requests) == 1
    _assert_denied(case, code, stage="before_save")


def test_a_co_author_who_keeps_access_still_gets_a_suggestion(fake_llm):
    case = _queued_by_a_co_author("wai-kept")
    _reply(fake_llm, {"items": [{"text": "Which countries?"}]})
    assert run_one_task(task_id=case.task_id) is True
    assert [row.content for row in _suggestions(case.pid)] == ["Which countries?"]


def test_a_request_without_a_person_behind_it_is_refused(fake_llm):
    client, pid = _project_with_ai_mode("wai-noperson@example.com")
    doc = _document(client, pid)
    with pytest.raises(PermanentTaskError):
        _run_workspace_task({"project_id": pid, "action": "challenge", "text": "A claim.", "document_id": doc, "actor": None})
    assert fake_llm.requests == []
    [failed] = _audit(pid, "ai.failed")
    assert failed["code"] == "requester_access_revoked"


@pytest.mark.real_db  # row locks only show between two connections
def test_access_cannot_change_between_the_last_check_and_the_save():
    _, pid = _project_with_ai_mode("wai-race@example.com")
    with SessionLocal() as saving:
        RequesterAccess(uuid.UUID(pid), owner_id(pid), "test").before_save(saving)
        for row in (select(Project).where(Project.id == uuid.UUID(pid)), select(User).where(User.id == uuid.UUID(owner_id(pid)))):
            with SessionLocal() as revoking, pytest.raises(OperationalError):
                revoking.scalar(row.with_for_update(nowait=True))
