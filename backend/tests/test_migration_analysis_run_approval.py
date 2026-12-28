"""X.296 upgrade: an existing run is bound to G8 only if it was made under the approval still in force."""

import uuid

import sqlalchemy as sa
from alembic import command

BEFORE, APPROVED, AFTER = "2026-10-01T00:00:00+00:00", "2026-10-02T00:00:00+00:00", "2026-10-03T00:00:00+00:00"
# name -> (G8 status, G8 decided_at, run created_at, bound after the upgrade)
CASES = {
    "after_approval": ("approved", APPROVED, AFTER, True),
    "before_approval": ("approved", APPROVED, BEFORE, False),
    "rejected": ("rejected", APPROVED, AFTER, False),
    "pending": ("pending", None, AFTER, False),
}


def test_upgrade_binds_only_runs_made_after_the_current_approval(migrator):
    config, engine = migrator
    command.upgrade(config, "20261227_0122")
    owner = uuid.uuid4()
    runs = {name: uuid.uuid4() for name in CASES}
    with engine.begin() as db:
        db.execute(sa.text("INSERT INTO users (id, email) VALUES (:id, 'run-approval@example.test')"), {"id": owner})
        for name, (status, decided, created, _) in CASES.items():
            ids = {"project": uuid.uuid4(), "dataset": uuid.uuid4(), "plan": uuid.uuid4(), "run": runs[name], "gate": uuid.uuid4(),
                   "owner": owner, "status": status, "decided": decided, "created": created, "sha": "a" * 64}
            for statement in (
                "INSERT INTO projects (id, owner_id, title) VALUES (:project, :owner, 'Migration')",
                "INSERT INTO gates (id, project_id, code, status, decided_at) "
                "VALUES (:gate, :project, 'G8', CAST(:status AS gate_status), :decided)",
                "INSERT INTO dataset_versions (id, project_id, version_no, kind, name, content, sha256, row_count, column_names, "
                "cleaning_steps, created_by) VALUES (:dataset, :project, 1, 'raw', 'd', 'x', :sha, 1, '[]', '[]', 't')",
                "INSERT INTO analysis_plans (id, project_id, dataset_id, spec_json, plan_sha256, environment_sha256, created_by) "
                "VALUES (:plan, :project, :dataset, '{}', :sha, :sha, 't')",
                "INSERT INTO analysis_runs (id, project_id, analysis_plan_id, dataset_id, plan_sha256, dataset_sha256, script_sha256, "
                "environment_sha256, image, created_by, created_at) "
                "VALUES (:run, :project, :plan, :dataset, :sha, :sha, :sha, :sha, 'i', 't', :created)",
            ):
                db.execute(sa.text(statement), ids)

    command.upgrade(config, "20261227_0123")
    with engine.connect() as db:
        rows = {row.id: row for row in db.execute(sa.text(
            "SELECT r.id, r.g8_approved_at, g.decided_at FROM analysis_runs r JOIN gates g ON g.project_id = r.project_id"
        ))}
    for name, (_, _, _, bound) in CASES.items():
        assert rows[runs[name]].g8_approved_at == (rows[runs[name]].decided_at if bound else None), name

    command.downgrade(config, "20261227_0122")
    command.upgrade(config, "head")
    command.check(config)
