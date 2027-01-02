"""Every model and embedding call leaves one provenance row (X.281): the actual model, the endpoint host, digests of
what was sent and returned, and how the call ended. The texts themselves are never stored."""

import hashlib
import json
import types
import uuid

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.agent import embeddings as embeddings_module
from app.agent.embeddings import OpenAICompatibleEmbeddings
from app.agent.llm import LLMConfigurationError, LLMResponseError, OpenAICompatibleLLM
from app.config import get_settings
from app.database import SessionLocal
from app.llm_usage import ProjectMeter
from app.models import AiCall, LlmUsage
from app.prompt_registry import load_prompt
from tests.api_helpers import sign_in_user


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.fixture
def pid():
    client, _ = sign_in_user(f"prov-{uuid.uuid4().hex[:8]}@example.com")
    return client.post("/api/projects", json={"title": "Provenance"}).json()["id"]


def _meter(pid, purpose="research_run"):
    return ProjectMeter(uuid.UUID(pid), get_settings(), purpose=purpose)


def _calls(pid):
    with SessionLocal() as db:
        rows = db.scalars(select(AiCall).where(AiCall.project_id == uuid.UUID(pid)).order_by(AiCall.created_at)).all()
        db.expunge_all()
        return rows


def test_an_answered_chat_call_records_model_digests_and_prompt_without_the_text(fake_llm, pid):
    prompt = load_prompt("evidence_synthesis", 4)
    fake_llm.handler = lambda request: {"choices": [{"message": {"content": "The secret answer."}}], "usage": {"total_tokens": 7}}

    answer = OpenAICompatibleLLM(get_settings(), meter=_meter(pid)).complete(prompt.system, "the private question")

    (row,) = _calls(pid)
    assert answer == "The secret answer."
    assert (row.kind, row.outcome, row.model, row.provider) == ("chat", "success", "fake-model", "llm.test")
    assert row.system_prompt_sha256 == _sha(prompt.system)
    assert prompt.ref in row.prompt_candidates
    assert row.input_sha256 == _sha(json.dumps([prompt.system, "the private question"], ensure_ascii=False))
    assert row.output_sha256 == _sha("The secret answer.")
    assert row.parameters == {"temperature": 0.1, "max_tokens": 1800}
    assert row.error_type is None
    with SessionLocal() as db:
        assert db.get(LlmUsage, row.usage_id).total_tokens == 7  # linked to the metering row of this call
    stored = json.dumps([getattr(row, c.name) for c in AiCall.__table__.columns], default=str)
    assert "the private question" not in stored and "The secret answer." not in stored


@pytest.mark.parametrize(
    ("handler", "outcome", "error_type"),
    [
        (lambda r: httpx.Response(429, json={"error": {"code": "insufficient_quota"}}), "quota", "LLMQuotaError"),
        (lambda r: httpx.Response(400, json={}), "http_error", "LLMResponseError"),
        (lambda r: httpx.Response(503, json={}), "http_error", "LLMResponseError"),  # three attempts, still one call
        (lambda r: httpx.Response(200, content=b"not json"), "invalid_json", "LLMResponseError"),
        (lambda r: {"choices": []}, "unexpected_response", None),
        (lambda r: {"choices": [{"message": {"content": ""}}]}, "empty_answer", None),
    ],
    ids=["quota", "rejected", "server-error-after-retries", "invalid-json", "unexpected-shape", "empty-answer"],
)
def test_every_chat_call_that_does_not_answer_records_one_row_saying_how_it_ended(
    fake_llm, pid, handler, outcome, error_type
):
    fake_llm.handler = handler

    with pytest.raises(LLMResponseError):
        OpenAICompatibleLLM(get_settings(), meter=_meter(pid)).complete("system", "user")

    (row,) = _calls(pid)
    assert row.outcome == outcome
    assert row.output_sha256 is None
    assert row.error_type == error_type


def test_a_call_refused_by_the_project_budget_is_recorded_and_never_reaches_the_model(fake_llm, pid, monkeypatch):
    monkeypatch.setattr(get_settings(), "project_token_budget", 10)
    with SessionLocal() as db:
        db.add(LlmUsage(project_id=uuid.UUID(pid), purpose="research_run", model="m", total_tokens=50))
        db.commit()

    with pytest.raises(LLMConfigurationError, match="token budget"):
        OpenAICompatibleLLM(get_settings(), meter=_meter(pid)).complete("system", "user")

    (row,) = _calls(pid)
    assert (row.outcome, row.usage_id, row.error_type) == ("refused", None, "LLMBudgetExceeded")
    assert fake_llm.requests == []


