"""Project-scoped, read-only task notifications for n8n (X.283).

An owner provisions a project token once. n8n uses it only to poll terminal task
summaries; the token cannot read research records or change project state.
"""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import audit
from app.config import get_settings
from app.database import get_db
from app.dependencies import MANAGE_ROLES, READ_ROLES, current_user, project_access, project_role, session_user
from app.models import N8nNotificationToken, Project, Task, User, utcnow
from app.task_events import EventsBusy, wait_for_settled_events

router = APIRouter(prefix="/projects/{project_id}/n8n", tags=["n8n automation"])


class TokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def name_is_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Token name must not be blank")
        return value


class TokenRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    created_at: datetime
    revoked_at: datetime | None


class TokenCreated(TokenRead):
    token: str


class TaskEventRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    task_id: str
    task_type: str
    status: str
    finished_at: datetime


class TaskEventsRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[TaskEventRead]
    cursor: int  # pass back as `after` to read what comes next


def _wait_for_settled_events(db: Session, project_id: uuid.UUID) -> None:
    try:
        wait_for_settled_events(db, project_id)
    except EventsBusy as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"{exc} Try again shortly.", headers={"Retry-After": "5"}) from exc


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _token_read(row: N8nNotificationToken) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "name": row.name,
        "created_at": row.created_at,
        "revoked_at": row.revoked_at,
    }


@router.get("/tokens", response_model=list[TokenRead])
def list_tokens(
    project: Project = Depends(project_access(MANAGE_ROLES, allow_archived=True)), db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """Works on an archived project too: a token keeps reading there, so its owner must be able to find and revoke it."""
    rows = db.scalars(
        select(N8nNotificationToken)
        .where(N8nNotificationToken.project_id == project.id)
        .order_by(N8nNotificationToken.created_at, N8nNotificationToken.id)
    ).all()
    return [_token_read(row) for row in rows]


@router.post("/tokens", response_model=TokenCreated, status_code=status.HTTP_201_CREATED)
def create_token(
    body: TokenCreate,
    project: Project = Depends(project_access(MANAGE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    token = secrets.token_urlsafe(32)
    row = N8nNotificationToken(
        project_id=project.id,
        name=body.name,
        token_hash=_token_digest(token),
        created_by=audit.user_actor(user),
    )
    db.add(row)
    db.flush()
    _wait_for_settled_events(db, project.id)
    row.events_after_seq = db.scalar(select(func.max(Task.event_seq)).where(Task.project_id == project.id)) or 0
    audit.record(
        db, actor=audit.user_actor(user), action="n8n.token_created", project_id=project.id,
        payload={"token_id": str(row.id), "name": row.name},
    )
    db.commit()
    db.refresh(row)
    return {**_token_read(row), "token": token}


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_token(
    token_id: uuid.UUID,
    project: Project = Depends(project_access(MANAGE_ROLES, allow_archived=True)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Revoke a token. Repeating it changes nothing; of two requests at once, one revokes and is audited."""
    this_token = (N8nNotificationToken.id == token_id, N8nNotificationToken.project_id == project.id)
    revoked = db.execute(
        update(N8nNotificationToken)
        .where(*this_token, N8nNotificationToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    if revoked.rowcount == 1:
        audit.record(
            db, actor=audit.user_actor(user), action="n8n.token_revoked", project_id=project.id,
            payload={"token_id": str(token_id)},
        )
        db.commit()
    elif db.scalar(select(N8nNotificationToken.id).where(*this_token)) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "n8n token not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _project_for_events(
    project_id: uuid.UUID,
    request: Request,
    db: Session,
    authorization: str | None,
    x_user_id: uuid.UUID | None,
) -> tuple[Project, int]:
    """The project the caller may poll, and the event number their feed starts after."""
    if authorization is not None:
        scheme, separator, raw_token = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer" or not raw_token.strip():
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid automation credentials")
        row = db.scalar(
            select(N8nNotificationToken).where(
                N8nNotificationToken.token_hash == _token_digest(raw_token.strip()),
                N8nNotificationToken.revoked_at.is_(None),
            )
        )
        if row is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid automation credentials")
        if row.project_id != project_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
        project = db.get(Project, project_id)
        if project is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
        return project, row.events_after_seq

    had_session = bool(request.session.get("user_id"))
    user = session_user(request, db)
    if user is None and had_session:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session user no longer exists")
    if user is None and get_settings().environment == "development" and x_user_id is not None:
        user = db.get(User, x_user_id)
        if user is None or user.erased_at is not None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unknown user")
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication required")
    project = db.get(Project, project_id)
    role = project_role(db, project, user) if project is not None else None
    if role is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    if role not in READ_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot read this project")
    return project, 0


@router.get("/task-events", response_model=TaskEventsRead)
def task_events(
    project_id: uuid.UUID,
    request: Request,
    after: int = Query(default=0, ge=0, le=2**63 - 1),
    limit: int = Query(default=100, ge=1, le=100),
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_id: uuid.UUID | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return a side-effect-free cursor page of terminal task summaries, in `event_seq` order.

    Retrying a cursor does not mutate application state; tasks completed since a
    prior read may appear on a retry. Advance only after the notification action succeeds.
    No task can appear behind a returned cursor. Answers 503 if a task is still being saved after a short wait.
    """
    project, starts_after = _project_for_events(project_id, request, db, authorization, x_user_id)
    position = max(after, starts_after)
    _wait_for_settled_events(db, project.id)
    rows = db.scalars(
        select(Task).where(Task.project_id == project.id, Task.event_seq > position).order_by(Task.event_seq).limit(limit)
    ).all()
    events = [
        {
            "event_id": str(row.id),
            "task_id": str(row.id),
            "task_type": row.type,
            "status": row.status.value,
            "finished_at": row.finished_at,
        }
        for row in rows
    ]
    cursor = rows[-1].event_seq if rows else position
    db.rollback()  # let workers finish tasks while the response is sent
    return {"events": events, "cursor": cursor}
