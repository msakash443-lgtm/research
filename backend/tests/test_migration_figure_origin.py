"""M8.12 migration: a figure is drawn from one document or one analysis run, and charts block the downgrade."""

import uuid

import pytest
import sqlalchemy as sa
from alembic import command


def test_a_figure_has_exactly_one_origin_and_charts_block_the_downgrade(migrator):
    config, engine = migrator
    command.upgrade(config, "20261230_0126")
    ids = {name: uuid.uuid4() for name in ("owner", "project", "dataset", "plan", "run", "document")} | {"sha": "a" * 64}
    figure = sa.text(
        "INSERT INTO figures (id, project_id, uploaded_document_id, analysis_run_id, kind, title, created_by) "
        "VALUES (gen_random_uuid(), :project, :document, :run, 'k', 't', 't')"
    )
    with engine.begin() as db:
        for statement in (
            "INSERT INTO users (id, email) VALUES (:owner, 'figure-origin@example.test')",
            "INSERT INTO projects (id, owner_id, title) VALUES (:project, :owner, 'Migration')",
            "INSERT INTO dataset_versions (id, project_id, version_no, kind, name, content, sha256, row_count, column_names, "
            "cleaning_steps, created_by) VALUES (:dataset, :project, 1, 'raw', 'd', 'x', :sha, 1, '[]', '[]', 't')",
            "INSERT INTO analysis_plans (id, project_id, dataset_id, spec_json, plan_sha256, environment_sha256, created_by) "
            "VALUES (:plan, :project, :dataset, '{}', :sha, :sha, 't')",
            "INSERT INTO analysis_runs (id, project_id, analysis_plan_id, dataset_id, plan_sha256, dataset_sha256, script_sha256, "
            "environment_sha256, image, created_by) VALUES (:run, :project, :plan, :dataset, :sha, :sha, :sha, :sha, 'i', 't')",
            "INSERT INTO uploaded_documents (id, project_id, filename, media_type, sha256, size, storage_key, uploaded_by) "
            "VALUES (:document, :project, 'p.pdf', 'application/pdf', :sha, 1, 'k', 't')",
        ):
            db.execute(sa.text(statement), ids)
        db.execute(figure, {**ids, "run": None})
    for wrong in ({"run": None, "document": None}, {}):
        with pytest.raises(sa.exc.IntegrityError, match="ck_figures_one_origin"), engine.begin() as db:
            db.execute(figure, {**ids, **wrong})

    with engine.begin() as db:
        db.execute(figure, {**ids, "document": None})
    with pytest.raises(RuntimeError, match="statistical charts"):
        command.downgrade(config, "20261229_0125")
    with engine.begin() as db:
        db.execute(sa.text("DELETE FROM figures WHERE analysis_run_id IS NOT NULL"))
    command.downgrade(config, "20261229_0125")
    command.upgrade(config, "head")
    command.check(config)
    with engine.connect() as db:
        assert db.scalar(sa.text("SELECT count(*) FROM figures")) == 1
