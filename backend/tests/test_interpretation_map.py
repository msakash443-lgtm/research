"""Findings-to-literature map, G9 review and gate wiring (M6.9, spec 5.10 and 8).

Covers `app.interpretation_map` (DB-aware generation/review), the new router
(`app/routers/interpretation.py`), and the real EC-12.2/EC-12.3 checks that now block G9's approval
(`app/exit_conditions.py`, `routers/gates.py::_OWN_GATE_ROW`).
"""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import exit_conditions, interpretation_map
from app.database import SessionLocal
from app.main import app
from app.models import (
    AnalysisPlan,
    AnalysisRun,
    DatasetVersion,
    Extraction,
    Gate,
    GateCode,
    InterpretationFinding,
    Project,
    ProjectStage,
    ScreeningDecision,
    Source,
    utcnow,
)
from gate_helpers import approve_earlier_gates
from tests.api_helpers import create_project, include_at_full_text, sign_in_user


def _prep(project_id: str, *, actor="test-setup", output_json=None, field_value=0.6, literature_value=0.3, run_before_g8=False):
    """Put the project at plan_locked with G1-G8 approved, one analysis run and one verified extraction
    whose fields overlap the run's output keys, so a map can be generated and classified. The run is
    bound to G8's approval, as the run endpoint does, unless `run_before_g8` (X.296)."""
    pid = uuid.UUID(str(project_id))
    output_json = output_json if output_json is not None else {"results": {"pearson_r": field_value}}
    with SessionLocal() as db:
        project = db.get(Project, pid)
        project.stage = ProjectStage.plan_locked
        dataset = DatasetVersion(
            project_id=pid, version_no=1, kind="raw", name="d1", content="x,y\n1,2\n", sha256="a" * 64,
            row_count=1, column_names=["x", "y"], created_by=actor,
        )
        db.add(dataset)
        db.flush()
        plan = AnalysisPlan(
            project_id=pid, dataset_id=dataset.id, spec_json={"tests": ["correlations"], "variables": ["x", "y"], "seed": 1},
            plan_sha256="b" * 64, environment_sha256="c" * 64, locked_at=utcnow(), locked_by=actor, created_by=actor,
        )
        db.add(plan)
        source = Source(project_id=pid, title="Prior study", source_type="article", metadata_verified=True, created_by=actor)
        db.add(source)
        db.flush()
        extraction = Extraction(
            project_id=pid, source_id=source.id, schema_version="demo@1",
            fields_json={"pearson_r": literature_value}, evidence_spans={}, verified_by_human=True,
            verified_by=actor, verified_at=utcnow(), extracted_by="human", extractor=actor,
        )
        db.add(extraction)
        db.commit()
        dataset_id, plan_id, source_id = dataset.id, plan.id, str(source.id)
    include_at_full_text(str(project_id), source_id)
    approve_earlier_gates(project_id, GateCode.G9)
    with SessionLocal() as db:
        g8 = db.scalar(select(Gate).where(Gate.project_id == pid, Gate.code == GateCode.G8))
        run = AnalysisRun(
            project_id=pid, analysis_plan_id=plan_id, dataset_id=dataset_id, plan_sha256="b" * 64,
            dataset_sha256="a" * 64, script_sha256="d" * 64, environment_sha256="c" * 64, image="sandbox:1",
            output_json=output_json, output_sha256="e" * 64, created_by=actor,
            g8_approved_at=None if run_before_g8 else g8.decided_at,
        )
        db.add(run)
        db.commit()
        run_id = run.id
    return run_id


@pytest.fixture
def world():
    tag = uuid.uuid4().hex[:8]
    client, user_id = sign_in_user(f"interp-{tag}@example.com")
    project_id = create_project(client, "Interpretation project")
    return client, project_id, user_id


# ---- generation --------------------------------------------------------------------------------


