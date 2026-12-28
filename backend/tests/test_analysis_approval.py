"""X.296: a formal analysis run belongs to the G8 approval it was made under, and G9 rests only on current ones."""

import uuid

import pytest
from sqlalchemy import select

from app import analysis_runner
from app.database import SessionLocal
from app.models import AuditEvent, GateCode, Project, ProjectStage
from app.routers import analysis_plan as router_module
from gate_helpers import approve_earlier_gates
from tests.api_helpers import create_project, sign_in
from tests.test_analysis_run_api import DIGEST, _local_python, _settings

CSV = "x,y\n1,2\n2,4\n3,7\n"
SPEC = {"tests": ["descriptives"], "variables": ["x", "y"], "seed": 1}


@pytest.fixture(autouse=True)
def sandbox(monkeypatch):
    monkeypatch.setattr(router_module, "get_settings", _settings(DIGEST))
    monkeypatch.setattr(analysis_runner, "_default_executor", _local_python)


def _analysis_project(research_type=None):
    client = sign_in(f"g8-{uuid.uuid4().hex}@example.com")
    pid = create_project(client, "Approval")
    if research_type:
        assert client.put(f"/api/projects/{pid}/research-type", json={"name": research_type}).status_code == 200
    return client, f"/api/projects/{pid}"


def _dataset(client, base):
    return client.post(f"{base}/datasets", json={"name": "wave", "csv_text": CSV}).json()["id"]


def _locked_plan(client, base, dataset, **changes):
    plan = client.post(f"{base}/datasets/{dataset}/analysis-plans", json={**SPEC, **changes})
    assert plan.status_code == 201, plan.text
    plan_id = plan.json()["id"]
    assert client.post(f"{base}/analysis-plans/{plan_id}/lock").status_code == 200
    return plan_id


def _approve_g8(client, base):
    approve_earlier_gates(base.rsplit("/", 1)[1], GateCode.G8)
    response = client.post(f"{base}/gates/G8/approve")
    assert response.status_code == 200, response.text


def _set_stage(base, stage):
    with SessionLocal() as db:
        db.get(Project, uuid.UUID(base.rsplit("/", 1)[1])).stage = stage
        db.commit()


def _reenter(client, base):
    response = client.post(f"{base}/stage/reenter", json={"stage": "plan_locked", "reason": "Plan needs another look."})
    assert response.status_code == 200, response.text


def _run_plan(client, base, plan_id):
    return client.post(f"{base}/analysis-plans/{plan_id}/runs")


def _confirmed_map(client, base):
    findings = client.post(f"{base}/interpretation/generate")
    assert findings.status_code == 201, findings.text
    for finding in findings.json():
        assert client.post(f"{base}/interpretation/findings/{finding['id']}/review", json={"decision": "confirmed"}).status_code == 200
    return {finding["analysis_run_id"] for finding in findings.json()}


def _unmet_for_g9(client, base):
    response = client.post(f"{base}/gates/G9/approve")
    assert response.status_code == 409, response.text
    return {row["id"]: row["message"] for row in response.json()["detail"]["required"]}


def test_a_locked_plan_is_not_run_before_g8_is_approved(monkeypatch):
    client, base = _analysis_project()
    plan_id = _locked_plan(client, base, _dataset(client, base))
    calls = []
    monkeypatch.setattr(analysis_runner, "_default_executor", lambda *args: calls.append(args))
    refused = _run_plan(client, base, plan_id)
    assert refused.status_code == 409 and "G8 must be approved" in refused.json()["detail"]
    assert calls == [] and client.get(f"{base}/analysis-plans/{plan_id}/runs").json() == []


