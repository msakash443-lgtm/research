"""X.298.1 upgrade: ended tasks are numbered by finish time and an existing token keeps its starting point."""

import uuid

import sqlalchemy as sa
from alembic import command

DAY = "2026-10-0{}T00:00:00+00:00"


def test_upgrade_numbers_ended_tasks_and_keeps_where_each_token_starts(migrator):
    config, engine = migrator
    command.upgrade(config, "20261227_0123")
    owner, project, token = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    late, early, after_token, queued = (uuid.uuid4() for _ in range(4))
    with engine.begin() as db:
        db.execute(sa.text("INSERT INTO users (id, email) VALUES (:id, 'event-seq@example.test')"), {"id": owner})
        db.execute(sa.text("INSERT INTO projects (id, owner_id, title) VALUES (:p, :o, 'Migration')"), {"p": project, "o": owner})
        for task_id, status, finished in (
            (late, "completed", DAY.format(2)), (early, "failed", DAY.format(1)), (after_token, "completed", DAY.format(4)), (queued, "queued", None),
        ):
            db.execute(
                sa.text("INSERT INTO tasks (id, project_id, type, status, finished_at) VALUES (:id, :p, 't', CAST(:s AS task_status), :f)"),
                {"id": task_id, "p": project, "s": status, "f": finished},
            )
        db.execute(
            sa.text("INSERT INTO n8n_notification_tokens (id, project_id, name, token_hash, created_by, created_at) VALUES (:id, :p, 'n', 'h', 'u', :c)"),
            {"id": token, "p": project, "c": DAY.format(3)},
        )

    command.upgrade(config, "20261228_0124")
    with engine.begin() as db:
        numbers = dict(db.execute(sa.text("SELECT id, event_seq FROM tasks")).all())
        assert numbers == {early: 1, late: 2, after_token: 3, queued: None}
        assert db.scalar(sa.text("SELECT events_after_seq FROM n8n_notification_tokens")) == 2
        assert db.scalar(sa.text("SELECT nextval('task_event_seq')")) == 4

    command.downgrade(config, "20261227_0123")
    command.upgrade(config, "head")
    command.check(config)
