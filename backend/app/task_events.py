"""The order in which finished tasks are reported to pollers (X.298.1).

A finish time is chosen before its transaction commits, so a cursor over finish times can move past a task that
commits late and never report it. Each terminal task gets a number instead, and a poller reads only when no numbered
task is still uncommitted:

* the writer takes the project's advisory lock SHARED, then draws the number, and holds the lock until it commits.
  Writers never wait for each other;
* the reader needs the lock EXCLUSIVE. While it holds it, every number drawn is committed, and any later one is
  higher, so nothing can appear behind the cursor it returns. It tries and backs off rather than queueing: a queued
  exclusive request would make writers wait behind it, which could deadlock with the row locks they hold.
"""

from __future__ import annotations

import time
import uuid

from sqlalchemy import ColumnElement, String, cast, func, select
from sqlalchemy.orm import Session

SEQUENCE_NAME = "task_event_seq"  # `app.models.TASK_EVENT_SEQ`; named here so this module does not import the models
LOCK_NAMESPACE = 29811  # first key of the two-key advisory lock; the second is a hash of the project id
READ_WAIT_SECONDS = 3.0
_RETRY_SECONDS = 0.05


class EventsBusy(RuntimeError):
    """A task of the project stayed between finishing and committing for the whole wait. Try again later."""


def _lock_key(project_id: uuid.UUID) -> ColumnElement[int]:
    return func.hashtext(cast(str(project_id), String))


def next_event_seq(db: Session, project_id: uuid.UUID) -> ColumnElement[int]:
    """The `Task.event_seq` value for an UPDATE that ends a task. The caller commits soon after it."""
    db.execute(select(func.pg_advisory_xact_lock_shared(LOCK_NAMESPACE, _lock_key(project_id))))
    return func.nextval(SEQUENCE_NAME)


def wait_for_settled_events(db: Session, project_id: uuid.UUID) -> None:
    """Return once every numbered task of the project is committed, and keep it so until the caller's transaction
    ends. Raises `EventsBusy` after `READ_WAIT_SECONDS`."""
    deadline = time.monotonic() + READ_WAIT_SECONDS
    while not db.scalar(select(func.pg_try_advisory_xact_lock(LOCK_NAMESPACE, _lock_key(project_id)))):
        if time.monotonic() >= deadline:
            raise EventsBusy("A task of this project is still being saved.")
        time.sleep(_RETRY_SECONDS)
