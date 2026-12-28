"""Setup helpers shared by the test files (X.179): sign in a development user, create a project or a source.

Plain functions, not fixtures: most callers are module-level helpers and parametrised cases that cannot
take a fixture argument. Importing this module is safe (conftest.py is not imported: it would run twice).
Every helper asserts the response it depends on, so a broken setup fails where it happens.
"""

import hashlib
import uuid

from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.gates import ensure_gates
from app.models import (
    AnalysisPlan, AnalysisRun, DatasetVersion, Gate, GateCode, GateStatus, Project, ScreeningDecision, Source, User, utcnow,
)


def sign_in(email: str, display_name: str = "Tester") -> TestClient:
    """A TestClient signed in as `email` through the development login."""
    client = TestClient(app)
    response = client.post("/api/auth/development/login", json={"email": email, "display_name": display_name})
    assert response.status_code == 200, response.text
    client.user_id = response.json()["id"]
    client.headers["X-Capture-Owner"] = client.user_id
    return client


def sign_in_user(email: str, display_name: str = "Tester") -> tuple[TestClient, str]:
    """`(client, user_id)` for a development user signed in as `email`."""
    client = sign_in(email, display_name)
    return client, client.user_id


def create_project(client: TestClient, title: str = "Project", **fields) -> str:
    """Id of a new project created through the API as `client`'s user."""
    response = client.post("/api/projects", json={"title": title, **fields})
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


def create_source(client: TestClient, project_id: str, title: str = "Paper", **fields) -> str:
    """Id of a new source created through the API."""
    response = client.post(f"/api/projects/{project_id}/sources", json={"title": title, **fields})
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


def include_at_full_text(project_id: str, *source_ids: str) -> None:
    """Record a final full-text include decision for each source (extraction accepts only those, X.155/X.202)."""
    with SessionLocal() as db:
        for source_id in source_ids:
            db.add(ScreeningDecision(project_id=uuid.UUID(project_id), source_id=uuid.UUID(source_id), stage="full_text", seq=1,
                                     decision="include", decided_by="human", decider="test-setup"))
        db.commit()


def record_stored_pdf(source_id: str, key: str, pdf: bytes) -> str:
    """Mark `pdf` as the source's stored full text, as a fetch or upload does; returns its sha256."""
    digest = hashlib.sha256(pdf).hexdigest()
    with SessionLocal() as db:
        source = db.get(Source, uuid.UUID(source_id))
        source.fulltext_path = key
        source.fulltext_access = {"status": "stored", "via": "test", "sha256": digest, "size": len(pdf)}
        db.commit()
    return digest


def create_included_source(client: TestClient, project_id: str, title: str = "Paper", **fields) -> str:
    """Id of a new source that already has a final full-text include decision."""
    source_id = create_source(client, project_id, title, **fields)
    include_at_full_text(project_id, source_id)
    return source_id


def insert_project(title: str = "Project") -> uuid.UUID:
    """Id of a project and its owner inserted straight into the database (no HTTP, no session)."""
    with SessionLocal() as db:
        user = User(email=f"owner-{uuid.uuid4().hex}@example.test")
        db.add(user)
        db.flush()
        project = Project(owner_id=user.id, title=title)
        db.add(project)
        db.commit()
        return project.id


def owner_id(project_id: str | uuid.UUID) -> str:
    """The project owner's id, as a queued task names its requester."""
    with SessionLocal() as db:
        return str(db.get(Project, uuid.UUID(str(project_id))).owner_id)


def insert_source(project_id: str, **fields) -> str:
    """Id of a source inserted straight into the database."""
    with SessionLocal() as db:
        row = Source(project_id=uuid.UUID(project_id), **fields)
        db.add(row)
        db.commit()
        return str(row.id)


def insert_analysis_run(project_id: str, output: dict, user_id: str = "u1", *, under_g8: bool = True) -> str:
    """Id of a recorded analysis run (with its dataset and plan) whose `output_json` is `output`. Approves G8 if it is not
    approved yet and records the run under it; `under_g8=False` is for a research type without that gate."""
    with SessionLocal() as db:
        approved_at = None
        if under_g8:
            ensure_gates(db, db.get(Project, uuid.UUID(project_id)))
            gate = db.query(Gate).filter_by(project_id=uuid.UUID(project_id), code=GateCode.G8).one()
            if gate.status != GateStatus.approved:
                gate.status, gate.decided_by, gate.decided_at = GateStatus.approved, user_id, utcnow()
                db.flush()
            approved_at = gate.decided_at
        dataset = DatasetVersion(
            project_id=uuid.UUID(project_id), version_no=1, kind="raw", name="d.csv", content="a\n1\n", sha256="0" * 64,
            row_count=1, column_names=["a"], created_by=user_id,
        )
        db.add(dataset)
        db.flush()
        plan = AnalysisPlan(
            project_id=uuid.UUID(project_id), dataset_id=dataset.id, spec_json={"tests": [], "variables": [], "seed": 0},
            plan_sha256="1" * 64, environment_sha256="2" * 64, created_by=user_id,
        )
        db.add(plan)
        db.flush()
        run = AnalysisRun(
            project_id=uuid.UUID(project_id), analysis_plan_id=plan.id, dataset_id=dataset.id, plan_sha256=plan.plan_sha256,
            dataset_sha256=dataset.sha256, script_sha256="3" * 64, environment_sha256=plan.environment_sha256,
            image="python@sha256:" + "4" * 64, output_json=output, created_by=user_id, g8_approved_at=approved_at,
        )
        db.add(run)
        db.commit()
        return str(run.id)


def start_research_run(client: TestClient, project_id: str, question: str = "Did output rise at all?") -> dict:
    """The accepted research run created through the API."""
    response = client.post(f"/api/projects/{project_id}/research-runs", json={"question": question})
    assert response.status_code == 202, response.text
    return response.json()
