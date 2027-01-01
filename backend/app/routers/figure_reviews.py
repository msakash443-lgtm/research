"""Reviewing a figure version (plan M8.19): comments on its elements, and a record of who approved it.

Comments and approvals belong to one version. A new version starts without any, and the earlier ones stay with the
version they were made on, so the lists below cover every version of the figure and name each one's number.

An approval is a record that a person approved that version. It is not a gate (spec §8): nothing waits for it.
Behind `RESEARCH_FIGURES_ENABLED` (404 when off), like every figure route.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import audit, figure_spec, review_comments
from app.database import get_db
from app.dependencies import APPROVE_ROLES, READ_ROLES, WRITE_ROLES, current_user, project_access, refuse_if_archived
from app.lookups import figure_or_404, figure_version_or_404, require_figures_enabled
from app.models import FigureApproval, FigureComment, FigureVersion, Project, User

router = APIRouter(prefix="/projects/{project_id}/figures/{figure_id}", tags=["figures"])


class FigureCommentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    element_id: str | None = Field(default=None, max_length=figure_spec.MAX_ID)  # None: the figure as a whole
    severity: str = Field(min_length=1, max_length=12)
    body: str = Field(min_length=1, max_length=4000)


class FigureCommentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(min_length=1, max_length=12)


class FigureCommentRead(BaseModel):
    id: uuid.UUID
    figure_version_id: uuid.UUID
    version_number: int
    element_id: str | None
    severity: str
    status: str
    body: str
    created_by: str
    created_at: datetime
    updated_at: datetime


class FigureApprovalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=2000)


class FigureApprovalRead(BaseModel):
    id: uuid.UUID
    figure_version_id: uuid.UUID
    version_number: int
    note: str | None
    approved_by: str
    created_at: datetime


def _validated(severity: str, comment_status: str, body: str) -> tuple[str, str, str]:
    try:
        return review_comments.validate_comment(severity=severity, status=comment_status, body=body)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc


def _comment_read(comment: FigureComment, number: int) -> FigureCommentRead:
    return FigureCommentRead(
        id=comment.id, figure_version_id=comment.figure_version_id, version_number=number, element_id=comment.element_id,
        severity=comment.severity, status=comment.status, body=comment.body, created_by=comment.created_by,
        created_at=comment.created_at, updated_at=comment.updated_at,
    )


def _approval_read(approval: FigureApproval, number: int) -> FigureApprovalRead:
    return FigureApprovalRead(
        id=approval.id, figure_version_id=approval.figure_version_id, version_number=number, note=approval.note,
        approved_by=approval.approved_by, created_at=approval.created_at,
    )


@router.get("/comments", response_model=list[FigureCommentRead])
def list_figure_comments(
    figure_id: uuid.UUID, project: Project = Depends(project_access(READ_ROLES)), db: Session = Depends(get_db)
):
    """Every comment on this figure, oldest first, with the number of the version it was made on."""
    require_figures_enabled()
    figure = figure_or_404(db, project, figure_id)
    rows = db.execute(
        select(FigureComment, FigureVersion.number)
        .join(FigureVersion, FigureVersion.id == FigureComment.figure_version_id)
        .where(FigureVersion.figure_id == figure.id)
        .order_by(FigureComment.created_at, FigureComment.id)
    )
    return [_comment_read(comment, number) for comment, number in rows]


@router.post("/versions/{number}/comments", response_model=FigureCommentRead, status_code=status.HTTP_201_CREATED)
def create_figure_comment(
    figure_id: uuid.UUID,
    number: int,
    body: FigureCommentCreate,
    project: Project = Depends(project_access(READ_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Comment on one element of a version: a node by its id, a link as `edge:<position>` (from 0, as the AI check names
    it), or the whole figure without an `element_id`. Every member may comment. 422 `unknown_element` when the version
    has no such element."""
    refuse_if_archived(project)
    require_figures_enabled()
    version = figure_version_or_404(db, figure_or_404(db, project, figure_id), number)
    if body.element_id is not None and body.element_id not in figure_spec.element_ids(version.spec_json):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "unknown_element", "message": f"Version {number} has no element {body.element_id!r}."},
        )
    severity, comment_status, text = _validated(body.severity, "open", body.body)
    actor = audit.user_actor(user)
    comment = FigureComment(
        project_id=project.id, figure_version_id=version.id, element_id=body.element_id, severity=severity,
        status=comment_status, body=text, created_by=actor,
    )
    db.add(comment)
    db.flush()
    audit.record(
        db, actor=actor, action="figure.comment_created", project_id=project.id,
        payload={
            "comment_id": str(comment.id), "figure_id": str(figure_id), "number": number, "element_id": body.element_id,
            "severity": severity,
        },
    )
    db.commit()
    db.refresh(comment)
    return _comment_read(comment, number)


