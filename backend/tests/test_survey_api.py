import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select

from app import research_types, survey_google_forms as gf
from app.config import Settings
from app.database import SessionLocal
from app.main import app
from app.models import Gate, GateCode, GateStatus, Project
from app.routers import datasets as router_module


@pytest.fixture()
def owner():
    client = TestClient(app)
    client.post("/api/auth/development/login", json={"email": f"sv-{uuid.uuid4().hex}@example.com", "display_name": "S"})
    pid = client.post("/api/projects", json={"title": "Survey"}).json()["id"]
    return client, pid


def _settings(token, forms=None):
    return lambda: SimpleNamespace(
        google_forms_access_token=SecretStr(token) if token else None,
        google_forms_project_forms={uuid.UUID(p): ids for p, ids in (forms or {}).items()},
    )


def _set_g7(pid, status):
    with SessionLocal() as db:
        db.scalar(select(Gate).where(Gate.project_id == uuid.UUID(pid), Gate.code == GateCode.G7)).status = status
        db.commit()


def _no_provider_call(monkeypatch):
    monkeypatch.setattr(gf, "fetch_table", lambda *a, **kw: pytest.fail("the Forms API must not be called"))


def test_google_forms_import_is_503_without_a_token(owner, monkeypatch):
    monkeypatch.setattr(router_module, "get_settings", _settings(None))
    client, pid = owner
    r = client.post(f"/api/projects/{pid}/datasets/google-forms", json={"form_id": "F1", "name": "wave1"})
    assert r.status_code == 503
    assert "GOOGLE_FORMS_ACCESS_TOKEN" in r.json()["detail"]
    assert client.get(f"/api/projects/{pid}/datasets").json() == []


