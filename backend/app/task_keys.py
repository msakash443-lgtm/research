"""Idempotency keys for tasks a person may ask for again."""

from __future__ import annotations

import uuid

from sqlalchemy import func, or_, select

from app.models import Task, TaskStatus


def retry_aware_key(db, project_id: uuid.UUID, base: str) -> str:
    """An idempotency key that lets a person ask again after the task for `base` failed.

    The key is unique per project, so reusing it returns the old failed task and nothing runs again. A failed
    attempt stays on record (never reset or deleted); each one moves the key to `base:retry-N`, where N is the
    number of failed tasks already holding a key of this family. While the latest task is queued, running,
    blocked, paused or completed, the same key is returned, so a repeated request is still deduplicated.
    """
    failed = db.scalar(
        select(func.count()).select_from(Task).where(
            Task.project_id == project_id,
            Task.status == TaskStatus.failed,
            or_(Task.idempotency_key == base, Task.idempotency_key.startswith(f"{base}:retry-", autoescape=True)),
        )
    )
    return base if not failed else f"{base}:retry-{failed}"
