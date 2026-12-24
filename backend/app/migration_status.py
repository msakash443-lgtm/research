"""Schema compatibility for web readiness, worker startup, and worker health."""

from __future__ import annotations

import logging
from functools import cache
from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from app.models import Base

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"

logger = logging.getLogger(__name__)


@cache  # once per process: readiness probes repeat every few seconds
def _warn_unknown_revision(revision: str) -> None:
    logger.warning(
        "Database revision %s is newer than or unknown to this release; continuing because every application "
        "table exists.", revision,
    )


def _has_application_tables(inspector: Any) -> bool:
    return Base.metadata.tables.keys() <= set(inspector.get_table_names())


def script_directory() -> ScriptDirectory:
    config = Config(str(ALEMBIC_INI))
    return ScriptDirectory.from_config(config)


def database_migration_status(engine: Engine, *, allow_unversioned: bool = False) -> dict[str, Any] | None:
    """Return the schema issue, or None when usable. Database errors propagate to the caller.

    Only AUTO_CREATE_SCHEMA development/test databases may omit the Alembic version table.
    A stamped database must be at the single code head, or at a revision this release does not know
    while still holding all its tables: a release job has migrated ahead, or the release was rolled back.
    """
    with engine.connect() as connection:
        inspector = inspect(connection)
        if inspector.has_table("alembic_version"):
            revisions = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
        elif allow_unversioned:
            revisions = None
        else:
            revisions = []

        if revisions is not None:
            if not revisions:
                return {"message": "database has no applied Alembic revision; run `alembic upgrade head`."}
            if len(revisions) != 1:
                return {"message": "database has multiple Alembic revisions; verify the migration history."}
            try:
                script = script_directory()
                head = script.get_current_head()
            except CommandError:
                return {"message": "could not determine the application's Alembic head; verify the release image."}
            if head is None:
                return {"message": "the application has no Alembic head; verify the release image."}
            db_revision = revisions[0]
            if db_revision != head:
                # Compare whole histories: a path between the two revisions skips the other side of a merge.
                history = {step.revision for step in script.walk_revisions(head=head)}
                if db_revision not in history:
                    if _has_application_tables(inspector):
                        _warn_unknown_revision(db_revision)
                        return None
                    return {"message": "database Alembic revision does not match this release; verify the database and release versions."}
                behind = len(history - {step.revision for step in script.walk_revisions(head=db_revision)})
                return {
                    "behind": behind,
                    "db_revision": db_revision,
                    "code_revision": head,
                    "message": f"database is {behind} migration(s) behind the code; run `alembic upgrade head`.",
                }

        # A version stamp alone doesn't prove that any application tables exist.
        if not _has_application_tables(inspector):
            return {"message": "database is missing application tables; verify schema initialization and migration history."}
    return None
