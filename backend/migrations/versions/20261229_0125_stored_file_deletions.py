"""Queue stored-file deletions in the transaction that drops the reference (X.300.1)."""

import sqlalchemy as sa
from alembic import op

revision = "20261229_0125"
down_revision = "20261228_0124"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "stored_file_deletions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("storage_key", sa.String(1000), nullable=False),
        sa.Column("reason", sa.String(40), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_stored_file_deletions_due", "stored_file_deletions", ["next_attempt_at"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM stored_file_deletions WHERE deleted_at IS NULL")):
        raise RuntimeError("stored_file_deletions still has files to delete; let the worker finish before downgrading")
    op.drop_index("ix_stored_file_deletions_due", table_name="stored_file_deletions")
    op.drop_table("stored_file_deletions")
