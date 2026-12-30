"""Web readiness and worker startup agree on schema compatibility (X.284)."""

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app import database, main, migration_status, worker, worker_healthcheck
from app.migration_status import script_directory
from app.models import Task, TaskStatus
from app.task_handlers import REMINDER_DISPATCH
from app.task_queue import enqueue_task
from tests.api_helpers import insert_project


@pytest.fixture
def scratch_engine(scratch_database_url):
    engine = create_engine(scratch_database_url)
    try:
        yield engine
    finally:
        engine.dispose()


def _use_database(monkeypatch, engine, *, auto_create_schema=False):
    monkeypatch.setattr(main.settings, "auto_create_schema", auto_create_schema)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(worker, "engine", engine)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(worker_healthcheck, "worker_process_alive", lambda: True)


@pytest.mark.parametrize(
    ("schema", "auto_create_schema", "reason"),
    [
        ("empty", False, "no applied Alembic revision"),
        ("empty", True, "missing application tables"),
        ("no_revision", False, "no applied Alembic revision"),
        ("behind", False, "1 migration(s) behind"),
        ("unknown", False, "revision does not match"),
        ("multiple", False, "multiple Alembic revisions"),
        ("stamp_only", False, "missing application tables"),
    ],
)
def test_incompatible_schemas_refuse_readiness_and_worker_startup(
    monkeypatch, scratch_engine, schema, auto_create_schema, reason, caplog,
):
    if schema != "empty":
        script = script_directory()
        head = script.get_current_head()
        behind = script.get_revision(head).down_revision
        rows = {
            "no_revision": [],
            "behind": [behind],
            "unknown": ["not_a_real_revision"],
            "multiple": [head, behind],
            "stamp_only": [head],
        }[schema]
        with scratch_engine.begin() as connection:
            connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            for revision in rows:
                connection.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": revision})

    _use_database(monkeypatch, scratch_engine, auto_create_schema=auto_create_schema)
    monkeypatch.setattr(worker, "run_forever", lambda _: pytest.fail("incompatible worker started polling"))

    client = TestClient(main.app)
    assert client.get("/health").status_code == 200
    response = client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["database"] == "available"
    assert reason in body["database_migration"]["message"]
    if schema == "behind":
        assert body["database_migration"]["behind"] == 1
        assert "alembic upgrade head" in body["database_migration"]["message"]
    assert worker.main() == 1
    assert "Worker startup refused:" in caplog.text and reason in caplog.text
    assert worker_healthcheck.main() == 1


@pytest.mark.parametrize(
    ("applied", "pending"),
    [
        ("20261216_0115", 3),  # 20261208_0114, 20261208_0115 and the merge
        ("20261208_0115", 4),  # 20261216_0113 to 20261216_0115 and the merge
    ],
)
def test_behind_counts_the_other_branch_of_a_merged_history(monkeypatch, scratch_engine, applied, pending):
    # Pin the head to the merge so later migrations do not change the expected counts.
    script = script_directory()
    monkeypatch.setattr(script, "get_current_head", lambda: "20261223_0116")
    monkeypatch.setattr(migration_status, "script_directory", lambda: script)
    with scratch_engine.begin() as connection:
        connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
        connection.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": applied})

    issue = migration_status.database_migration_status(scratch_engine)

    assert issue["behind"] == pending
    assert f"{pending} migration(s) behind" in issue["message"]


@pytest.mark.real_db  # /ready queries the app engine directly
def test_metadata_schema_is_ready_only_in_auto_create_mode(monkeypatch):
    client = TestClient(main.app)
    assert client.get("/ready").json() == {"status": "ready", "database": "available"}

    monkeypatch.setattr(main.settings, "auto_create_schema", False)
    response = client.get("/ready")
    assert response.status_code == 503
    assert "no applied Alembic revision" in response.json()["database_migration"]["message"]


@pytest.mark.real_db  # the worker's reaper and heartbeat use separate connections
def test_migrated_schema_is_ready_and_worker_completes_a_task(monkeypatch, migrator):
    config, engine = migrator
    command.upgrade(config, "head")
    _use_database(monkeypatch, engine)
    monkeypatch.setitem(database.SessionLocal.kw, "bind", engine)
    project_id = insert_project("Readiness smoke")
    with database.SessionLocal() as db:
        task_id = enqueue_task(db, project_id, REMINDER_DISPATCH).id
        db.commit()

    response = TestClient(main.app).get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "available"}
    assert worker_healthcheck.main() == 0

    # Run one real claim/handler pass and request shutdown rather than polling the queue indefinitely.
    stop = None
    run_one_task = worker.run_one_task

    def capture_shutdown_event(event):
        nonlocal stop
        stop = event

    def run_once():
        try:
            return run_one_task()
        finally:
            stop.set()

    monkeypatch.setattr(worker, "_install_shutdown_handlers", capture_shutdown_event)
    monkeypatch.setattr(worker, "run_one_task", run_once)
    assert worker.main() == 0

    with database.SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == TaskStatus.completed
        assert task.attempts == 1


@pytest.mark.real_db  # /ready and the worker query the app engine
@pytest.mark.parametrize(
    ("damage", "named"),
    [
        ("ALTER TABLE users DROP COLUMN session_epoch", "users.session_epoch"),
        ("ALTER TABLE external_identities DROP CONSTRAINT uq_provider_subject", "unique constraint on external_identities (provider, subject)"),
        ("ALTER TABLE tasks DROP CONSTRAINT ck_tasks_blocked_names_gate", "check constraint on tasks (ck_tasks_blocked_names_gate)"),
    ],
    ids=["missing column", "missing unique constraint", "missing check constraint"],
)
def test_a_database_stamped_at_head_but_missing_part_of_the_schema_is_refused(monkeypatch, migrator, caplog, damage, named):
    config, engine = migrator
    command.upgrade(config, "head")
    _use_database(monkeypatch, engine)
    monkeypatch.setattr(worker, "run_forever", lambda _: pytest.fail("incompatible worker started polling"))
    client = TestClient(main.app)
    assert client.get("/ready").status_code == 200

    with engine.begin() as connection:
        connection.execute(text(damage))

    response = client.get("/ready")
    assert response.status_code == 503
    assert named in response.json()["database_migration"]["message"]
    assert worker.main() == 1
    assert named in caplog.text
    assert worker_healthcheck.main() == 1


@pytest.mark.real_db  # /ready and the worker query the app engine
def test_an_older_release_stays_ready_when_the_database_has_moved_ahead(monkeypatch, caplog):
    """A release job migrates while this release still serves, and a rollback keeps the newer schema."""
    with database.engine.begin() as connection:
        connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
        connection.execute(text("INSERT INTO alembic_version VALUES ('29990101_9999')"))
    try:
        monkeypatch.setattr(main.settings, "auto_create_schema", False)
        monkeypatch.setattr(worker_healthcheck, "worker_process_alive", lambda: True)
        started = []
        monkeypatch.setattr(worker, "run_forever", lambda _: started.append(True))
        monkeypatch.setattr(worker, "_install_shutdown_handlers", lambda _: None)

        response = TestClient(main.app).get("/ready")

        assert response.status_code == 200
        assert worker.main() == 0 and started == [True]
        assert worker_healthcheck.main() == 0
        assert "29990101_9999" in caplog.text
    finally:
        with database.engine.begin() as connection:
            connection.execute(text("DROP TABLE alembic_version"))
