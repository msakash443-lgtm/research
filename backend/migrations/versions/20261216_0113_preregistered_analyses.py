"""Store the pre-collection lock separately from dataset-bound analysis plans."""

from alembic import op
import sqlalchemy as sa

revision = "20261216_0113"
down_revision = "20261125_0112"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "preregistered_analyses",
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), primary_key=True),
        sa.Column("spec_json", sa.JSON(), nullable=False),
        sa.Column("spec_sha256", sa.String(64), nullable=False),
        sa.Column("locked_by", sa.String(100), nullable=False),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("bound_plan_id", sa.Uuid(), sa.ForeignKey("analysis_plans.id")),
    )


def downgrade() -> None:
    op.drop_table("preregistered_analyses")
