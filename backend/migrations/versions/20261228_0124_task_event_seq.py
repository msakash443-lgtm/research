"""Number finished tasks in the order pollers may read them (X.298.1).

Tasks that already ended are numbered by finish time. An existing notification token keeps starting after the
tasks that ended before it was created.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261228_0124"
down_revision = "20261227_0123"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SEQUENCE task_event_seq AS bigint")
    op.add_column("tasks", sa.Column("event_seq", sa.BigInteger(), nullable=True))
    op.execute(
        "UPDATE tasks SET event_seq = ended.n FROM ("
        "SELECT id, row_number() OVER (ORDER BY finished_at, id) AS n FROM tasks "
        "WHERE status IN ('completed', 'failed') AND finished_at IS NOT NULL) AS ended WHERE ended.id = tasks.id"
    )
    op.execute("SELECT setval('task_event_seq', (SELECT coalesce(max(event_seq), 0) + 1 FROM tasks), false)")
    op.create_index("uq_tasks_project_event_seq", "tasks", ["project_id", "event_seq"], unique=True)
    op.add_column(
        "n8n_notification_tokens", sa.Column("events_after_seq", sa.BigInteger(), server_default="0", nullable=False)
    )
    op.execute(
        "UPDATE n8n_notification_tokens AS token SET events_after_seq = coalesce((SELECT max(event_seq) FROM tasks "
        "WHERE tasks.project_id = token.project_id AND tasks.finished_at < token.created_at), 0)"
    )


def downgrade() -> None:
    op.drop_column("n8n_notification_tokens", "events_after_seq")
    op.drop_index("uq_tasks_project_event_seq", table_name="tasks")
    op.drop_column("tasks", "event_seq")
    op.execute("DROP SEQUENCE task_event_seq")