def test_generate_classifies_a_matching_finding_as_agree(world):
    client, project_id, _ = world
    _prep(project_id)
    response = client.post(f"/api/projects/{project_id}/interpretation/generate")
    assert response.status_code == 201, response.text
    findings = response.json()
    assert len(findings) == 1
    assert findings[0]["output_key"] == "pearson_r"
    assert findings[0]["output_path"] == "results.pearson_r"
    assert findings[0]["classification"] == "agree"
    assert findings[0]["confirmed"] is False


@pytest.mark.parametrize(
    "endpoint",
    [
        pytest.param("generate", id="generate-with-no-analysis-run"),
        pytest.param("draft", id="draft-with-no-map-generated"),
    ],
)
def test_a_step_without_its_prerequisite_is_refused(world, endpoint):
    client, project_id, _ = world
    response = client.post(f"/api/projects/{project_id}/interpretation/{endpoint}")
    assert response.status_code == 409


def test_regenerating_writes_a_new_batch_not_an_edit(world):
    client, project_id, _ = world
    _prep(project_id)
    first = client.post(f"/api/projects/{project_id}/interpretation/generate").json()
    second = client.post(f"/api/projects/{project_id}/interpretation/generate").json()
    assert {f["id"] for f in first}.isdisjoint({f["id"] for f in second})
    with SessionLocal() as db:
        assert db.scalar(select(InterpretationFinding).where(InterpretationFinding.id == uuid.UUID(first[0]["id"]))) is not None
    # Listing only ever returns the newest batch.
    listed = client.get(f"/api/projects/{project_id}/interpretation/findings").json()
    assert {f["id"] for f in listed} == {f["id"] for f in second}


def test_opposite_sign_literature_classifies_as_disagree(world):
    client, project_id, _ = world
    _prep(project_id, field_value=0.6, literature_value=-0.4)
    findings = client.post(f"/api/projects/{project_id}/interpretation/generate").json()
    assert findings[0]["classification"] == "disagree"


@pytest.mark.parametrize("change", ["superseded", "not_included"])
def test_evidence_that_is_no_longer_current_leaves_the_map_and_blocks_g9_until_regenerated(world, change):
    client, project_id, _ = world
    _prep(project_id)
    base = f"/api/projects/{project_id}/interpretation"
    finding = client.post(f"{base}/generate").json()[0]
    assert finding["classification"] == "agree"
    assert client.post(f"{base}/findings/{finding['id']}/review", json={"decision": "confirmed"}).status_code == 200
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(project_id))
        assert interpretation_map.g9_readiness(db, project).ready
        old = db.scalar(select(Extraction).where(Extraction.project_id == project.id))
        if change == "superseded":
            db.add(Extraction(project_id=project.id, source_id=old.source_id, schema_version="demo@1",
                              fields_json={"pearson_r": 0.9}, evidence_spans={}, extracted_by="human", extractor="tester",
                              updated_at=old.updated_at + timedelta(hours=1)))
        else:
            db.add(ScreeningDecision(project_id=project.id, source_id=old.source_id, stage="full_text", seq=2,
                                     decision="maybe", decided_by="human", decider="tester"))
        db.commit()
        readiness = interpretation_map.g9_readiness(db, project)
        assert not readiness.ready and "no longer current verified evidence" in readiness.reason
    regenerated = client.post(f"{base}/generate").json()[0]
    assert regenerated["literature_extraction_ids"] == [] and regenerated["classification"] != "agree"


# ---- review --------------------------------------------------------------------------------


def test_list_findings_is_empty_before_any_generation(world):
    client, project_id, _ = world
    assert client.get(f"/api/projects/{project_id}/interpretation/findings").json() == []


def test_reviewing_an_unknown_finding_is_404(world):
    client, project_id, _ = world
    response = client.post(
        f"/api/projects/{project_id}/interpretation/findings/{uuid.uuid4()}/review", json={"decision": "confirmed"}
    )
    assert response.status_code == 404


