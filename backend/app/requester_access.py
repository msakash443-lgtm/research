"""Whether the person who queued an AI task may still write to its project (X.290, X.330).

A task can wait in the queue, and a model can take minutes to answer. Each queued AI task therefore builds one
`RequesterAccess` and uses it at three points: `open_project` when it starts, `before_send` before every request to
a model (the project meter calls it, so retries and fallback models are covered) and `before_save` before it stores
a result. A refusal is recorded as an `ai.failed` audit event without any text, and the task ends without a retry.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app import audit
from app.agent.llm import LLMAccessDenied
from app.database import SessionLocal
from app.dependencies import WRITE_ROLES, project_role
from app.models import Project, User
from app.task_registry import PermanentTaskError


class RequesterAccessLost(LLMAccessDenied, PermanentTaskError):
    """The requester can no longer write to the project, or it was archived. Already recorded; do not retry."""


@dataclass(frozen=True)
class RequesterAccess:
    project_id: uuid.UUID
    actor: str  # the requesting user's id, as `audit.user_actor` wrote it
    action: str  # what the audit event calls this work

    def open_project(self, db: Session) -> Project:
        """The project to work on, if the requester still has access when the task starts."""
        return self._confirm(db, saving=False)

    def before_send(self) -> None:
        """Uses its own session and takes no lock, so nothing is held during the external call."""
        with SessionLocal() as db:
            self._confirm(db, saving=False)

    def before_save(self, db: Session) -> None:
        """Call before building the result: a refusal rolls `db` back.

        Access then cannot change until the caller commits: removing a member locks the project row, archiving
        updates it, and erasing an account updates the user row. Commit before the next model call, because the
        token meter locks the project row from its own session.
        """
        self._confirm(db, saving=True)

    def _confirm(self, db: Session, *, saving: bool) -> Project:
        # Current rows, not the session's copies.
        project = db.get(Project, self.project_id, populate_existing=True, with_for_update=saving or None)
        if project is None:
            raise PermanentTaskError("The project for this request no longer exists.")
        if project.archived_at is not None:
            self._refuse(db, "project_archived", "The project was archived after this request was made.", saving)
        try:
            user = db.get(
                User, uuid.UUID(self.actor), populate_existing=True, with_for_update={"read": True} if saving else None
            )
        except ValueError:
            user = None  # not a person, so nobody's access can be confirmed
        if user is None or user.erased_at is not None or project_role(db, project, user) not in WRITE_ROLES:
            self._refuse(
                db, "requester_access_revoked", "The person who asked for this can no longer edit the project.", saving
            )
        return project

    def _refuse(self, db: Session, code: str, message: str, saving: bool) -> None:
        db.rollback()  # nothing uncommitted from this task is kept; only the record that it was refused
        audit.record(
            db, actor=self.actor, action="ai.failed", project_id=self.project_id,
            payload={"action": self.action, "code": code, "stage": "before_save" if saving else "before_send"},
        )
        db.commit()
        raise RequesterAccessLost(f"{message} {'The result was discarded.' if saving else 'Nothing further was sent.'}")
