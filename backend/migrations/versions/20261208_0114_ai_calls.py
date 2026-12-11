"""Add `ai_calls` (X.281): one provenance row per model or embedding call.

Revision ID: 20261208_0114
Revises: 20261125_0112
Create Date: 2026-12-08

Additive: one new table, no data change. Rows hold digests, the actual model, the endpoint host, the parameters
and how the call ended; never the text sent or received. `project_id` and `usage_id` are plain ids, like
`llm_usage`, so the history outlives a project.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "20261208_0114"
down_revision: Union[str, Sequence[str], None] = "20261125_0112"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ai_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("usage_id", sa.Uuid(), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("purpose", sa.String(50), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("provider", sa.String(255), nullable=False),
        sa.Column("model", sa.String(255), nullable=False),
        sa.Column("prompt_candidates", sa.JSON(), nullable=False),
        sa.Column("system_prompt_sha256", sa.String(64), nullable=True),
        sa.Column("input_sha256", sa.String(64), nullable=False),
        sa.Column("output_sha256", sa.String(64), nullable=True),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("outcome", sa.String(30), nullable=False),
        sa.Column("error_type", sa.String(100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_ai_calls_project_id", "ai_calls", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_ai_calls_project_id", table_name="ai_calls")
    op.drop_table("ai_calls")
