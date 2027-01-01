"""Add `figure_comments` and `figure_approvals` (M8.19). Approvals are append-only.

Same two-layer pattern as figure_versions (migration 20261124_0110): an ORM guard (app/ledger_guard.py) plus the
database triggers installed here.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261230_0127"
down_revision = "20261230_0126"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "figure_comments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("figure_version_id", sa.Uuid(), nullable=False),
        sa.Column("element_id", sa.String(length=40), nullable=True),
        sa.Column("severity", sa.String(length=12), nullable=False),
        sa.Column("status", sa.String(length=12), server_default="open", nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["figure_version_id"], ["figure_versions.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_figure_comments_project_id", "figure_comments", ["project_id"])
    op.create_index("ix_figure_comments_figure_version_id", "figure_comments", ["figure_version_id"])
    op.create_table(
        "figure_approvals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("figure_version_id", sa.Uuid(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("approved_by", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["figure_version_id"], ["figure_versions.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("figure_version_id", "approved_by", name="uq_figure_approval_person"),
    )
    op.create_index("ix_figure_approvals_project_id", "figure_approvals", ["project_id"])
    op.execute(
        """
        CREATE OR REPLACE FUNCTION figure_approvals_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'figure_approvals is append-only: rows cannot be updated or deleted';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER figure_approvals_no_update_delete BEFORE UPDATE OR DELETE ON figure_approvals "
        "FOR EACH ROW EXECUTE FUNCTION figure_approvals_append_only()"
    )
    op.execute(
        "CREATE TRIGGER figure_approvals_no_truncate BEFORE TRUNCATE ON figure_approvals "
        "FOR EACH STATEMENT EXECUTE FUNCTION figure_approvals_append_only()"
    )


def downgrade() -> None:
    # What people said about a figure is part of its history: refuse to drop it while there is any.
    bind = op.get_bind()
    for table in ("figure_approvals", "figure_comments"):
        if bind.scalar(sa.text(f"SELECT count(*) FROM {table}")):
            raise RuntimeError(f"{table} still has rows; refusing to drop the figure's review history")
    op.drop_table("figure_approvals")
    op.execute("DROP FUNCTION figure_approvals_append_only()")
    op.drop_table("figure_comments")
