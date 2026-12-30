"""Schema compatibility for web readiness, worker startup, and worker health."""

from __future__ import annotations

import logging
from functools import cache
from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, PrimaryKeyConstraint, UniqueConstraint, inspect, text
from sqlalchemy.engine import Connection, Engine

from app.models import Base

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"

logger = logging.getLogger(__name__)

# One catalog query each: readiness probes repeat every few seconds, and reflecting ~100 tables one by one is slow.
_COLUMNS = text("""
    SELECT c.relname, a.attname
    FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
    WHERE c.relnamespace = current_schema()::text::regnamespace AND c.relkind IN ('r', 'p')
      AND a.attnum > 0 AND NOT a.attisdropped
""")
_CONSTRAINTS = text("""
    SELECT c.relname, k.contype::text, k.conname,
           ARRAY(SELECT a.attname::text FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attnum = ANY (k.conkey))
    FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
    WHERE c.relnamespace = current_schema()::text::regnamespace AND k.contype IN ('p', 'u', 'f', 'c')
""")
_CONSTRAINT_KINDS = {PrimaryKeyConstraint: "p", UniqueConstraint: "u", ForeignKeyConstraint: "f"}
_CONSTRAINT_WORDS = {"p": "primary key", "u": "unique constraint", "f": "foreign key", "c": "check constraint"}
_NAMED_IN_MESSAGE = 3


@cache  # once per process: readiness probes repeat every few seconds
def _warn_unknown_revision(revision: str) -> None:
    logger.warning(
        "Database revision %s is newer than or unknown to this release; continuing because every application "
        "table exists.", revision,
    )


def _has_application_tables(inspector: Any) -> bool:
    return Base.metadata.tables.keys() <= set(inspector.get_table_names())


@cache
def _required_schema() -> tuple[frozenset[tuple[str, str]], frozenset[tuple[str, str, str | frozenset[str]]]]:
    """The columns and constraints the models declare. A check constraint is known by its name; the others by their
    columns, because a migration may have named them differently."""
    columns, constraints = set(), set()
    for table in Base.metadata.tables.values():
        columns.update((table.name, column.name) for column in table.columns)
        for constraint in table.constraints:
            if isinstance(constraint, CheckConstraint):
                if constraint.name:
                    constraints.add((table.name, "c", str(constraint.name)))
            elif kind := _CONSTRAINT_KINDS.get(type(constraint)):
                constraints.add((table.name, kind, frozenset(column.name for column in constraint.columns)))
    return frozenset(columns), frozenset(constraints)


def _missing_parts(connection: Connection) -> list[str]:
    """The declared columns and constraints the database lacks, as short descriptions."""
    columns, constraints = _required_schema()
    missing = [f"{table}.{column}" for table, column in sorted(columns - {(row[0], row[1]) for row in connection.execute(_COLUMNS)})]
    if missing:
        return missing  # their constraints are missing too; naming the columns is enough
    present = {
        (table, kind, name if kind == "c" else frozenset(keys))
        for table, kind, name, keys in connection.execute(_CONSTRAINTS)
    }
    return sorted(
        f"{_CONSTRAINT_WORDS[kind]} on {table} ({key if isinstance(key, str) else ', '.join(sorted(key))})"
        for table, kind, key in constraints - present
    )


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

        # A version stamp alone doesn't prove that the tables, columns and constraints of that revision exist.
        if not _has_application_tables(inspector):
            return {"message": "database is missing application tables; verify schema initialization and migration history."}
        if missing := _missing_parts(connection):
            named = "; ".join(missing[:_NAMED_IN_MESSAGE])
            more = f"; and {len(missing) - _NAMED_IN_MESSAGE} more" if len(missing) > _NAMED_IN_MESSAGE else ""
            return {
                "message": f"database lacks parts of the schema its revision should have ({named}{more}); "
                "verify the migration history or restore a complete backup.",
            }
    return None
