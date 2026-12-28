"""Record the G8 approval each formal analysis run was made under (X.296).

An existing run is bound to the approval in force only if it was made after it, the rule EC-12.2 used until now.
Every other run is kept and counts as history.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261227_0123"
down_revision = "20261227_0122"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("analysis_runs", sa.Column("g8_approved_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE analysis_runs SET g8_approved_at = gates.decided_at FROM gates "
        "WHERE gates.project_id = analysis_runs.project_id AND gates.code = 'G8' AND gates.status = 'approved' "
        "AND analysis_runs.created_at > gates.decided_at"
    )


def downgrade() -> None:
    op.drop_column("analysis_runs", "g8_approved_at")
