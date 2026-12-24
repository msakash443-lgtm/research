"""Deterministic manuscript review assembly and immutable snapshots (X.210-X.211)."""
from __future__ import annotations

import hashlib
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import ledger, manuscript_guard, manuscript_review, overclaim_check
from app.audit import record, user_actor
from app.database import get_db
from app.dependencies import READ_ROLES, WRITE_ROLES, current_user, project_access
from app.models import Document, ManuscriptReviewSnapshot, Project, User
from app.similarity_task import latest_version

router = APIRouter(prefix="/projects/{project_id}/manuscript-review", tags=["manuscript-review"])


def _assemble(db: Session, project: Project) -> dict:
    reports = []
    documents = db.scalars(select(Document).where(Document.project_id == project.id).order_by(Document.position, Document.id)).all()
    for document in documents:
        version = latest_version(db, document.id)
        content = version.content_json if version is not None else {"type": "doc", "content": []}
        report = manuscript_guard.section_report(db, project.id, document, content)
        findings = [{"kind": item.kind, "subject": item.subject, "message": item.message} for item in report.findings]
        overclaim = overclaim_check.check_text(ledger.plain_text(content), "observational")
        findings.extend({"kind": item.kind, "subject": item.subject, "message": item.message} for item in overclaim.findings)
        reports.append({"document_id": str(document.id), "title": document.title, "findings": findings})
    return manuscript_review.assemble(reports)


@router.get("")
def get_review(project: Project = Depends(project_access(READ_ROLES)), db: Session = Depends(get_db)):
    return _assemble(db, project)


@router.get("/snapshots")
def list_snapshots(project: Project = Depends(project_access(READ_ROLES)), db: Session = Depends(get_db)):
    return db.scalars(select(ManuscriptReviewSnapshot).where(
        ManuscriptReviewSnapshot.project_id == project.id
    ).order_by(ManuscriptReviewSnapshot.created_at, ManuscriptReviewSnapshot.id)).all()


@router.post("/snapshots", status_code=status.HTTP_201_CREATED)
def create_snapshot(
    project: Project = Depends(project_access(WRITE_ROLES)), user: User = Depends(current_user), db: Session = Depends(get_db)
):
    review = _assemble(db, project)
    canonical = json.dumps(review, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    snapshot = ManuscriptReviewSnapshot(
        project_id=project.id, review_json=review,
        review_hash=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        created_by=user.email,
    )
    db.add(snapshot)
    record(db, actor=user_actor(user), action="manuscript_review.snapshot_created", project_id=project.id,
           payload={"snapshot_id": str(snapshot.id), "review_hash": snapshot.review_hash})
    db.commit()
    db.refresh(snapshot)
    return snapshot