def test_confirming_a_finding_is_reflected_in_the_list(world):
    client, project_id, _ = world
    _prep(project_id)
    finding = client.post(f"/api/projects/{project_id}/interpretation/generate").json()[0]
    review = client.post(
        f"/api/projects/{project_id}/interpretation/findings/{finding['id']}/review",
        json={"decision": "confirmed", "note": "checked against the paper"},
    )
    assert review.status_code == 200, review.text
    assert review.json()["confirmed"] is True
    listed = client.get(f"/api/projects/{project_id}/interpretation/findings").json()
    assert listed[0]["confirmed"] is True


def test_a_later_dispute_overrides_an_earlier_confirm(world):
    client, project_id, _ = world
    _prep(project_id)
    finding = client.post(f"/api/projects/{project_id}/interpretation/generate").json()[0]
    client.post(f"/api/projects/{project_id}/interpretation/findings/{finding['id']}/review", json={"decision": "confirmed"})
    second = client.post(f"/api/projects/{project_id}/interpretation/findings/{finding['id']}/review", json={"decision": "disputed"})
    assert second.json()["confirmed"] is False


def test_interpretation_review_rows_cannot_be_edited(world):
    client, project_id, _ = world
    _prep(project_id)
    finding = client.post(f"/api/projects/{project_id}/interpretation/generate").json()[0]
    client.post(f"/api/projects/{project_id}/interpretation/findings/{finding['id']}/review", json={"decision": "confirmed"})
    with SessionLocal() as db:
        row = db.scalar(select(InterpretationFinding).where(InterpretationFinding.id == uuid.UUID(finding["id"])))
        row.rationale = "edited"
        with pytest.raises(ValueError, match="append-only"):
            db.commit()


# ---- draft --------------------------------------------------------------------------------


def _confirm_all_and_approve_g9(client, project_id):
    for finding in client.get(f"/api/projects/{project_id}/interpretation/findings").json():
        client.post(f"/api/projects/{project_id}/interpretation/findings/{finding['id']}/review", json={"decision": "confirmed"})
    response = client.post(f"/api/projects/{project_id}/gates/G9/approve")
    assert response.status_code == 200, response.text


def test_draft_builds_a_suggestion_with_stat_and_cite_nodes_never_auto_accepted(world):
    client, project_id, _ = world
    _prep(project_id)
    client.post(f"/api/projects/{project_id}/interpretation/generate")
    _confirm_all_and_approve_g9(client, project_id)
    response = client.post(f"/api/projects/{project_id}/interpretation/draft")
    assert response.status_code == 201, response.text
    body = response.json()
    paragraph = body["content"]["content"][0]
    types = [node["type"] for node in paragraph["content"]]
    assert "stat" in types and "cite" in types
    suggestions = client.get(
        f"/api/projects/{project_id}/suggestions", params={"target_kind": "project", "target_id": project_id}
    ).json()
    suggestion = next(s for s in suggestions if s["id"] == body["suggestion_id"])
    assert suggestion["model_id"] == "deterministic"
    assert suggestion["state"] == "pending"


def test_draft_before_g9_approval_is_refused_even_with_every_finding_confirmed(world):
    client, project_id, _ = world
    _prep(project_id)
    client.post(f"/api/projects/{project_id}/interpretation/generate")
    for finding in client.get(f"/api/projects/{project_id}/interpretation/findings").json():
        client.post(f"/api/projects/{project_id}/interpretation/findings/{finding['id']}/review", json={"decision": "confirmed"})
    response = client.post(f"/api/projects/{project_id}/interpretation/draft")
    assert response.status_code == 409, response.text
    assert "G9" in response.json()["detail"]


def test_draft_succeeds_immediately_once_g9_is_approved(world):
    client, project_id, _ = world
    _prep(project_id)
    client.post(f"/api/projects/{project_id}/interpretation/generate")
    _confirm_all_and_approve_g9(client, project_id)
    response = client.post(f"/api/projects/{project_id}/interpretation/draft")
    assert response.status_code == 201, response.text


# review 2026-10-20: after G9 was approved, a regenerated or disputed map still produced a draft from
# findings no person had confirmed, and G9 stayed approved over it.