def test_after_reentry_and_reapproval_only_a_fresh_run_satisfies_g9_and_the_old_one_is_kept():
    client, base = _analysis_project()
    plan_id = _locked_plan(client, base, _dataset(client, base))
    _approve_g8(client, base)
    _set_stage(base, ProjectStage.plan_locked)
    old = _run_plan(client, base, plan_id).json()["id"]
    assert _confirmed_map(client, base) == {old}

    _reenter(client, base)
    assert _run_plan(client, base, plan_id).status_code == 409
    _approve_g8(client, base)
    unmet = _unmet_for_g9(client, base)
    assert {"EC-12.2", "EC-12.3"} <= unmet.keys()

    fresh = _run_plan(client, base, plan_id)
    assert fresh.status_code == 201, fresh.text
    unmet = _unmet_for_g9(client, base)
    assert "EC-12.2" not in unmet and "not made under the current G8 approval" in unmet["EC-12.3"]

    assert _confirmed_map(client, base) == {fresh.json()["id"]}
    approved = client.post(f"{base}/gates/G9/approve")
    assert approved.status_code == 200, approved.text
    runs = client.get(f"{base}/analysis-plans/{plan_id}/runs").json()
    assert {run["id"] for run in runs} == {old, fresh.json()["id"]}
    assert len({run["g8_approved_at"] for run in runs}) == 2


@pytest.mark.real_db
@pytest.mark.parametrize("approve_again", [False, True])
def test_a_result_is_discarded_when_g8_changes_while_the_script_runs(monkeypatch, approve_again):
    """Real connections: the re-entry would wait on the run if the run held the project row."""
    client, base = _analysis_project()
    plan_id = _locked_plan(client, base, _dataset(client, base))
    _approve_g8(client, base)
    _set_stage(base, ProjectStage.plan_locked)

    def reenter_meanwhile(argv, env, timeout):
        _reenter(client, base)
        if approve_again:
            _approve_g8(client, base)
        return _local_python(argv, env, timeout)
    monkeypatch.setattr(analysis_runner, "_default_executor", reenter_meanwhile)

    refused = _run_plan(client, base, plan_id)
    assert refused.status_code == 409 and "discarded" in refused.json()["detail"]
    assert client.get(f"{base}/analysis-plans/{plan_id}/runs").json() == []
    with SessionLocal() as db:
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "analysis.run_discarded")) is not None


def test_a_robustness_variant_is_neither_a_formal_run_nor_part_of_the_g9_map():
    client, base = _analysis_project()
    plan_id = _locked_plan(client, base, _dataset(client, base))
    _approve_g8(client, base)
    formal = _run_plan(client, base, plan_id).json()["id"]
    check = client.post(f"{base}/analysis-plans/{plan_id}/runs/{formal}/robustness",
                        json={"kind": "alternative_spec", "drop_variable": "y"})
    assert check.status_code == 201, check.text
    refused = _run_plan(client, base, check.json()["compare_plan_id"])
    assert refused.status_code == 409 and "did not approve this plan" in refused.json()["detail"]
    assert _confirmed_map(client, base) == {formal}


def test_a_preregistered_study_runs_only_the_bound_plan():
    client, base = _analysis_project("experimental")
    assert client.post(f"{base}/analysis-preregistration", json=SPEC).status_code == 201
    _approve_g8(client, base)
    dataset = _dataset(client, base)
    bound = client.post(f"{base}/datasets/{dataset}/bind-preregistration").json()["id"]
    _set_stage(base, ProjectStage.plan_locked)
    _reenter(client, base)
    other = _locked_plan(client, base, dataset, variables=["x"])
    _approve_g8(client, base)
    assert _run_plan(client, base, other).status_code == 409
    assert _run_plan(client, base, bound).status_code == 201


def test_a_research_type_without_g8_still_runs_and_maps_a_locked_plan():
    client, base = _analysis_project("qualitative")
    plan_id = _locked_plan(client, base, _dataset(client, base))
    run = _run_plan(client, base, plan_id)
    assert run.status_code == 201, run.text
    assert run.json()["g8_approved_at"] is None
    assert _confirmed_map(client, base) == {run.json()["id"]}
