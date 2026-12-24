"""Add project-scoped n8n notification credentials (X.283).

Revision ID: 20261211_0116
Revises: 20261208_0115
Create Date: 2026-12-11
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "20261211_0116"
down_revision: Union[str, Sequence[str], None] = "20261208_0115"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "n8n_notification_tokens",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_by", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_n8n_notification_token_hash"),
    )
    op.create_index("ix_n8n_notification_tokens_project", "n8n_notification_tokens", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_n8n_notification_tokens_project", table_name="n8n_notification_tokens")
    op.drop_table("n8n_notification_tokens")
