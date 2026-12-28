"""Check a stored source against scholarly services and record the outcome (plan M1.10.2).

`verify_source` runs `citation_verifier.verify_citation` on the source's own title, authors, year
and DOI. This is the **only automated path** to `metadata_verified` (the other is a person's
`/verify`); a static test keeps it that way.

* Whatever the verdict, the check is stored on the source (`verification`: verdict, reasons,
  services consulted, matched record id - no source text) and audited as
  `source.verification_checked` with the same facts.
* Only a `verified` verdict sets `metadata_verified`, with `verification_method = "automatic"`,
  the time, and the actor `agent:citation-verifier`. It never replaces a person's verification.
* An automatic verification is **not a person's review**: `Source.is_automated` stays true for
  retrieved sources, so prompts still say it was retrieved automatically and ranking is unchanged.
* A later check that no longer matches (`mismatch`) **revokes** an automatic verification (audited
  `source.verification_revoked`). `not_found`/`unavailable` change nothing - a service not knowing a
  work, or being down, is no reason to take verification away. A person's verification is never revoked.
* **No row is locked while the services are asked** (X.331). The source is locked afterwards, and the answer is
  used only if it is about the metadata the source still has; if that changed meanwhile, the services are asked again.
* A `retracted` flag from a service is added to the source's `quality_flags`.
* The venue/ISSN is compared with the owner-supplied predatory list (X.201): a match sets the
  `predatory_venue_match` flag and `verification["venue_check"]` (list, journal, reason). A warning only.
* This confirms the metadata matches a scholarly record. Where the source was itself retrieved from
  one of the consulted services, that service agreeing with itself adds little; the verdict lists
  which services answered so a person can judge.
"""

from __future__ import annotations

import uuid
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.citation_verifier import Reference, VerificationResult, Verdict, verify_citation
from app.connectors.base import Connector
from app.models import Claim, ClaimEvidence, JournalCandidate, Project, Source, utcnow
from app.venue_check import PREDATORY_FLAG, ListedVenue, match_venue, source_issns

AGENT_VERIFIER = "agent:citation-verifier"
MAX_LOOKUPS = 3


class SourceGone(ValueError):
    """The source was merged away or removed while it was being checked."""


class SourceChanging(RuntimeError):
    """The source's metadata changed during every lookup. Checking again later can work."""


def _venue_check(db: Session, project: Project, source: Source) -> dict | None:
    """X.201: the source's venue/ISSN against the predatory list the owner supplied (journal candidates marked
    `official_predatory`). No list supplied means no match and no error. A match is a warning for a person to judge."""
    rows = db.scalars(select(JournalCandidate).where(
        JournalCandidate.project_id == project.id, JournalCandidate.official_predatory.is_(True)
    ).order_by(JournalCandidate.name, JournalCandidate.id)).all()
    listed = [ListedVenue(name=row.name, issns=tuple(row.issns or ()), list_name=row.source_url) for row in rows]
    return match_venue(source.venue, source_issns(source.source_ids), listed) if listed else None


def _reference(source: Source) -> Reference:
    return Reference(
        title=source.title, authors=tuple(str(a) for a in (source.authors or [])), year=source.year, doi=source.doi,
    )


def _look_up_and_lock(db: Session, project_id: uuid.UUID, source: Source, connectors: Sequence[Connector]) -> tuple[Source, VerificationResult]:
    """Ask the services, then lock the source. The verdict returned is about the metadata of the locked row."""
    source_id, reference = source.id, _reference(source)
    for _ in range(MAX_LOOKUPS):
        result = verify_citation(reference, connectors)
        # Claim verification takes the same row lock, so what follows is serial with it: a claim verified during the
        # lookup is seen below, and one verified after this commits sees the source as it then is.
        locked = db.scalar(
            select(Source).where(Source.id == source_id, Source.project_id == project_id)
            .with_for_update().execution_options(populate_existing=True)
        )
        if locked is None or locked.merged_into is not None:
            raise SourceGone("The source for this check no longer exists in the project.")
        if _reference(locked) == reference:
            return locked, result
        reference = _reference(locked)
        db.rollback()  # releases the row; nothing has been written yet
    raise SourceChanging("The source's metadata kept changing while it was being checked.")


