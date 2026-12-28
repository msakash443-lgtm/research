"""Registry mapping a task `type` to the code that runs it.

A handler takes the `ClaimedTask` and returns normally on success. Any exception fails
the attempt (and is retried with backoff until `max_attempts`). Raise `PermanentTaskError`
when retrying cannot help; the task then ends `failed` immediately. An optional
`on_failure` hook runs when a task of that type ends `failed` for good, so the domain record
it was working on can be marked failed too (never left looking in progress). It writes in the
transaction that fails the task and must not commit. If it raises, only its own writes are undone
and the worker runs it again later, so it must be safe to repeat.

A handler that writes results calls `task.ensure_owned()` before each step that has side
effects, without a session if an external call follows: with one, it locks the project and task
rows until the commit. Its last commit goes through `task.finish(db)`, so the result and the
task's completion are saved together or not at all. If the worker lost its lease and the task
was handed to another worker, both raise `TaskOwnershipLost`: the handler must stop and write
nothing, because the new owner is doing the work.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.models import GateCode


class TaskOwnershipLost(Exception):
    """This worker no longer owns the task (lease lapsed, task taken over). Stop without writing."""


class WorkflowChanged(TaskOwnershipLost):
    """The project re-entered an earlier stage after this attempt was claimed, so its result rests on work that
    is being redone. The worker still owns the task: this attempt is discarded and a new one starts over."""


@dataclass(frozen=True)
class ClaimedTask:
    id: uuid.UUID
    project_id: uuid.UUID
    type: str
    payload: dict[str, Any] | None
    attempt: int
    # `Project.workflow_revision` when this attempt was claimed.
    workflow_revision: int = 0
    # Set by the heartbeat thread when a lease renewal is refused.
    lost: threading.Event = field(default_factory=threading.Event, compare=False, repr=False)
    # Set by `finish`: the task's completion is part of the handler's own commit.
    finished: threading.Event = field(default_factory=threading.Event, compare=False, repr=False)

    def ensure_owned(self, db: Session | None = None, *, any_revision: bool = False) -> None:
        """Raise `TaskOwnershipLost` unless this attempt still owns the task, or `WorkflowChanged` if the
        project has re-entered a stage since the attempt was claimed.

        With `db`, the check runs in that session's transaction and locks the project row, then the
        task row, until the caller commits, so neither can change between this check and that commit.
        Never make an external call while holding them. `any_revision` skips the re-entry check, for
        work whose record must be kept whatever stage the project is at.
        """
        from app.task_queue import owns_task, workflow_revision  # task_queue imports this module

        if self.lost.is_set():
            raise self._ownership_lost()
        # Project before task: the order gate approval and failure reports take them in.
        revision = workflow_revision(self.project_id, db)
        if not owns_task(self.id, self.attempt, db):
            self.lost.set()
            raise self._ownership_lost()
        if not any_revision and revision != self.workflow_revision:
            raise WorkflowChanged(
                "The project went back to an earlier stage while this was running, so the result was discarded."
            )

    def finish(self, db: Session, *, any_revision: bool = False) -> None:
        """Check as `ensure_owned(db)` does and complete the task in the same transaction. Call it last,
        just before the commit: a crash can then never leave a saved result behind an unfinished task."""
        from app.task_queue import mark_completed  # task_queue imports this module

        self.ensure_owned(db, any_revision=any_revision)
        mark_completed(db, self.id, self.attempt)
        self.finished.set()

    def _ownership_lost(self) -> TaskOwnershipLost:
        return TaskOwnershipLost(f"Task {self.id} attempt {self.attempt} is no longer owned by this worker")


class PermanentTaskError(Exception):
    """Fail the task now, without further retries."""


Handler = Callable[[ClaimedTask], None]
FailureHook = Callable[[ClaimedTask, Session], None]

HANDLERS: dict[str, Handler] = {}
FAILURE_HOOKS: dict[str, FailureHook] = {}
# Task types that must not run until a person has approved the named gate (spec section 8).
REQUIRED_GATES: dict[str, GateCode] = {}
# Task types whose stored payload holds private text: returns the payload to keep once the task
# ends `completed` or `failed` (a task that will be retried keeps its payload, because it needs it).
PAYLOAD_SCRUBS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}
# Task types whose handler may run this many seconds at most. Past that the worker stops renewing the
# lease, so a hung handler's task is reaped and handed to another worker (X.115). Unset = no limit.
MAX_RUN_SECONDS: dict[str, float] = {}


def register(
    task_type: str,
    on_failure: FailureHook | None = None,
    requires_gate: GateCode | None = None,
    scrub_payload: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    max_run_seconds: float | None = None,
) -> Callable[[Handler], Handler]:
    def decorator(handler: Handler) -> Handler:
        if task_type in HANDLERS:
            raise ValueError(f"Task type {task_type!r} already has a handler")
        HANDLERS[task_type] = handler
        if on_failure is not None:
            FAILURE_HOOKS[task_type] = on_failure
        if requires_gate is not None:
            REQUIRED_GATES[task_type] = requires_gate
        if scrub_payload is not None:
            PAYLOAD_SCRUBS[task_type] = scrub_payload
        if max_run_seconds is not None:
            MAX_RUN_SECONDS[task_type] = max_run_seconds
        return handler

    return decorator


def get_handler(task_type: str) -> Handler | None:
    return HANDLERS.get(task_type)