def test_g9_and_its_draft_wait_when_an_extraction_the_map_used_is_no_longer_verified(world):
    client, project_id, _ = world
    _prep(project_id)
    client.post(f"/api/projects/{project_id}/interpretation/generate")
    _confirm_all_and_approve_g9(client, project_id)
    with SessionLocal() as db:
        db.scalar(select(Extraction).where(Extraction.project_id == uuid.UUID(project_id))).verified_by_human = False
        db.commit()
    refused = client.post(f"/api/projects/{project_id}/interpretation/draft")
    assert refused.status_code == 409 and "no longer current verified evidence" in str(refused.json()["detail"])
    assert client.post(f"/api/projects/{project_id}/gates/G9/reopen", json={"reason": "PDF withdrawn"}).status_code == 200
    assert client.post(f"/api/projects/{project_id}/gates/G9/approve").status_code == 409


def test_regenerating_the_map_after_g9_is_approved_is_refused_until_g9_is_reopened(world):
    client, project_id, _ = world
    _prep(project_id)
    client.post(f"/api/projects/{project_id}/interpretation/generate")
    _confirm_all_and_approve_g9(client, project_id)
    approved_ids = [f["id"] for f in client.get(f"/api/projects/{project_id}/interpretation/findings").json()]

    refused = client.post(f"/api/projects/{project_id}/interpretation/generate")
    assert refused.status_code == 409, refused.text
    assert "G9" in refused.json()["detail"]
    assert [f["id"] for f in client.get(f"/api/projects/{project_id}/interpretation/findings").json()] == approved_ids

    reopened = client.post(f"/api/projects/{project_id}/gates/G9/reopen", json={"reason": "new analysis run"})
    assert reopened.status_code == 200, reopened.text
    assert client.post(f"/api/projects/{project_id}/interpretation/generate").status_code == 201
    assert client.post(f"/api/projects/{project_id}/interpretation/draft").status_code == 409  # G9 pending again


def test_disputing_a_finding_after_g9_is_approved_is_refused_and_the_draft_keeps_the_confirmed_map(world):
    client, project_id, _ = world
    _prep(project_id)
    client.post(f"/api/projects/{project_id}/interpretation/generate")
    _confirm_all_and_approve_g9(client, project_id)
    finding = client.get(f"/api/projects/{project_id}/interpretation/findings").json()[0]

    refused = client.post(f"/api/projects/{project_id}/interpretation/findings/{finding['id']}/review", json={"decision": "disputed"})
    assert refused.status_code == 409, refused.text
    assert "G9" in refused.json()["detail"]
    assert client.get(f"/api/projects/{project_id}/interpretation/findings").json()[0]["confirmed"] is True
    assert client.post(f"/api/projects/{project_id}/interpretation/draft").status_code == 201


def test_draft_refuses_an_unconfirmed_map_even_when_g9_is_approved(world):
    # Defence in depth: a map written behind G9's back (e.g. by an older build) still never feeds a draft.
    from app import interpretation_map

    client, project_id, _ = world
    _prep(project_id)
    client.post(f"/api/projects/{project_id}/interpretation/generate")
    _confirm_all_and_approve_g9(client, project_id)
    with SessionLocal() as db:
        interpretation_map.generate_map(db, db.get(Project, uuid.UUID(project_id)), actor="older-build")
        db.commit()

    response = client.post(f"/api/projects/{project_id}/interpretation/draft")
    assert response.status_code == 409, response.text
    assert "not been confirmed" in response.json()["detail"]


# ---- G9 gate wiring (EC-12.2, EC-12.3) ------------------------------------------------------


def test_ec_12_3_is_unmet_until_every_finding_is_confirmed(world):
    client, project_id, _ = world
    _prep(project_id)
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(project_id))
        assert exit_conditions.ec_12_3(db, project).met is False
    client.post(f"/api/projects/{project_id}/interpretation/generate")
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(project_id))
        assert exit_conditions.ec_12_3(db, project).met is False  # generated, not yet confirmed
    finding = client.get(f"/api/projects/{project_id}/interpretation/findings").json()[0]
    client.post(f"/api/projects/{project_id}/interpretation/findings/{finding['id']}/review", json={"decision": "confirmed"})
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(project_id))
        assert exit_conditions.ec_12_3(db, project).met is True


