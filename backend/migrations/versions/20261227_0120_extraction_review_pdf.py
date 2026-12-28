"""Bind each extraction review to the sha256 of the PDF it covered (X.293).

A stored PDF can only change by being withdrawn and stored again, and storing records its digest and time. So a review
made at or after that time covered that file. Reviews of a PDF that is gone, replaced or without a recorded digest stop
counting as current; who reviewed and when is kept. Downgrading does not restore them.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261227_0120"
down_revision = "20261224_0119"
branch_labels = None
depends_on = None

# The access record of the PDF stored now, or of the last one if it was withdrawn.
_BACKFILL = """
UPDATE extractions AS e
SET verified_pdf_sha256 = pdf.access ->> 'sha256'
FROM (
    SELECT id, CASE WHEN fulltext_path IS NULL THEN fulltext_access -> 'previous' ELSE fulltext_access END AS access
    FROM sources
) AS pdf
WHERE pdf.id = e.source_id
  AND e.verified_by_human
  AND pdf.access ->> 'sha256' ~ '^[0-9a-f]{64}$'
  AND (pdf.access ->> 'checked_at')::timestamptz <= e.verified_at
"""

_NOT_CURRENT = """
e.verified_by_human AND NOT EXISTS (
    SELECT 1 FROM sources AS s
    WHERE s.id = e.source_id AND s.fulltext_path IS NOT NULL AND e.verified_pdf_sha256 = s.fulltext_access ->> 'sha256'
)
"""

_MARK_ARTIFACTS_STALE = f"""
UPDATE artifacts AS a
SET status = 'stale', stale_at = now(), stale_reason = 'The reviewed PDF was withdrawn, replaced or not recorded'
FROM extractions AS e
WHERE a.kind = 'extraction' AND a.status = 'current' AND a.project_id = e.project_id AND a.ref_id = e.id::text
  AND {_NOT_CURRENT}
"""


def upgrade() -> None:
    op.add_column("extractions", sa.Column("verified_pdf_sha256", sa.String(length=64), nullable=True))
    op.execute(sa.text(_BACKFILL.replace("::", "\\:\\:")))
    op.execute(sa.text(_MARK_ARTIFACTS_STALE.replace("::", "\\:\\:")))
    op.execute(sa.text(f"UPDATE extractions AS e SET verified_by_human = false WHERE {_NOT_CURRENT}"))


def downgrade() -> None:
    op.drop_column("extractions", "verified_pdf_sha256")