def test_a_quota_fallback_records_one_row_for_each_model_that_was_actually_called(fake_llm, pid, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_quota_fallback_to_local", True)
    monkeypatch.setattr(settings, "local_llm_api_base_url", "http://local-llm.test/v1")
    monkeypatch.setattr(settings, "local_llm_model", "local-model")
    monkeypatch.setattr(settings, "local_llm_api_key", SecretStr("local-key"))
    fake_llm.handler = lambda request: (
        httpx.Response(429, json={"error": {"code": "insufficient_quota"}})
        if request.url.host == "llm.test"
        else {"choices": [{"message": {"content": "Local fallback."}}]}
    )

    OpenAICompatibleLLM(settings, meter=_meter(pid)).complete("system", "user")

    first, second = _calls(pid)
    assert (first.model, first.provider, first.outcome) == ("fake-model", "llm.test", "quota")
    assert (second.model, second.provider, second.outcome) == ("local-model", "local-llm.test", "success")


def _mock_embeddings(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        embeddings_module, "httpx",
        types.SimpleNamespace(Client=lambda **kw: httpx.Client(transport=transport, **kw), HTTPError=httpx.HTTPError),
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_api_base_url", "http://llm.test/v1")
    monkeypatch.setattr(settings, "llm_api_key", SecretStr("k"))
    monkeypatch.setattr(settings, "embedding_model", "emb-1")
    return settings


def test_embedding_calls_record_provenance_for_success_and_for_failure(monkeypatch, pid):
    ok = {"data": [{"index": 0, "embedding": [0.5, 0.5]}, {"index": 1, "embedding": [0.1, 0.9]}]}
    settings = _mock_embeddings(monkeypatch, lambda request: httpx.Response(200, json=ok))
    OpenAICompatibleEmbeddings(settings, meter=_meter(pid, "clustering")).embed(["alpha", "beta"])

    settings = _mock_embeddings(monkeypatch, lambda request: httpx.Response(200, json={"data": []}))
    with pytest.raises(LLMResponseError):
        OpenAICompatibleEmbeddings(settings, meter=_meter(pid, "clustering")).embed(["alpha", "beta"])

    def unreachable(request):
        raise httpx.ConnectError("down", request=request)

    settings = _mock_embeddings(monkeypatch, unreachable)
    with pytest.raises(LLMResponseError):
        OpenAICompatibleEmbeddings(settings, meter=_meter(pid, "clustering")).embed(["alpha", "beta"])

    good, wrong_shape, down = _calls(pid)
    assert (good.kind, good.outcome, good.model, good.purpose) == ("embedding", "success", "emb-1", "clustering")
    assert good.input_sha256 == _sha(json.dumps([None, json.dumps(["alpha", "beta"])]))
    assert good.parameters == {"inputs": 2} and good.system_prompt_sha256 is None and good.prompt_candidates == []
    assert wrong_shape.outcome == "unexpected_response"
    assert down.outcome == "unreachable" and down.error_type == "LLMResponseError"


def _signed_in_project(email_prefix):
    client, user_id = sign_in_user(f"{email_prefix}-{uuid.uuid4().hex[:8]}@example.com")
    pid = client.post("/api/projects", json={"title": "Provenance"}).json()["id"]
    return client, user_id, pid


def test_a_call_made_while_serving_a_request_records_the_signed_in_user(fake_llm):
    fake_llm.handler = lambda request: {"choices": [{"message": {"content": json.dumps(
        {"suggestions": [{"term": "working from home", "reason": "common phrase"}]})}}]}
    client, user_id, pid = _signed_in_project("prov-actor")

    response = client.post(
        f"/api/projects/{pid}/searches/suggest-synonyms", json={"block": {"label": "w", "terms": ["remote work"]}}
    )

    assert response.status_code == 200, response.text
    call = next(c for c in _calls(pid) if c.kind == "chat")
    assert (call.actor, call.task_id) == (user_id, None)


def test_a_call_made_by_a_worker_task_records_the_task_and_the_actor_in_its_payload(fake_llm):
    client, user_id, pid = _signed_in_project("prov-task")
    source_id = client.post(
        f"/api/projects/{pid}/sources", json={"title": "Release", "evidence_excerpt": "Output rose.", "locator": "p1"}
    ).json()["id"]
    client.post(f"/api/projects/{pid}/sources/{source_id}/verify")
    assert client.post(f"/api/projects/{pid}/research-runs", json={"question": "Did output rise at all?"}).status_code == 202

    from app import task_runner
    from app.models import Task

    while task_runner.run_one_task():
        pass

    with SessionLocal() as db:
        task = db.scalar(select(Task).where(Task.project_id == uuid.UUID(pid), Task.type == "research_run"))
        db.expunge(task)
    call = next(c for c in _calls(pid) if c.kind == "chat")
    assert call.task_id == task.id
    assert call.actor == str((task.payload or {}).get("actor") or "agent:worker")  # as the task handlers' own audit rows


def test_a_call_outside_any_request_or_task_has_no_actor_or_task(fake_llm, pid):
    OpenAICompatibleLLM(get_settings(), meter=_meter(pid)).complete("system", "user")

    (call,) = _calls(pid)
    assert (call.actor, call.task_id) == (None, None)


def test_schema_validation_of_each_answer_is_recorded_as_a_row_pointing_at_its_call(fake_llm, pid):
    replies = iter(["{}", '{"a": 1}'])
    fake_llm.handler = lambda request: {"choices": [{"message": {"content": next(replies)}}]}
    schema = {"type": "object", "required": ["a"]}

    value = OpenAICompatibleLLM(get_settings(), meter=_meter(pid)).complete_json("system", "user", schema)

    first, rejected, second, accepted = _calls(pid)
    assert value == {"a": 1}
    assert (first.kind, first.outcome, second.kind, second.outcome) == ("chat", "success", "chat", "success")
    assert (rejected.kind, rejected.outcome, rejected.parent_id) == ("validation", "schema_rejected", first.id)
    assert (accepted.kind, accepted.outcome, accepted.parent_id) == ("validation", "schema_accepted", second.id)
    assert accepted.input_sha256 == second.output_sha256  # the verdict is about exactly the answer that was stored


def test_a_structured_call_keeps_its_prompt_version_and_digests_the_schema_it_sent(fake_llm, pid):
    prompt = load_prompt("evidence_extraction", 1)
    fake_llm.handler = lambda request: {"choices": [{"message": {"content": '{"a": 1}'}}]}

    OpenAICompatibleLLM(get_settings(), meter=_meter(pid)).complete_json(
        prompt.system, "the private question", {"type": "object", "required": ["a"]}
    )

    call = next(c for c in _calls(pid) if c.kind == "chat")
    system, user = (m["content"] for m in json.loads(fake_llm.requests[0].content)["messages"])
    assert '"required":["a"]' in user
    assert prompt.ref in call.prompt_candidates
    assert call.input_sha256 == _sha(json.dumps([system, user], ensure_ascii=False))


def test_ai_call_rows_cannot_be_changed_or_removed(fake_llm, pid):
    from sqlalchemy import text

    OpenAICompatibleLLM(get_settings(), meter=_meter(pid)).complete("system", "user")

    with SessionLocal() as db:
        row = db.scalar(select(AiCall).where(AiCall.project_id == uuid.UUID(pid)))
        row.outcome = "error"
        with pytest.raises(ValueError, match="append-only"):
            db.flush()
        db.rollback()
    for statement in ("UPDATE ai_calls SET outcome = 'error'", "DELETE FROM ai_calls", "TRUNCATE ai_calls"):
        with SessionLocal() as db:
            with pytest.raises(Exception, match="append-only"):
                db.execute(text(statement))
            db.rollback()
    assert [c.outcome for c in _calls(pid)] == ["success"]


def test_a_budgeted_embedding_call_gives_back_its_reservation_and_links_its_usage(monkeypatch, pid):
    monkeypatch.setattr(get_settings(), "project_token_budget", 1_000_000)
    ok = {"data": [{"index": 0, "embedding": [0.5, 0.5]}], "usage": {"total_tokens": 4}}
    settings = _mock_embeddings(monkeypatch, lambda request: httpx.Response(200, json=ok))
    OpenAICompatibleEmbeddings(settings, meter=_meter(pid, "clustering")).embed(["alpha"])

    def refuse(request):
        return httpx.Response(400, json={})

    settings = _mock_embeddings(monkeypatch, refuse)
    with pytest.raises(LLMResponseError):
        OpenAICompatibleEmbeddings(settings, meter=_meter(pid, "clustering")).embed(["alpha"])

    with SessionLocal() as db:
        usage = db.scalars(select(LlmUsage).where(LlmUsage.project_id == uuid.UUID(pid))).all()
        db.expunge_all()
    assert [(u.model, u.total_tokens, u.reserved_tokens) for u in usage] == [("emb-1", 4, None)]
    good, failed = _calls(pid)
    assert good.usage_id == usage[0].id and failed.usage_id is None
