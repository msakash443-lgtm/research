"""Give `ai_calls` an actor, a task id and a parent id, and make it append-only (X.281).

Revision ID: 20261208_0115
Revises: 20261208_0114
Create Date: 2026-12-08

Three nullable columns: `actor` and `task_id` say who and which worker task a call ran for, `parent_id` ties a
schema-validation row to the call it judges. Then the same database triggers as `figure_checks` (migration
20261124_0111) so no row can be updated, deleted or truncated; the ORM guard is in `app/ledger_guard.py`.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "20261208_0115"
down_revision: Union[str, Sequence[str], None] = "20261208_0114"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MESSAGE = "ai_calls is append-only: rows cannot be updated or deleted"


def upgrade() -> None:
    op.add_column("ai_calls", sa.Column("actor", sa.String(100), nullable=True))
    op.add_column("ai_calls", sa.Column("task_id", sa.Uuid(), nullable=True))
    op.add_column("ai_calls", sa.Column("parent_id", sa.Uuid(), nullable=True))
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION ai_calls_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION '{MESSAGE}';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER ai_calls_no_update_delete BEFORE UPDATE OR DELETE ON ai_calls "
        "FOR EACH ROW EXECUTE FUNCTION ai_calls_append_only()"
    )
    op.execute(
        "CREATE TRIGGER ai_calls_no_truncate BEFORE TRUNCATE ON ai_calls "
        "FOR EACH STATEMENT EXECUTE FUNCTION ai_calls_append_only()"
    )


def downgrade() -> None:
    # The three columns would be dropped with whatever they hold; refuse rather than discard provenance.
    bind = op.get_bind()
    if bind.execute(
        sa.text("SELECT COUNT(*) FROM ai_calls WHERE actor IS NOT NULL OR task_id IS NOT NULL OR parent_id IS NOT NULL")
    ).scalar():
        raise RuntimeError("ai_calls rows carry actor, task or parent ids; refusing to drop them")
    op.execute("DROP TRIGGER IF EXISTS ai_calls_no_truncate ON ai_calls")
    op.execute("DROP TRIGGER IF EXISTS ai_calls_no_update_delete ON ai_calls")
    op.execute("DROP FUNCTION IF EXISTS ai_calls_append_only()")
    op.drop_column("ai_calls", "parent_id")
    op.drop_column("ai_calls", "task_id")
    op.drop_column("ai_calls", "actor")
