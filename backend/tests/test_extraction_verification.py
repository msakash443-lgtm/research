import hashlib
import uuid
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.config import get_settings
from app.models import Artifact, ArtifactStatus, AuditEvent, Extraction, Project, ProjectStage
from app.artifacts import unreplaced_stale
from gate_helpers import approve_earlier_gates
from sqlalchemy import select
from tests.api_helpers import create_project, create_source, include_at_full_text, record_stored_pdf, sign_in
from tests.test_fulltext import make_pdf

PDF = make_pdf([["Methods", "We studied 42 people and found a small effect."]])
VERIFY = {
    "pdf_sha256": hashlib.sha256(PDF).hexdigest(),
    "confirmed_critical_fields": ["measures", "sample", "key_findings"],
    "confirmed_not_reported_fields": ["measures", "key_findings"],
}


def _setup(monkeypatch):
    owner = TestClient(app)
    tag = uuid.uuid4().hex[:8]
    owner.post("/api/auth/development/login", json={"email": f"verify-{tag}@example.com", "display_name": "V"})
    project = owner.post("/api/projects", json={"title": "Verify"}).json()["id"]
    source = owner.post(f"/api/projects/{project}/sources", json={"title": "Paper"}).json()["id"]
    from app.routers import extractions as routes
    monkeypatch.setattr(routes, "get_object_store", lambda settings: type("Store", (), {"get": lambda self, key: PDF})())
    record_stored_pdf(source, "stored-pdf", PDF)
    for stage in ("title_abstract", "full_text"):
        decision = owner.post(f"/api/projects/{project}/screening/decisions", json={
            "source_id": source, "stage": stage, "decision": "include",
        })
        assert decision.status_code == 201, decision.text
    return owner, project, source, PDF


def _extraction(project, source):
    extraction_id = uuid.uuid4()
    with SessionLocal() as db:
        db.add(Extraction(id=extraction_id, project_id=uuid.UUID(project), source_id=uuid.UUID(source),
                          schema_version="default@2", fields_json={"sample": {"n": 42, "population": "People", "country": "UK"}},
                          evidence_spans={"sample": {"quote": "We studied 42 people", "page": 1}},
                          extracted_by="ai", extractor="agent:test", model_id="test-model", prompt_version="test@1"))
        db.commit()
    return str(extraction_id)


