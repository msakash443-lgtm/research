"""Fence task results by workflow revision and record cleanup that must be retried (X.295).

Existing projects start at revision 0. Tasks that already failed have no cleanup due.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261227_0122"
down_revision = "20261227_0121"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("workflow_revision", sa.Integer(), server_default="0", nullable=False))
    op.add_column("tasks", sa.Column("cleanup_due_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_tasks_cleanup_due", "tasks", ["cleanup_due_at"], postgresql_where=sa.text("cleanup_due_at IS NOT NULL")
    )


def downgrade() -> None:
    op.drop_index("ix_tasks_cleanup_due", table_name="tasks")
    op.drop_column("tasks", "cleanup_due_at")
    op.drop_column("projects", "workflow_revision")