def verify_source(db: Session, *, project: Project, source: Source, connectors: Sequence[Connector], requested_by: str) -> VerificationResult:
    """Check `source` and record the outcome. Call it with nothing unsaved in `db`; the caller commits."""
    source, result = _look_up_and_lock(db, project.id, source, connectors)
    summary = result.summary()
    now = utcnow()
    venue_match = _venue_check(db, project, source)
    source.verification = {**summary, "checked_at": now.isoformat(), "venue_check": venue_match}
    flags = [flag for flag in (source.quality_flags or []) if flag != PREDATORY_FLAG]
    if venue_match:
        flags.append(PREDATORY_FLAG)
    if flags != list(source.quality_flags or []):
        source.quality_flags = flags

    if result.verdict is Verdict.verified and not source.metadata_verified:
        source.metadata_verified = True
        source.verification_method = "automatic"
        source.verified_at = now
        source.verified_by = AGENT_VERIFIER
        audit.record(
            db, actor=AGENT_VERIFIER, action="source.verified", project_id=project.id,
            payload={"source_id": str(source.id), "method": "automatic", "matched": summary["matched"], "requested_by": requested_by},
        )
    elif result.verdict is Verdict.mismatch and source.metadata_verified and source.verification_method == "automatic":
        source.metadata_verified = False
        source.verification_method = source.verified_at = source.verified_by = None
        audit.record(
            db, actor=AGENT_VERIFIER, action="source.verification_revoked", project_id=project.id,
            payload={"source_id": str(source.id), "reasons": summary["reasons"], "requested_by": requested_by},
        )
        claim_ids = db.scalars(
            select(Claim.id).join(ClaimEvidence, ClaimEvidence.claim_id == Claim.id).where(
                Claim.project_id == project.id, ClaimEvidence.source_id == source.id, Claim.verified.is_(True)
            ).distinct()
        ).all()
        if claim_ids:
            db.query(Claim).filter(Claim.id.in_(claim_ids)).update({Claim.verified: False}, synchronize_session=False)
            audit.record(
                db, actor=AGENT_VERIFIER, action="claim.verification_revoked", project_id=project.id,
                payload={"source_id": str(source.id), "claim_ids": [str(claim_id) for claim_id in claim_ids],
                         "claim_count": len(claim_ids), "reason": "source_verification_revoked"},
            )
    if "retracted" in result.flags and "retracted" not in (source.quality_flags or []):
        source.quality_flags = [*(source.quality_flags or []), "retracted"]
    if "retracted" in result.flags or "retracted" in (source.quality_flags or []):
        support_rows = db.scalars(
            select(ClaimEvidence).join(Claim, ClaimEvidence.claim_id == Claim.id).where(
                Claim.project_id == project.id,
                ClaimEvidence.source_id == source.id,
                ClaimEvidence.support_confirmed_by.is_not(None),
            ).with_for_update(of=ClaimEvidence)
        ).all()
        for evidence in support_rows:
            evidence.support_confirmed_by = None
            evidence.support_confirmed_at = None
        if support_rows:
            audit.record(
                db, actor=AGENT_VERIFIER, action="citation.support_confirmation_revoked", project_id=project.id,
                payload={"source_id": str(source.id),
                         "evidence_ids": [str(evidence.id) for evidence in support_rows],
                         "evidence_count": len(support_rows), "reason": "source_retracted"},
            )
        claim_ids = db.scalars(
            select(Claim.id).join(ClaimEvidence, ClaimEvidence.claim_id == Claim.id).where(
                Claim.project_id == project.id, ClaimEvidence.source_id == source.id, Claim.verified.is_(True)
            ).distinct()
        ).all()
        if claim_ids:
            db.query(Claim).filter(Claim.id.in_(claim_ids)).update(
                {Claim.verified: False}, synchronize_session=False)
            audit.record(
                db, actor=AGENT_VERIFIER, action="claim.verification_revoked", project_id=project.id,
                payload={"source_id": str(source.id), "claim_ids": [str(claim_id) for claim_id in claim_ids],
                         "claim_count": len(claim_ids), "reason": "source_retracted"},
            )

    audit.record(
        db, actor=AGENT_VERIFIER, action="source.verification_checked", project_id=project.id,
        payload={"source_id": str(source.id), "requested_by": requested_by, **summary},
    )
    project.touch()
    return result
