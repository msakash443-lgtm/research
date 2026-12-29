"""The web and worker's database role runs the app but cannot change the schema or the audit guards (X.301.1)."""

import uuid
from types import SimpleNamespace

import psycopg
import pytest
import sqlalchemy as sa
from alembic import command
from psycopg import sql
from sqlalchemy.exc import ProgrammingError

from app import database_roles, main, task_runner
from app.config import get_settings
from app.database import SessionLocal, build_engine
from app.database_roles import RuntimeRoleError, runtime_role_problems
from app.ledger_guard import APPEND_ONLY_TABLES
from app.models import AuditEvent, Project, Task, TaskStatus
from tests.api_helpers import create_project, create_source, sign_in, start_research_run

pytestmark = pytest.mark.real_db

PASSWORD = "runtime-role-test-only"
GUARDED = {*APPEND_ONLY_TABLES, "audit_events", "note_revisions", "ai_suggestion_events", "project_extraction_schemas"}


@pytest.fixture
def runtime_role():
    """A new login role. Set up before, and so dropped after, the scratch database that holds its grants."""
    from tests.conftest import _ADMIN_URL, _conninfo

    name = f"runtime_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(_conninfo(_ADMIN_URL), autocommit=True) as admin:
        if not admin.execute("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user").fetchone()[0]:
            pytest.skip("the TEST_DATABASE_URL role may not create roles; use a throwaway server (docs/TESTING.md)")
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(name), sql.Literal(PASSWORD)))
        yield name
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


@pytest.fixture
def grant(runtime_role, migrator, monkeypatch):
    """Runs `alembic upgrade head` on the migrated scratch database with DATABASE_RUNTIME_ROLE set, as a release does."""
    config, owner = migrator
    command.upgrade(config, "head")  # without the role, so the copy other tests start from holds no grants to it
    owner_url = owner.url.render_as_string(hide_password=False)

    def run(role=runtime_role):
        monkeypatch.setattr(
            "app.config.get_settings", lambda: SimpleNamespace(database_url=owner_url, database_runtime_role=role)
        )
        command.upgrade(config, "head")

    return run


@pytest.fixture
def owner(migrator):
    return migrator[1]


@pytest.fixture
def runtime(runtime_role, grant, owner):
    """An engine signed in as the restricted role."""
    grant()
    engine = build_engine(owner.url.set(username=runtime_role, password=PASSWORD))
    yield engine
    engine.dispose()


@pytest.fixture
def app_as_runtime(runtime, monkeypatch, tmp_path):
    """The whole application on the migrated database, connected as the restricted role."""
    from app.database import engine

    monkeypatch.setattr("app.config.get_settings", get_settings)  # the migration fixtures replaced it for env.py
    monkeypatch.setattr(main, "engine", runtime)
    monkeypatch.setattr(get_settings(), "object_storage_root", str(tmp_path / "objects"))
    SessionLocal.configure(bind=runtime)
    yield runtime
    SessionLocal.configure(bind=engine)


def test_the_app_and_worker_run_normal_workflows_as_the_runtime_role(app_as_runtime, fake_llm, monkeypatch):
    monkeypatch.setattr(get_settings(), "run_research_inline", False)
    client = sign_in("runtime-role@example.com")
    assert client.get("/ready").status_code == 200

    project = create_project(client, "Restricted role")
    source = create_source(client, project, evidence_excerpt="Output rose by four percent.")
    assert client.post(f"/api/projects/{project}/sources/{source}/verify").status_code == 200

    start_research_run(client, project)
    assert task_runner.run_one_task() is True  # ends the task, which takes a number from the event sequence
    [run] = client.get(f"/api/projects/{project}/research-runs").json()
    assert run["status"] == "completed", run

    # After the run: a project that holds a dataset sends nothing to the standard model.
    dataset = client.post(f"/api/projects/{project}/datasets", json={"name": "d.csv", "csv_text": "id,score\n1,4\n"})
    assert dataset.status_code == 201, dataset.text
    with SessionLocal() as db:
        assert {task.status for task in db.scalars(sa.select(Task))} == {TaskStatus.completed}
        actions = set(db.scalars(sa.select(AuditEvent.action)))
    assert {"project.created", "dataset.ingested"} <= actions

    with SessionLocal() as db:  # only a project without recorded activity can be deleted, so not one made by the API
        empty = Project(owner_id=uuid.UUID(client.user_id), title="Empty")
        db.add(empty)
        db.commit()
        empty_id = empty.id
    assert client.delete(f"/api/projects/{empty_id}").status_code == 204


