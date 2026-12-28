"""Run one task from the queue: claim, dispatch to its handler, keep the lease alive, report."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import datetime

from app import arxiv_fulltext_task, audit, task_handlers  # noqa: F401  (importing registers the handlers)
from app import ai_context
from app.config import get_settings
from app.database import SessionLocal
from app.gates import gate_is_approved
from app.task_queue import block_claimed_task, claim_next_task, complete_task, fail_task, heartbeat
from app.task_registry import (
    MAX_RUN_SECONDS, REQUIRED_GATES, ClaimedTask, PermanentTaskError, TaskOwnershipLost, WorkflowChanged, get_handler,
)

logger = logging.getLogger(__name__)


def _heartbeat_loop(task: ClaimedTask, stop: threading.Event, interval: float, max_run_seconds: float | None = None) -> None:
    """Renew the lease while the handler runs, so a long task isn't reaped as dead. Past `max_run_seconds`
    it stops renewing, so a hung handler's lease lapses and the task is reaped and handed on (X.115)."""
    started = time.monotonic()
    while not stop.wait(interval):
        if max_run_seconds is not None and time.monotonic() - started >= max_run_seconds:
            logger.warning("Task %s (%s) passed its %ss maximum run time; no longer renewing its lease", task.id, task.type, max_run_seconds)
            return
        if not heartbeat(task.id, task.attempt):
            if task.finished.is_set():
                return  # completed with its result; there is no lease left to renew
            task.lost.set()  # the handler's next ensure_owned() stops it
            logger.warning("Task %s lost its lease; another worker may have taken it over", task.id)
            return


def run_one_task(now: datetime | None = None, task_id: uuid.UUID | None = None) -> bool:
    """Claim and run a single task (the given one, if `task_id`). Returns False when nothing was due."""
    task = claim_next_task(now, task_id)
    if task is None:
        return False

    gate = REQUIRED_GATES.get(task.type)
    if gate is not None:
        with SessionLocal() as db:
            approved = gate_is_approved(db, task.project_id, gate)
        if not approved:
            # Should have been blocked at enqueue; never run it without a person's approval.
            block_claimed_task(task.id, task.attempt, gate)
            return True

    handler = get_handler(task.type)
    if handler is None:
        fail_task(task.id, task.attempt, f"No handler is registered for task type {task.type!r}.", permanent=True, now=now)
        return True

    stop = threading.Event()
    interval = max(get_settings().task_lease_seconds / 3, 1)
    max_run = MAX_RUN_SECONDS.get(task.type, get_settings().task_max_run_seconds)
    beat = threading.Thread(target=_heartbeat_loop, args=(task, stop, interval, max_run), daemon=True)
    beat.start()
    try:
        with ai_context.task_scope(uuid.UUID(str(task.id)), str((task.payload or {}).get("actor") or audit.SYSTEM_WORKER)):
            handler(task)
    except WorkflowChanged as exc:
        stop.set()
        # Still ours: hand it back, so the next attempt works from the project as it is now (and waits for its gate).
        fail_task(task.id, task.attempt, str(exc), now=now)
    except TaskOwnershipLost:
        stop.set()
        # Another worker owns the task now; it reports the outcome. Report nothing from here.
        logger.warning("Task %s (%s) attempt %s stopped: ownership lost", task.id, task.type, task.attempt)
    except PermanentTaskError as exc:
        stop.set()
        fail_task(task.id, task.attempt, str(exc), permanent=True, now=now)
    except Exception as exc:
        stop.set()
        logger.exception("Task %s (%s) failed on attempt %s", task.id, task.type, task.attempt)
        fail_task(task.id, task.attempt, f"{type(exc).__name__}: {exc}", now=now)
    else:
        stop.set()
        if not complete_task(task.id, task.attempt) and not task.finished.is_set():
            logger.warning("Task %s (%s) finished but attempt %s no longer owns it", task.id, task.type, task.attempt)
    finally:
        stop.set()
        beat.join(timeout=2)
    return True