def test_google_forms_import_stores_a_raw_hashed_version(owner, monkeypatch):
    client, pid = owner
    _set_g7(pid, GateStatus.approved)
    monkeypatch.setattr(router_module, "get_settings", _settings("tok", {pid: ["F1"]}))
    monkeypatch.setattr(gf, "fetch_table", lambda form_id, token, **kw: (
        ["response_id", "created_at", "submitted_at", "Age"],
        [["r1", "2026-10-01T10:00:00Z", "2026-10-01T10:05:00Z", "34"]],
    ))
    r = client.post(f"/api/projects/{pid}/datasets/google-forms", json={"form_id": "F1", "name": "wave1"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == "raw" and body["row_count"] == 1 and body["intact"] is True
    assert body["column_names"][-1] == "Age"


def test_bad_form_id_is_422_and_upstream_failure_is_502(owner, monkeypatch):
    client, pid = owner
    _set_g7(pid, GateStatus.approved)
    monkeypatch.setattr(router_module, "get_settings", _settings("tok", {pid: ["F1"]}))
    bad = client.post(f"/api/projects/{pid}/datasets/google-forms", json={"form_id": "../x", "name": "w"})
    assert bad.status_code == 422

    def boom(form_id, token, **kw):
        raise gf.SurveyError("Google Forms refused the access token.")
    monkeypatch.setattr(gf, "fetch_table", boom)
    up = client.post(f"/api/projects/{pid}/datasets/google-forms", json={"form_id": "F1", "name": "w"})
    assert up.status_code == 502 and "token" in up.json()["detail"]


@pytest.mark.parametrize("own_forms", [None, ["F2"], ["f1"]], ids=["no-forms", "other-form", "case-differs"])
def test_google_forms_import_refuses_a_form_not_bound_to_the_project(owner, monkeypatch, own_forms):
    client, pid = owner
    _set_g7(pid, GateStatus.approved)
    forms = {str(uuid.uuid4()): ["F1"], **({pid: own_forms} if own_forms else {})}
    monkeypatch.setattr(router_module, "get_settings", _settings("tok", forms))
    _no_provider_call(monkeypatch)

    r = client.post(f"/api/projects/{pid}/datasets/google-forms", json={"form_id": "F1", "name": "wave1"})

    assert r.status_code == 403
    assert "GOOGLE_FORMS_PROJECT_FORMS" in r.json()["detail"]
    assert client.get(f"/api/projects/{pid}/datasets").json() == []


@pytest.mark.parametrize("gate_status", [GateStatus.pending, GateStatus.rejected])
def test_google_forms_import_needs_g7_approval_before_google_is_contacted(owner, monkeypatch, gate_status):
    client, pid = owner
    _set_g7(pid, gate_status)
    monkeypatch.setattr(router_module, "get_settings", _settings("tok", {pid: ["F1"]}))
    _no_provider_call(monkeypatch)

    r = client.post(f"/api/projects/{pid}/datasets/google-forms", json={"form_id": "F1", "name": "wave1"})

    assert r.status_code == 409 and "G7" in r.json()["detail"]
    assert client.get(f"/api/projects/{pid}/datasets").json() == []


def test_a_no_participants_g7_does_not_authorize_survey_import(owner, monkeypatch):
    client, pid = owner
    _set_g7(pid, GateStatus.approved)
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(pid))
        project.research_type = "literature_review"
        project.stage_plan_json = research_types.load_research_type("literature_review").model_dump(mode="json")
        db.commit()
    monkeypatch.setattr(router_module, "get_settings", _settings("tok", {pid: ["F1"]}))
    _no_provider_call(monkeypatch)

    r = client.post(f"/api/projects/{pid}/datasets/google-forms", json={"form_id": "F1", "name": "wave1"})

    assert r.status_code == 409 and "no human participants" in r.json()["detail"]


def test_responses_are_not_stored_if_g7_is_reopened_during_the_import(owner, monkeypatch):
    client, pid = owner
    _set_g7(pid, GateStatus.approved)
    monkeypatch.setattr(router_module, "get_settings", _settings("tok", {pid: ["F1"]}))

    def reopen_then_answer(form_id, token, **kw):
        _set_g7(pid, GateStatus.pending)
        return ["response_id"], [["r1"]]
    monkeypatch.setattr(gf, "fetch_table", reopen_then_answer)

    r = client.post(f"/api/projects/{pid}/datasets/google-forms", json={"form_id": "F1", "name": "wave1"})

    assert r.status_code == 409 and "G7" in r.json()["detail"]
    assert client.get(f"/api/projects/{pid}/datasets").json() == []


def test_form_bindings_load_from_the_environment_and_refuse_a_shared_form(monkeypatch):
    first, second = uuid.uuid4(), uuid.uuid4()
    monkeypatch.setenv("GOOGLE_FORMS_PROJECT_FORMS", f'{{"{first}": ["F1", "F2"], "{second}": ["F3"]}}')
    assert Settings(_env_file=None).google_forms_project_forms == {first: ["F1", "F2"], second: ["F3"]}

    monkeypatch.setenv("GOOGLE_FORMS_PROJECT_FORMS", f'{{"{first}": ["F1"], "{second}": ["F1"]}}')
    with pytest.raises(ValidationError, match="more than one project"):
        Settings(_env_file=None)


def test_quality_route_flags_rows_and_creates_no_version(owner):
    client, pid = owner
    text = "response_id,created_at,submitted_at,q1,check\nr1,t,t,3,pick 3\nr2,t,t,3,pick 1\n"
    raw = client.post(f"/api/projects/{pid}/datasets", json={"name": "s", "csv_text": text}).json()
    r = client.post(
        f"/api/projects/{pid}/datasets/{raw['id']}/quality",
        json={"attention": {"check": "pick 3"}, "straightline_min_items": 2},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["flagged_count"] == 1 and body["flags"][0]["response_id"] == "r2"
    assert body["removes_rows"] is False
    assert len(client.get(f"/api/projects/{pid}/datasets").json()) == 1


def test_quality_route_rejects_unknown_attention_column(owner):
    client, pid = owner
    raw = client.post(f"/api/projects/{pid}/datasets", json={"name": "s", "csv_text": "a\n1\n"}).json()
    r = client.post(f"/api/projects/{pid}/datasets/{raw['id']}/quality", json={"attention": {"zzz": "x"}})
    assert r.status_code == 422


def test_quality_route_refuses_mixed_timestamps_as_422_not_500(owner):
    client, pid = owner
    text = "response_id,created_at,submitted_at,q1\nr1,2026-10-01T10:00:00,2026-10-01T10:05:00+00:00,3\n"
    raw = client.post(f"/api/projects/{pid}/datasets", json={"name": "s", "csv_text": text}).json()
    r = client.post(
        f"/api/projects/{pid}/datasets/{raw['id']}/quality",
        json={"start_column": "created_at"},
    )
    assert r.status_code == 422, r.text
    assert "mix a time zone" in r.json()["detail"]


def test_quality_route_runs_grid_and_speeder_checks_only_when_named(owner):
    client, pid = owner
    text = (
        "response_id,created_at,submitted_at,Age,q1,q2,q3\n"
        "r1,2026-10-01T10:00:00+00:00,2026-10-01T10:00:00+00:00,34,3,3,3\n"
    )
    raw = client.post(f"/api/projects/{pid}/datasets", json={"name": "s", "csv_text": text}).json()
    url = f"/api/projects/{pid}/datasets/{raw['id']}/quality"
    not_named = client.post(url, json={"straightline_min_items": 3}).json()
    assert not_named["flags"] == [] and not_named["checks"] == {"straight_lining": False, "speeder": False}
    named = client.post(url, json={"straightline_min_items": 3, "grid_columns": ["q1", "q2", "q3"],
                                   "start_column": "created_at"}).json()
    reasons = named["flags"][0]["reasons"]
    assert "straight_lined" in reasons and "speeder" in reasons
    assert named["checks"] == {"straight_lining": True, "speeder": True}
