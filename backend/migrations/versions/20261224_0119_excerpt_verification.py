"""Add human verification provenance to source excerpts (X.322)."""

import sqlalchemy as sa
from alembic import op

revision = "20261224_0119"
down_revision = "20261223_0118"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("source_excerpts", sa.Column("verified_by", sa.String(length=100), nullable=True))
    op.add_column("source_excerpts", sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("source_excerpts", "verified_at")
    op.drop_column("source_excerpts", "verified_by")