def test_g9_approval_is_refused_while_findings_are_unconfirmed(world):
    client, project_id, _ = world
    _prep(project_id)
    client.post(f"/api/projects/{project_id}/interpretation/generate")
    response = client.post(f"/api/projects/{project_id}/gates/G9/approve")
    assert response.status_code == 409, response.text
    unmet_ids = [item["id"] for item in response.json()["detail"]["required"]]
    assert "EC-12.3" in unmet_ids


def test_g9_approves_once_every_finding_of_a_run_under_g8_is_confirmed(world):
    client, project_id, _ = world
    _prep(project_id)
    client.post(f"/api/projects/{project_id}/interpretation/generate")
    for finding in client.get(f"/api/projects/{project_id}/interpretation/findings").json():
        client.post(f"/api/projects/{project_id}/interpretation/findings/{finding['id']}/review", json={"decision": "confirmed"})
    response = client.post(f"/api/projects/{project_id}/gates/G9/approve")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"


def test_ec_12_2_is_unmet_when_the_only_run_predates_g8s_approval(world):
    client, project_id, _ = world
    _prep(project_id, run_before_g8=True)
    refused = client.post(f"/api/projects/{project_id}/interpretation/generate")
    assert refused.status_code == 409 and "current G8 approval" in refused.json()["detail"]
    response = client.post(f"/api/projects/{project_id}/gates/G9/approve")
    assert response.status_code == 409, response.text
    unmet_ids = [item["id"] for item in response.json()["detail"]["required"]]
    assert "EC-12.2" in unmet_ids


def test_ec_12_2_is_unmet_before_g8_is_approved():
    tag = uuid.uuid4().hex[:8]
    client, user_id = sign_in_user(f"interp-g8-{tag}@example.com")
    project_id = create_project(client, "Interpretation project")
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(project_id))
        condition = exit_conditions.ec_12_2(db, project)
        assert condition.met is False
        assert "G8 has not been approved" in condition.message


# ---- role scoping --------------------------------------------------------------------------


def test_a_reviewer_cannot_generate_or_review_findings(world):
    client, project_id, user_id = world
    _prep(project_id)
    reviewer_email = f"interp-reviewer-{uuid.uuid4().hex[:8]}@example.com"
    reviewer, reviewer_id = sign_in_user(reviewer_email)
    invited = client.post(f"/api/projects/{project_id}/members", json={"email": reviewer_email, "role": "reviewer"})
    assert invited.status_code == 202
    assert reviewer.post(
        f"/api/projects/{project_id}/members/invitations/{invited.json()['invitation_id']}/accept"
    ).status_code == 201
    assert reviewer.post(f"/api/projects/{project_id}/interpretation/generate").status_code == 403
    findings = client.post(f"/api/projects/{project_id}/interpretation/generate").json()
    assert reviewer.post(
        f"/api/projects/{project_id}/interpretation/findings/{findings[0]['id']}/review", json={"decision": "confirmed"}
    ).status_code == 403


def test_a_reviewer_can_read_findings(world):
    client, project_id, user_id = world
    _prep(project_id)
    client.post(f"/api/projects/{project_id}/interpretation/generate")
    reviewer_email = f"interp-reader-{uuid.uuid4().hex[:8]}@example.com"
    reviewer, reviewer_id = sign_in_user(reviewer_email)
    invited = client.post(f"/api/projects/{project_id}/members", json={"email": reviewer_email, "role": "reviewer"})
    assert invited.status_code == 202
    assert reviewer.post(
        f"/api/projects/{project_id}/members/invitations/{invited.json()['invitation_id']}/accept"
    ).status_code == 201
    assert reviewer.get(f"/api/projects/{project_id}/interpretation/findings").status_code == 200
