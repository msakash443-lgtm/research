"""Let a figure be drawn from an analysis run instead of an uploaded document (M8.12)."""

import sqlalchemy as sa
from alembic import op

revision = "20261230_0126"
down_revision = "20261229_0125"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("figures", "uploaded_document_id", existing_type=sa.Uuid(), nullable=True)
    op.add_column("figures", sa.Column("analysis_run_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("figures_analysis_run_id_fkey", "figures", "analysis_runs", ["analysis_run_id"], ["id"])
    op.create_index("ix_figures_analysis_run_id", "figures", ["analysis_run_id"])
    op.create_check_constraint("ck_figures_one_origin", "figures", "num_nonnulls(uploaded_document_id, analysis_run_id) = 1")


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM figures WHERE analysis_run_id IS NOT NULL")):
        raise RuntimeError("figures still has statistical charts; refusing to drop the analysis run they were drawn from")
    op.drop_constraint("ck_figures_one_origin", "figures", type_="check")
    op.drop_index("ix_figures_analysis_run_id", table_name="figures")
    op.drop_constraint("figures_analysis_run_id_fkey", "figures", type_="foreignkey")
    op.drop_column("figures", "analysis_run_id")
    op.alter_column("figures", "uploaded_document_id", existing_type=sa.Uuid(), nullable=False)
