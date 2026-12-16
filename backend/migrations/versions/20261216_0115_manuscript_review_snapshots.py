"""Store immutable deterministic manuscript review snapshots (X.211)."""
from alembic import op
import sqlalchemy as sa

revision = "20261216_0115"
down_revision = "20261125_0112"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "manuscript_review_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("review_json", sa.JSON(), nullable=False),
        sa.Column("review_hash", sa.String(64), nullable=False),
        sa.Column("created_by", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_manuscript_review_snapshots_project_id", "manuscript_review_snapshots", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_manuscript_review_snapshots_project_id", table_name="manuscript_review_snapshots")
    op.drop_table("manuscript_review_snapshots")