FORBIDDEN = [
    "CREATE TABLE extra (id int)",
    "CREATE TEMPORARY TABLE claim_evidence (id int)",
    "CREATE SCHEMA extra",
    "ALTER TABLE projects ADD COLUMN extra int",
    "DROP TABLE audit_events",
    "ALTER TABLE audit_events DISABLE TRIGGER ALL",
    "DROP TRIGGER audit_events_no_update_delete ON audit_events",
    "CREATE OR REPLACE FUNCTION audit_events_append_only() RETURNS trigger AS $$ BEGIN RETURN NULL; END $$ LANGUAGE plpgsql",
    "DROP FUNCTION source_excerpts_immutable() CASCADE",
    "SET session_replication_role = replica",
    "UPDATE audit_events SET actor = 'someone-else'",
    "DELETE FROM audit_events",
    "TRUNCATE audit_events",
    "TRUNCATE projects CASCADE",
    "UPDATE alembic_version SET version_num = 'other'",
    "SELECT setval('task_event_seq', 1)",
]


def test_the_runtime_role_cannot_change_the_schema_or_the_guards(runtime):
    for statement in FORBIDDEN:  # one migrated database for all of them: building it is the slow part
        with runtime.connect() as connection, pytest.raises(ProgrammingError) as refused:
            connection.exec_driver_sql(statement)
        assert refused.value.orig.sqlstate == "42501", statement  # insufficient_privilege, so before any trigger ran


def test_every_guarded_table_is_insert_only_for_the_runtime_role(runtime):
    with runtime.connect() as connection:
        for table in GUARDED:
            allowed = connection.execute(sa.text(
                "SELECT has_table_privilege(:t, 'SELECT'), has_table_privilege(:t, 'INSERT'),"
                " has_any_column_privilege(:t, 'UPDATE'), has_table_privilege(:t, 'DELETE')"
            ), {"t": table}).one()
            assert tuple(allowed) == (True, True, False, False), table


def test_a_later_migration_run_grants_new_tables_and_takes_back_extra_privileges(runtime, grant, owner, runtime_role):
    with owner.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE added_later (id int)")
        connection.exec_driver_sql(f'GRANT ALL ON audit_events TO "{runtime_role}"')
        assert runtime_role_problems(connection, runtime_role)

    grant()

    with runtime.begin() as connection:
        connection.exec_driver_sql("INSERT INTO added_later VALUES (1)")
        assert runtime_role_problems(connection, runtime_role) == []


@pytest.mark.parametrize("setup, reason", [
    ('ALTER TABLE projects OWNER TO "{role}"', "owner of, relation projects"),
    ('GRANT "{owner}" TO "{role}"', "can act as the owner of"),
    ('ALTER ROLE "{role}" CREATEROLE', "CREATEROLE"),
    ("GRANT UPDATE (actor) ON audit_events TO PUBLIC", "append-only table audit_events"),
])
def test_migrations_refuse_a_runtime_role_that_keeps_too_much_power(grant, owner, runtime_role, setup, reason):
    with owner.begin() as connection:
        connection.exec_driver_sql(setup.format(role=runtime_role, owner=owner.url.username))

    with pytest.raises(RuntimeRoleError, match=reason):
        grant()

    with owner.connect() as connection:  # refused as a whole: nothing was granted
        granted = connection.scalar(sa.text("SELECT relacl::text FROM pg_class WHERE relname = 'sources'"))
    assert runtime_role not in (granted or "")


def test_migrations_refuse_a_missing_runtime_role_or_the_migration_role_itself(grant, owner):
    with pytest.raises(RuntimeRoleError, match="does not exist"):
        grant("no_such_role")
    with pytest.raises(RuntimeRoleError, match="is not a restricted role"):
        grant(owner.url.username)


def test_the_check_command_tells_a_restricted_role_from_the_owner(runtime, owner, monkeypatch, capsys):
    monkeypatch.setattr("app.database.engine", runtime)
    assert database_roles.main([]) == 0

    monkeypatch.setattr("app.database.engine", owner)
    assert database_roles.main([]) == 1
    assert "PROBLEM" in capsys.readouterr().out