@router.patch("/comments/{figure_comment_id}", response_model=FigureCommentRead)
def update_figure_comment(
    figure_id: uuid.UUID,
    figure_comment_id: uuid.UUID,
    body: FigureCommentUpdate,
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Say what became of a comment: `open`, `accepted`, `resolved` or `rejected`. Its text and severity never change."""
    require_figures_enabled()
    figure = figure_or_404(db, project, figure_id)
    row = db.execute(
        select(FigureComment, FigureVersion.number)
        .join(FigureVersion, FigureVersion.id == FigureComment.figure_version_id)
        .where(FigureComment.id == figure_comment_id, FigureVersion.figure_id == figure.id)
        .with_for_update(of=FigureComment)
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Figure comment not found")
    comment, number = row
    _, new_status, _ = _validated(comment.severity, body.status, comment.body)
    if new_status != comment.status:
        audit.record(
            db, actor=audit.user_actor(user), action="figure.comment_status_changed", project_id=project.id,
            payload={
                "comment_id": str(comment.id), "figure_id": str(figure.id), "number": number,
                "from": comment.status, "to": new_status,
            },
        )
        comment.status = new_status
        db.commit()
        db.refresh(comment)
    return _comment_read(comment, number)


@router.get("/approvals", response_model=list[FigureApprovalRead])
def list_figure_approvals(
    figure_id: uuid.UUID, project: Project = Depends(project_access(READ_ROLES)), db: Session = Depends(get_db)
):
    """Every recorded approval of this figure's versions, oldest first: who, when, and which version."""
    require_figures_enabled()
    figure = figure_or_404(db, project, figure_id)
    rows = db.execute(
        select(FigureApproval, FigureVersion.number)
        .join(FigureVersion, FigureVersion.id == FigureApproval.figure_version_id)
        .where(FigureVersion.figure_id == figure.id)
        .order_by(FigureApproval.created_at, FigureApproval.id)
    )
    return [_approval_read(approval, number) for approval, number in rows]


@router.post("/versions/{number}/approvals", response_model=FigureApprovalRead, status_code=status.HTTP_201_CREATED)
def approve_figure_version(
    figure_id: uuid.UUID,
    number: int,
    body: FigureApprovalCreate,
    project: Project = Depends(project_access(APPROVE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Record that the signed-in person approves this version. It unlocks nothing. 409 `already_approved` when they have
    already approved it; an approval can't be changed or withdrawn."""
    require_figures_enabled()
    version = figure_version_or_404(db, figure_or_404(db, project, figure_id), number)
    actor = audit.user_actor(user)
    approval = FigureApproval(
        project_id=project.id, figure_version_id=version.id, note=(body.note or "").strip() or None, approved_by=actor
    )
    spec_hash = version.spec_hash
    db.add(approval)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={"code": "already_approved", "message": f"You have already approved version {number}."},
        ) from exc
    audit.record(
        db, actor=actor, action="figure.version_approved", project_id=project.id,
        payload={"approval_id": str(approval.id), "figure_id": str(figure_id), "number": number, "spec_hash": spec_hash},
    )
    db.commit()
    db.refresh(approval)
    return _approval_read(approval, number)
