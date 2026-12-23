"""Who and what a model call is running for (X.281).

`ProjectMeter.record_call` reads this to put the actor and the task id on each `ai_calls` row without every caller
passing them down. Two places set it: the task runner (the task id, and the actor named in the task payload) and
the HTTP layer (the signed-in user, set once `current_user` has accepted the session). Outside both, for example in
a script, the row simply has no actor or task id.

Stdlib only, so any layer may import it. The request scope holds a mutable object rather than a plain value:
FastAPI runs a sync dependency and the endpoint in different worker threads, each with its own copy of the
context, and only a shared object lets the dependency's answer reach the endpoint.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class CallContext:
    actor: str | None = None
    task_id: uuid.UUID | None = None


_current: ContextVar[CallContext | None] = ContextVar("ai_call_context", default=None)


def current() -> CallContext:
    return _current.get() or CallContext()


@contextmanager
def request_scope() -> Iterator[CallContext]:
    """One context per HTTP request; `set_actor` fills it in once the user is known."""
    token = _current.set(CallContext())
    try:
        yield _current.get()
    finally:
        _current.reset(token)


@contextmanager
def task_scope(task_id: uuid.UUID, actor: str) -> Iterator[CallContext]:
    """The task a worker is running and who it runs for."""
    token = _current.set(CallContext(actor=actor, task_id=task_id))
    try:
        yield _current.get()
    finally:
        _current.reset(token)


def set_actor(actor: str) -> None:
    """Name the signed-in user for the current request. Does nothing outside a request or task scope."""
    context = _current.get()
    if context is not None:
        context.actor = actor
