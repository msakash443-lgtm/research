"""X.293 upgrade: a review stays current only when the stored PDF is provably the one it covered."""

import json
import uuid

import sqlalchemy as sa
from alembic import command

DIGEST = "a" * 64
BEFORE, REVIEWED, AFTER = "2026-10-01T00:00:00+00:00", "2026-10-02T00:00:00+00:00", "2026-10-03T00:00:00+00:00"


def _stored(checked_at, **extra):
    return {"status": "stored", "sha256": DIGEST, "checked_at": checked_at, **extra}


# name -> (PDF stored now, fulltext_access, expected verified_by_human, expected digest)
CASES = {
    "same_pdf": (True, _stored(BEFORE), True, DIGEST),
    "replaced": (True, _stored(AFTER), False, None),
    "withdrawn": (False, {"status": "withdrawn", "previous": _stored(BEFORE)}, False, DIGEST),
    "no_digest": (True, {"status": "stored", "checked_at": BEFORE}, False, None),
    "no_record": (True, None, False, None),
}


def test_upgrade_keeps_only_reviews_of_the_stored_pdf_current(migrator):
    config, engine = migrator
    command.upgrade(config, "20261224_0119")
    owner, project = uuid.uuid4(), uuid.uuid4()
    ids = {name: uuid.uuid4() for name in CASES}
    with engine.begin() as db:
        db.execute(sa.text("INSERT INTO users (id, email) VALUES (:id, 'review-pdf@example.test')"), {"id": owner})
        db.execute(sa.text("INSERT INTO projects (id, owner_id, title) VALUES (:id, :owner, 'Migration')"), {"id": project, "owner": owner})
        for name, (stored, access, _, _) in CASES.items():
            source = uuid.uuid4()
            db.execute(sa.text(
                "INSERT INTO sources (id, project_id, title, source_type, metadata_verified, fulltext_path, fulltext_access) "
                "VALUES (:id, :project, :title, 'article', false, :path, CAST(:access AS json))"
            ), {"id": source, "project": project, "title": name, "path": "key" if stored else None, "access": json.dumps(access)})
            db.execute(sa.text(
                "INSERT INTO extractions (id, project_id, source_id, schema_version, fields_json, evidence_spans, "
                "verified_by_human, verified_by, verified_at, extracted_by, extractor) "
                "VALUES (:id, :project, :source, 'default@2', '{}', '{}', true, 'reviewer', :at, 'human', 'tester')"
            ), {"id": ids[name], "project": project, "source": source, "at": REVIEWED})
            db.execute(sa.text(
                "INSERT INTO artifacts (id, project_id, kind, ref_id, stage, status, created_by) "
                "VALUES (:id, :project, 'extraction', :ref, 'extracted', 'current', 'tester')"
            ), {"id": uuid.uuid4(), "project": project, "ref": str(ids[name])})

    command.upgrade(config, "20261227_0120")
    with engine.connect() as db:
        rows = {row.id: row for row in db.execute(sa.text(
            "SELECT e.id, e.verified_by_human, e.verified_by, e.verified_at, e.verified_pdf_sha256, a.status::text AS artifact "
            "FROM extractions e JOIN artifacts a ON a.ref_id = e.id::text"
        ))}
    for name, (_, _, current, digest) in CASES.items():
        row = rows[ids[name]]
        assert (row.verified_by_human, row.verified_pdf_sha256) == (current, digest), name
        assert row.artifact == ("current" if current else "stale"), name
        assert row.verified_by == "reviewer" and row.verified_at is not None, name

    command.downgrade(config, "20261224_0119")
    command.upgrade(config, "head")
    command.check(config)
