"""Once a person approves gate G3 the corpus is what they approved (X.292).

Nothing may add, merge, re-decide or re-count records until the screening stage is reopened. Writers call
`require_open_corpus` before they change anything; `Source` inserts are also checked here, so a new way of adding
sources can't miss it. Work that waits for an outside service calls `corpus_lock_reason` first (no lock is held
during the call), then `require_open_corpus` before it saves.
"""

from __future__ import annotations

import uuid

from sqlalchemy import event, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.models import Gate, GateCode, GateStatus, Project, Source


class CorpusLocked(ValueError):
    """A person approved the corpus; it must be reopened before it can change. The message says how."""


def corpus_lock_reason(db: Session | Connection, project_id: uuid.UUID) -> str | None:
    """Why the corpus can't change right now, or None. Takes no lock."""
    # G4 is approved after G3, so it alone never happens through the app; it still means an approved corpus.
    approved = set(
        db.execute(
            select(Gate.code).where(
                Gate.project_id == project_id, Gate.code.in_((GateCode.G3, GateCode.G4)), Gate.status == GateStatus.approved
            )
        ).scalars()
    )
    if not approved:
        return None
    code = GateCode.G3 if GateCode.G3 in approved else GateCode.G4
    return f"Gate {code.value} is approved, so the screened records can't change. Reopen the project at the screening stage first."


def require_open_corpus(db: Session | Connection, project_id: uuid.UUID) -> None:
    """Raise `CorpusLocked` if the corpus is approved; otherwise it can't be approved until the caller commits.

    Gate approval locks the project row first, so holding that row here orders the two.
    """
    db.execute(select(Project.id).where(Project.id == project_id).with_for_update())
    if reason := corpus_lock_reason(db, project_id):
        raise CorpusLocked(reason)


@event.listens_for(Source, "before_insert")
def _guard_source_insert(mapper, connection, source: Source) -> None:
    require_open_corpus(connection, source.project_id)