def test_targeted_queue_does_not_substitute_another_schema_for_the_selected_paper(monkeypatch):
    owner, project, source, _ = _setup(monkeypatch)
    selected = _extraction(project, source)
    other = uuid.uuid4()
    with SessionLocal() as db:
        db.add(Extraction(id=other, project_id=uuid.UUID(project), source_id=uuid.UUID(source),
                          schema_version="project:brief@1", fields_json={}, evidence_spans={},
                          extracted_by="human", extractor="tester", updated_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        db.commit()
    base = f"/api/projects/{project}/extractions"
    assert owner.get(base + "/verification-queue").json()[0]["extraction_id"] == str(other)
    chosen = owner.get(base + "/verification-queue?schema_name=default").json()[0]
    assert chosen["extraction_id"] == selected
    assert chosen["schema_version"] == "default@2"
    assert owner.post(f"{base}/{selected}/verify", json={**VERIFY, "confirmed_critical_fields": []}).status_code == 422


def test_human_verification_rechecks_pdf_and_g4_waits_for_it(monkeypatch):
    owner, project, source, pdf = _setup(monkeypatch)
    extraction_id = _extraction(project, source)
    approve_earlier_gates(project, "G4")
    base = f"/api/projects/{project}"
    queue = owner.get(base + "/extractions/verification-queue").json()
    assert queue[0]["critical_fields"] == ["measures", "sample", "key_findings"]
    assert queue[0]["verified_by_human"] is False
    pdf_response = owner.get(base + f"/extractions/{extraction_id}/pdf")
    assert pdf_response.content == pdf
    assert pdf_response.headers["x-frame-options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in pdf_response.headers["content-security-policy"]
    assert owner.post(base + "/gates/G4/approve").status_code == 409
    assert owner.post(base + f"/extractions/{extraction_id}/verify", json={**VERIFY, "confirmed_critical_fields": ["sample"]}).status_code == 422
    result = owner.post(base + f"/extractions/{extraction_id}/verify", json={**VERIFY, "pdf_sha256": queue[0]["pdf_sha256"]})
    assert result.status_code == 200, result.text
    assert result.json()["verified_by_human"] is True and result.json()["verified_by"]
    assert owner.post(base + "/gates/G4/approve").status_code == 200


def test_the_verification_queue_drops_a_paper_whose_full_text_inclusion_is_revoked_and_restores_it_on_reinclusion(monkeypatch):
    owner, project, source, _ = _setup(monkeypatch)
    _extraction(project, source)
    base = f"/api/projects/{project}"
    decide = lambda decision: owner.post(base + "/screening/decisions", json={"source_id": source, "stage": "full_text", "decision": decision})

    assert [row["source_id"] for row in owner.get(base + "/extractions/verification-queue").json()] == [source]
    assert decide("maybe").status_code == 201
    assert owner.get(base + "/extractions/verification-queue").json() == []
    assert decide("include").status_code == 201
    assert [row["source_id"] for row in owner.get(base + "/extractions/verification-queue").json()] == [source]


def test_a_critical_field_not_reported_needs_its_own_confirmation(monkeypatch):
    owner, project, source, _ = _setup(monkeypatch)
    extraction_id = _extraction(project, source)  # `measures` and `key_findings` are null, `sample` is reported
    url = f"/api/projects/{project}/extractions/{extraction_id}/verify"
    critical = ["measures", "sample", "key_findings"]

    missing = owner.post(url, json={"pdf_sha256": VERIFY["pdf_sha256"], "confirmed_critical_fields": critical})
    assert missing.status_code == 422 and "key_findings, measures" in missing.json()["detail"]
    wrong = owner.post(url, json={**VERIFY, "confirmed_not_reported_fields": ["measures", "key_findings", "sample"]})
    assert wrong.status_code == 422  # a reported value can't be confirmed as "not reported"
    with SessionLocal() as db:
        assert db.get(Extraction, uuid.UUID(extraction_id)).verified_by_human is False

    done = owner.post(url, json=VERIFY)
    assert done.status_code == 200 and done.json()["verified_by_human"] is True
    events = [e["payload_json"] for e in owner.get(f"/api/projects/{project}/audit").json() if e["action"] == "extraction.verified"]
    assert events[0]["confirmed_not_reported"] == ["key_findings", "measures"]


def test_verification_refuses_mismatched_pdf_quote_and_unextracted_source_blocks_g4(monkeypatch):
    owner, project, source, _ = _setup(monkeypatch)
    extraction_id = _extraction(project, source)
    with SessionLocal() as db:
        row = db.get(Extraction, uuid.UUID(extraction_id))
        row.evidence_spans = {"sample": {"quote": "a fabricated quote", "page": 1}}
        db.commit()
    assert owner.post(f"/api/projects/{project}/extractions/{extraction_id}/verify", json=VERIFY).status_code == 422
    approve_earlier_gates(project, "G4")
    assert owner.post(f"/api/projects/{project}/gates/G4/approve").status_code == 409


def test_a_newer_unverified_extraction_supersedes_the_verified_one(monkeypatch):
    owner, project, source, _ = _setup(monkeypatch)
    old_id = _extraction(project, source)
    with SessionLocal() as db:
        old = db.get(Extraction, uuid.UUID(old_id))
        old.verified_by_human, old.verified_by, old.verified_at = True, "tester", old.created_at
        old.updated_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        db.commit()
    newer_id = _extraction(project, source)
    queue = owner.get(f"/api/projects/{project}/extractions/verification-queue").json()
    assert queue[0]["extraction_id"] == newer_id
    assert queue[0]["verified_by_human"] is False
    approve_earlier_gates(project, "G4")
    assert owner.post(f"/api/projects/{project}/gates/G4/approve").status_code == 409


# ---- X.293: a review covers one exact PDF -----------------------------------------------------

OTHER_PDF = make_pdf([["Methods", "We studied 42 people and found a small effect.", "Corrected version"]])


@pytest.fixture
def paper(tmp_path, monkeypatch):
    """A project with one included paper, a PDF uploaded through the API and one unreviewed extraction."""
    monkeypatch.setattr(get_settings(), "object_storage_root", str(tmp_path / "objects"))
    client = sign_in(f"exact-pdf-{uuid.uuid4().hex[:8]}@example.com")
    project = create_project(client, "Exact PDF")
    source = create_source(client, project, "Paper")
    include_at_full_text(project, source)
    base = f"/api/projects/{project}"

    class Paper:
        def __init__(self):
            self.client, self.project, self.source, self.base = client, project, source, base
            self.upload(PDF)
            self.extraction = _extraction(project, source)

        def upload(self, pdf):
            response = client.post(f"{base}/sources/{source}/fulltext/upload", content=pdf, headers={"content-type": "application/pdf"})
            assert response.status_code == 201, response.text

        def withdraw(self):
            response = client.post(f"{base}/sources/{source}/fulltext/withdraw")
            assert response.status_code == 200, response.text

        def verify(self, pdf=PDF):
            return client.post(f"{base}/extractions/{self.extraction}/verify",
                               json={**VERIFY, "pdf_sha256": hashlib.sha256(pdf).hexdigest()})

        def read(self):
            return client.get(f"{base}/extractions/{self.extraction}").json()

        def approve_g4(self):
            return client.post(f"{base}/gates/G4/approve")

        def events(self, action):
            with SessionLocal() as db:
                return [event.payload_json for event in db.scalars(select(AuditEvent).where(
                    AuditEvent.project_id == uuid.UUID(project), AuditEvent.action == action))]

    return Paper()


def test_a_replaced_pdf_needs_a_new_review_and_the_old_one_keeps_its_digest(paper):
    first, second = (hashlib.sha256(pdf).hexdigest() for pdf in (PDF, OTHER_PDF))
    approve_earlier_gates(paper.project, "G4")
    reviewed = paper.verify().json()
    assert reviewed["verified_pdf_sha256"] == first

    paper.withdraw()
    lapsed = paper.read()
    assert lapsed["verified_by_human"] is False
    assert [lapsed[key] for key in ("verified_by", "verified_at", "verified_pdf_sha256")] == [
        reviewed["verified_by"], reviewed["verified_at"], first]
    assert paper.verify().status_code == 409  # nothing stored to review
    assert paper.approve_g4().status_code == 409

    paper.upload(OTHER_PDF)
    assert paper.read()["verified_by_human"] is False
    assert paper.approve_g4().status_code == 409
    stale_tab = paper.verify(PDF)
    assert stale_tab.status_code == 409 and "not the one you opened" in stale_tab.json()["detail"]
    pdf_url = f"{paper.base}/extractions/{paper.extraction}/pdf"
    assert paper.client.get(pdf_url, params={"sha256": first}).status_code == 409
    assert paper.client.get(pdf_url, params={"sha256": second}).content == OTHER_PDF

    assert paper.verify(OTHER_PDF).json()["verified_pdf_sha256"] == second
    assert paper.approve_g4().status_code == 200
    assert sorted(event["pdf_sha256"] for event in paper.events("extraction.verified")) == sorted([first, second])
    assert [event["pdf_sha256"] for event in paper.events("extraction.verification_lapsed")] == [first]


def test_storing_the_same_pdf_again_does_not_restore_the_review(paper):
    assert paper.verify().status_code == 200
    paper.withdraw()
    paper.upload(PDF)
    assert paper.read()["verified_by_human"] is False


def test_withdrawal_after_g4_is_allowed_and_blocks_progress_until_the_gate_is_reopened(paper):
    approve_earlier_gates(paper.project, "G4")
    assert paper.verify().status_code == 200
    assert paper.approve_g4().status_code == 200

    paper.withdraw()

    gate = next(g for g in paper.client.get(f"{paper.base}/gates").json() if g["code"] == "G4")
    assert gate["status"] == "approved"  # a person's decision; only a person reopens it
    with SessionLocal() as db:
        artifact = db.scalar(select(Artifact).where(Artifact.ref_id == paper.extraction))
        assert artifact.status == ArtifactStatus.stale and "withdrawn" in artifact.stale_reason
        project = db.get(Project, uuid.UUID(paper.project))
        assert [a.id for a in unreplaced_stale(db, project, ProjectStage.extracted)] == [artifact.id]
    paper.upload(OTHER_PDF)
    assert paper.verify(OTHER_PDF).status_code == 409  # G4 still locks extraction
    assert paper.client.post(f"{paper.base}/gates/G4/reopen", json={"reason": "PDF replaced"}).status_code == 200
    assert paper.verify(OTHER_PDF).status_code == 200
    with SessionLocal() as db:
        assert db.scalar(select(Artifact.status).where(Artifact.ref_id == paper.extraction)) == ArtifactStatus.current


def test_withdrawal_does_not_make_an_older_reviewed_extraction_the_current_one(paper):
    assert paper.verify().status_code == 200
    with SessionLocal() as db:
        db.get(Extraction, uuid.UUID(paper.extraction)).updated_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        db.commit()
    newer = _extraction(paper.project, paper.source)
    paper.withdraw()
    queue = paper.client.get(f"{paper.base}/extractions/verification-queue").json()
    assert queue[0]["extraction_id"] == newer and queue[0]["pdf_sha256"] is None


def test_editing_after_withdrawal_drops_the_review_of_the_old_values(paper):
    assert paper.verify().status_code == 200
    paper.withdraw()
    paper.upload(OTHER_PDF)
    row = paper.read()
    edited = paper.client.put(f"{paper.base}/extractions/{paper.extraction}",
                              json={"fields": row["fields_json"], "evidence": row["evidence_spans"]})
    assert edited.status_code == 200, edited.text
    assert [edited.json()[key] for key in ("verified_by", "verified_at", "verified_pdf_sha256")] == [None, None, None]


@pytest.mark.parametrize("digest", [None, "0" * 64])
def test_g4_refuses_a_review_that_is_not_of_the_stored_pdf(paper, digest):
    approve_earlier_gates(paper.project, "G4")
    assert paper.verify().status_code == 200
    with SessionLocal() as db:
        db.get(Extraction, uuid.UUID(paper.extraction)).verified_pdf_sha256 = digest
        db.commit()
    refused = paper.approve_g4()
    assert refused.status_code == 409 and "against its stored PDF" in refused.json()["detail"]


def test_approved_g4_rejects_new_sources_until_reentry():
    owner = TestClient(app)
    tag = uuid.uuid4().hex[:8]
    owner.post("/api/auth/development/login", json={"email": f"late-{tag}@example.com", "display_name": "V"})
    project = owner.post("/api/projects", json={"title": "Locked corpus"}).json()["id"]
    approve_earlier_gates(project, "G4")
    assert owner.post(f"/api/projects/{project}/gates/G4/approve").status_code == 200
    result = owner.post(f"/api/projects/{project}/sources", json={"title": "Too late"})
    # G3 approved the corpus first, so the screening stage is the one to reopen (X.292).
    assert result.status_code == 409 and "Gate G3 is approved" in result.json()["detail"]
    imported = owner.post(f"/api/projects/{project}/sources/import", json={"format": "bibtex", "text": "@article{x, title={Too late}}"})
    assert imported.status_code == 409


@pytest.mark.slow  # starts a Python subprocess
def test_source_guard_is_registered_when_only_models_are_imported_in_a_worker_process():
    backend = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", "from app.models import Source; print(len(list(Source.__mapper__.dispatch.before_insert)))"],
        cwd=backend, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True,
    )
    assert int(result.stdout.strip()) >= 1
