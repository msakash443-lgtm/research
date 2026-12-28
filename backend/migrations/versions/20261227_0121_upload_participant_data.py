"""Record whether an uploaded document contains participant data (X.288).

NULL means nobody has said, so existing uploads go only to the local model until a person classifies them.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261227_0121"
down_revision = "20261227_0120"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("uploaded_documents", sa.Column("contains_participant_data", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("uploaded_documents", "contains_participant_data")
