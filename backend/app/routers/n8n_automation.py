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
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app import audit
from app.config import get_settings
from app.database import get_db
from app.dependencies import MANAGE_ROLES, READ_ROLES, current_user, project_access, project_role, session_user
from app.models import N8nNotificationToken, Project, Task, TaskStatus, User, utcnow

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
    cursor_finished_at: datetime | None
    cursor_task_id: str | None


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
    project: Project = Depends(project_access(MANAGE_ROLES)), db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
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
    project: Project = Depends(project_access(MANAGE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    row = db.scalar(
        select(N8nNotificationToken).where(
            N8nNotificationToken.id == token_id, N8nNotificationToken.project_id == project.id,
        )
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "n8n token not found")
    if row.revoked_at is None:
        row.revoked_at = utcnow()
        audit.record(
            db, actor=audit.user_actor(user), action="n8n.token_revoked", project_id=project.id,
            payload={"token_id": str(row.id)},
        )
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _project_for_events(
    project_id: uuid.UUID,
    request: Request,
    db: Session,
    authorization: str | None,
    x_user_id: uuid.UUID | None,
) -> tuple[Project, datetime | None]:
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
        return project, row.created_at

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
    return project, None


@router.get("/task-events", response_model=TaskEventsRead)
def task_events(
    project_id: uuid.UUID,
    request: Request,
    after_finished_at: datetime | None = Query(default=None),
    after_task_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=100),
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_id: uuid.UUID | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return a side-effect-free cursor page of terminal task summaries.

    Retrying a cursor does not mutate application state; tasks completed since a
    prior read may appear on a retry. Advance only after the notification action succeeds.
    """
    if (after_finished_at is None) != (after_task_id is None):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Both cursor fields must be provided together")
    project, token_created_at = _project_for_events(project_id, request, db, authorization, x_user_id)
    statement = select(Task).where(
        Task.project_id == project.id,
        Task.status.in_((TaskStatus.completed, TaskStatus.failed)),
        Task.finished_at.is_not(None),
    )
    if token_created_at is not None:
        statement = statement.where(Task.finished_at >= token_created_at)
    if after_finished_at is not None and after_task_id is not None:
        statement = statement.where(
            or_(
                Task.finished_at > after_finished_at,
                and_(Task.finished_at == after_finished_at, Task.id > after_task_id),
            )
        )
    rows = db.scalars(
        statement.order_by(Task.finished_at, Task.id).limit(limit)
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
    tail = rows[-1] if rows else None
    return {
        "events": events,
        "cursor_finished_at": tail.finished_at if tail else after_finished_at,
        "cursor_task_id": str(tail.id) if tail else (str(after_task_id) if after_task_id else None),
    }
