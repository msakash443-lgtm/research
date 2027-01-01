"""M8.19 migration: approvals can't be changed, and recorded reviews block the downgrade."""

import uuid

import pytest
import sqlalchemy as sa
from alembic import command

SETUP = (
    "INSERT INTO users (id, email) VALUES (:owner, 'figure-reviews@example.test')",
    "INSERT INTO projects (id, owner_id, title) VALUES (:project, :owner, 'Migration')",
    "INSERT INTO uploaded_documents (id, project_id, filename, media_type, sha256, size, storage_key, uploaded_by) "
    "VALUES (:document, :project, 'p.pdf', 'application/pdf', :sha, 1, 'k', 't')",
    "INSERT INTO figures (id, project_id, uploaded_document_id, kind, title, created_by) VALUES (:figure, :project, :document, 'k', 't', 't')",
    "INSERT INTO figure_versions (id, project_id, figure_id, number, spec_json, spec_hash, origin, created_by) "
    "VALUES (:version, :project, :figure, 1, '{}', :sha, 'human_edited', 't')",
    "INSERT INTO figure_comments (id, project_id, figure_version_id, severity, body, created_by) "
    "VALUES (gen_random_uuid(), :project, :version, 'minor', 'b', 't')",
)


def test_figure_reviews_are_kept_and_block_the_downgrade(migrator):
    config, engine = migrator
    command.upgrade(config, "20261230_0127")
    ids = {name: uuid.uuid4() for name in ("owner", "project", "document", "figure", "version")} | {"sha": "a" * 64}
    with engine.begin() as db:
        for statement in SETUP:
            db.execute(sa.text(statement), ids)
        assert db.scalar(sa.text("SELECT status FROM figure_comments")) == "open"

    with pytest.raises(RuntimeError, match="figure_comments"):
        command.downgrade(config, "20261230_0126")
    with engine.begin() as db:
        db.execute(sa.text("DELETE FROM figure_comments"))
    command.downgrade(config, "20261230_0126")
    command.upgrade(config, "head")
    command.check(config)

    with engine.begin() as db:
        db.execute(
            sa.text("INSERT INTO figure_approvals (id, project_id, figure_version_id, approved_by) VALUES (gen_random_uuid(), :project, :version, 't')"), ids
        )
    for change in ("UPDATE figure_approvals SET note = 'x'", "DELETE FROM figure_approvals", "TRUNCATE figure_approvals"):
        with pytest.raises(sa.exc.DBAPIError, match="append-only"), engine.begin() as db:
            db.execute(sa.text(change))
    with pytest.raises(RuntimeError, match="figure_approvals"):
        command.downgrade(config, "20261230_0126")
