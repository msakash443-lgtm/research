"""Scope cached embeddings by provider endpoint and model revision (X.312)."""

import sqlalchemy as sa
from alembic import op

revision = "20261223_0118"
down_revision = "20261223_0117"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "embedding_spaces",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("dims", sa.Integer(), nullable=False),
    )
    for table in ("source_embeddings", "cluster_runs"):
        # Legacy rows have no known provider or revision; never assign them to a new space.
        op.add_column(table, sa.Column("embedding_space_id", sa.String(64), nullable=True))
        op.create_foreign_key(f"fk_{table}_embedding_space", table, "embedding_spaces", ["embedding_space_id"], ["id"])
    op.drop_constraint("uq_source_embedding", "source_embeddings", type_="unique")
    op.create_unique_constraint("uq_source_embedding", "source_embeddings", ["source_id", "embedding_space_id", "text_hash"])


def downgrade() -> None:
    # Old code cannot safely distinguish the new spaces. Discard only their derived cache rows;
    # preserve historical runs, labels, and the original legacy cache rows.
    op.execute("DELETE FROM source_embeddings WHERE embedding_space_id IS NOT NULL")
    op.drop_constraint("uq_source_embedding", "source_embeddings", type_="unique")
    op.create_unique_constraint("uq_source_embedding", "source_embeddings", ["source_id", "model", "text_hash"])
    for table in ("cluster_runs", "source_embeddings"):
        op.drop_constraint(f"fk_{table}_embedding_space", table, type_="foreignkey")
        op.drop_column(table, "embedding_space_id")
    op.drop_table("embedding_spaces")
