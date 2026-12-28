"""Current extraction review queue and the G4 readiness condition."""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import audit, project_schemas
from app.artifacts import invalidate_artifacts
from app.extraction_schema import SchemaError, schema_version
from app.models import Extraction, Project, Source
from app.screening import included_sources

EXTRACTION_KIND = "extraction"  # artifact kind for one extraction (X.42)


def stored_pdf_sha256(source: Source) -> str | None:
    """Digest of the PDF stored for `source` now; None when there is none."""
    return (source.fulltext_access or {}).get("sha256") if source.fulltext_path else None


def lapse_reviews(db: Session, project: Project, source: Source, *, actor: str) -> list[str]:
    """The source's PDF is being withdrawn: its extraction reviews stop being current. The caller holds the project
    lock (as `verify` does) and commits.

    Who reviewed, when and which PDF stay on the row. Storing a PDF again, even the same file, needs a new review.
    """
    rows = db.scalars(select(Extraction).where(
        Extraction.project_id == project.id, Extraction.source_id == source.id, Extraction.verified_by_human.is_(True)
    )).all()
    if not rows:
        return []
    ids = [str(row.id) for row in rows]
    for row in rows:
        audit.record(db, actor=actor, action="extraction.verification_lapsed", project_id=project.id,
                     payload={"extraction_id": str(row.id), "source_id": str(source.id), "reason": "fulltext_withdrawn",
                              "verified_by": row.verified_by, "verified_at": row.verified_at.isoformat(),
                              "pdf_sha256": row.verified_pdf_sha256})
    # `updated_at` decides which extraction of a paper is the current one, and this is not an edit.
    db.execute(update(Extraction).where(Extraction.id.in_([row.id for row in rows]))
               .values(verified_by_human=False, updated_at=Extraction.updated_at)
               .execution_options(synchronize_session=False))
    for row in rows:
        db.expire(row)
    invalidate_artifacts(db, project.id, EXTRACTION_KIND, set(ids), "The PDF this extraction was reviewed against was withdrawn")
    return ids


def current_rows(db: Session, project: Project, *, schema_name: str | None = None) -> list[tuple[object, Extraction | None]]:
    """Newest extraction per included paper, optionally limited to one schema for targeted review."""
    sources = included_sources(db, project)
    chosen = {}
    query = select(Extraction).where(Extraction.project_id == project.id)
    if schema_name is not None:
        query = query.where(Extraction.schema_version.startswith(schema_name + "@", autoescape=True))
    for row in db.scalars(query):
        current = chosen.get(row.source_id)
        rank = lambda item: (item.updated_at or item.created_at, str(item.id))
        if current is None or rank(row) > rank(current):
            chosen[row.source_id] = row
    return [(source, chosen.get(source.id)) for source in sources]


def schema_for_row(db: Session, project: Project, row: Extraction):
    name = row.schema_version.rpartition("@")[0]
    schema = project_schemas.resolve(db, project.id, name)
    if schema_version(schema) != row.schema_version:
        raise SchemaError(f"Extraction {row.id} uses an old schema version; create a new extraction")
    return schema


def g4_problem(db: Session, project: Project) -> str | None:
    current = current_rows(db, project)
    for source, row in current:
        if row is None:
            return f"G4 waits for an extraction of source {source.id}"
        try:
            schema_for_row(db, project, row)
        except SchemaError:
            return f"G4 waits for a current-schema extraction of source {source.id}"
        if not row.verified_by_human:
            return f"G4 waits for human verification of source {source.id}"
        if row.verified_pdf_sha256 is None or row.verified_pdf_sha256 != stored_pdf_sha256(source):
            return f"G4 waits for human verification of source {source.id} against its stored PDF"
    return None




