"""Reconcile assistant tables created before Alembic recorded the revision."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261129_0113"
down_revision: Union[str, Sequence[str], None] = "20261110_0103"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    for table_name, index_name, columns in (
        ("assistant_conversations", "ix_assistant_conversations_project_id", ["project_id"]),
        ("assistant_messages", "ix_assistant_messages_conversation_id", ["conversation_id"]),
    ):
        table_exists = bind.execute(
            sa.text("SELECT to_regclass(:table_name) IS NOT NULL"),
            {"table_name": table_name},
        ).scalar()
        if table_exists:
            index_exists = bind.execute(
                sa.text("SELECT to_regclass(:index_name) IS NOT NULL"),
                {"index_name": index_name},
            ).scalar()
            if not index_exists:
                op.create_index(index_name, table_name, columns)


def downgrade() -> None:
    bind = op.get_bind()
    for index_name, table_name in (
        ("ix_assistant_messages_conversation_id", "assistant_messages"),
        ("ix_assistant_conversations_project_id", "assistant_conversations"),
    ):
        if bind.execute(sa.text("SELECT to_regclass(:index_name) IS NOT NULL"), {"index_name": index_name}).scalar():
            op.drop_index(index_name, table_name=table_name)
