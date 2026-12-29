"""A real backup and restore of the migrated database and its stored files, and every kind of damage noticed (X.301.3)."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command

from app import main, restore_check
from app.config import get_settings
from app.database import SessionLocal, build_engine, engine as app_engine
from app.object_storage import ObjectStorageError
from tests.api_helpers import create_project, create_source, sign_in
from tests.test_fulltext import make_pdf

pytestmark = [pytest.mark.real_db, pytest.mark.slow]


def _pg_tool(name):
    """pg_dump and pg_restore from PATH, or the newest PostgreSQL installed on Windows."""
    installed = sorted(
        Path(r"C:\Program Files\PostgreSQL").glob(f"*/bin/{name}.exe"),
        key=lambda path: int(re.sub(r"\D", "", path.parts[-3]) or 0),
    )
    found = shutil.which(name) or (str(installed[-1]) if installed else None)
    if found is None:
        message = f"{name} not found; install the PostgreSQL client tools"
        pytest.fail(message) if os.environ.get("CI") else pytest.skip(message)
    return found


def _use(monkeypatch, engine, objects):
    """Point the application at one installation, as its environment variables would."""
    SessionLocal.configure(bind=engine)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(get_settings(), "object_storage_root", str(objects))


@pytest.fixture
def original(migrator, monkeypatch, tmp_path):
    """The application on a migrated database, holding one stored file of every kind."""
    config, engine = migrator
    command.upgrade(config, "head")
    monkeypatch.setattr("app.config.get_settings", get_settings)  # the migration fixture replaced it for env.py
    monkeypatch.setattr(get_settings(), "research_figures_enabled", True)
    _use(monkeypatch, engine, tmp_path / "objects")
    client = sign_in("restore@example.com")
    project = create_project(client, "Restore")
    source = create_source(client, project, "Paper")
    for url, content, media_type in (
        (f"/api/projects/{project}/sources/{source}/fulltext/upload", make_pdf([["The paper."]]), "application/pdf"),
        (f"/api/projects/{project}/uploaded-documents/upload?filename=own.pdf", make_pdf([["My draft."]]), "application/pdf"),
        ("/api/notes/photo?client_id=photo-1", b"\x89PNG\r\n\x1a\nimage-bytes", "image/png"),
    ):
        response = client.post(url, content=content, headers={"content-type": media_type})
        assert response.status_code == 201, response.text
    with engine.begin() as connection:
        connection.execute(sa.text("SELECT setval('task_event_seq', 41)"))
    yield engine
    SessionLocal.configure(bind=app_engine)


@pytest.fixture
def restored_engine(original):
    from tests.conftest import _BASE_URL, _RUN_UID, _WORKER, _database_name, _drop_database, _recreate_database

    name = _database_name(_BASE_URL.database, "restored", _RUN_UID, _WORKER)
    _recreate_database(name)
    engine = build_engine(_BASE_URL.set(database=name))
    yield engine
    engine.dispose()
    _drop_database(name)


def _url(engine):
    return engine.url.set(drivername="postgresql").render_as_string(hide_password=False)


def _verify(tmp_path, name):
    status = restore_check.main([
        "verify", "--manifest", str(tmp_path / "manifest.json"), "--operator", "tester", "--backup", "backup-1",
        "--output", str(tmp_path / name),
    ])
    return status, json.loads((tmp_path / name).read_text(encoding="utf-8"))


def test_a_restored_copy_matches_until_anything_in_it_is_damaged(original, restored_engine, monkeypatch, tmp_path):
    manifest_path = tmp_path / "manifest.json"
    assert restore_check.main(["capture", "--output", str(manifest_path)]) == 0
    dump = tmp_path / "backup.dump"
    subprocess.run([_pg_tool("pg_dump"), "-Fc", "-f", str(dump), _url(original)], check=True)
    subprocess.run(
        [_pg_tool("pg_restore"), "--exit-on-error", "--no-owner", "--no-privileges", "-d", _url(restored_engine), str(dump)],
        check=True,
    )
    copy = tmp_path / "restored-objects"
    shutil.copytree(tmp_path / "objects", copy)
    _use(monkeypatch, restored_engine, copy)

    status, report = _verify(tmp_path, "report.json")

    assert (status, report["status"], report["problems"]) == (0, "passed", [])
    assert (report["operator"], report["backup"], report["files"]) == ("tester", "backup-1", 3)
    assert report["rows"] > 0 and len(report["revisions"]) == 1
    text = manifest_path.read_text(encoding="utf-8") + json.dumps(report)
    assert "restore@example.com" not in text and "own.pdf" not in text  # no row contents in the evidence

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    lost, changed, _ = sorted(manifest["store"]["objects"])
    (copy / lost).unlink()
    (copy / changed).write_bytes(b"other bytes")
    with restored_engine.begin() as connection:
        guard = connection.scalar(sa.text(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = 'audit_events'::regclass AND NOT tgisinternal ORDER BY 1 LIMIT 1"
        ))
        connection.exec_driver_sql(f'ALTER TABLE audit_events DISABLE TRIGGER "{guard}"')
        connection.exec_driver_sql("UPDATE projects SET title = 'Altered'")
        connection.exec_driver_sql("DELETE FROM note_attachments")
        connection.exec_driver_sql("DROP INDEX ix_stored_file_deletions_due")
        connection.exec_driver_sql("SELECT setval('task_event_seq', 40)")

    status, report = _verify(tmp_path, "damaged.json")

    assert (status, report["status"]) == (1, "failed")
    triggers = [p for p in report["problems"] if f"trigger audit_events.{guard} " in p]
    assert len(triggers) == 2 and "enabled O" in triggers[0] and "enabled D" in triggers[1]
    assert [p for p in report["problems"] if p not in triggers] == [
        "TABLE note_attachments: 0 row(s), the original has 1",
        "TABLE projects: same number of rows, different contents",
        "SEQUENCE task_event_seq: at 40, behind the original's 41",
        "SCHEMA missing: index stored_file_deletions.ix_stored_file_deletions_due",
        f"FILE {lost}: missing",
        f"FILE {changed}: different contents",
    ]


def test_a_check_that_would_prove_nothing_is_refused(original, restored_engine, monkeypatch, tmp_path, capsys):
    manifest = tmp_path / "manifest.json"
    objects = tmp_path / "objects"
    assert restore_check.main(["capture", "--output", str(manifest)]) == 0

    def refused(*args):
        with pytest.raises(SystemExit) as exit_info:
            restore_check.main([*args, "--output", str(tmp_path / "report.json")])
        assert exit_info.value.code == 2 and not (tmp_path / "report.json").exists()
        return capsys.readouterr().err

    verify = ("verify", "--manifest", str(manifest), "--operator", "tester", "--backup", "backup-1")
    assert "original's storage" in refused(*verify)
    (tmp_path / "copy").mkdir()
    _use(monkeypatch, original, tmp_path / "copy")
    assert "original database" in refused(*verify)
    _use(monkeypatch, restored_engine, objects)
    assert "original's storage" in refused(*verify)  # a restored database that still uses the original's files
    broken = tmp_path / "broken.json"
    broken.write_text('{"kind": "restore-report"}', encoding="utf-8")
    assert "not written by this version" in refused("verify", "--manifest", str(broken), *verify[3:])

    _use(monkeypatch, original, objects)
    before = manifest.read_bytes()
    with pytest.raises(SystemExit):
        restore_check.main(["capture", "--output", str(manifest)])
    assert manifest.read_bytes() == before

    def down(self, key):
        raise ObjectStorageError("S3 GET failed: 503")

    with monkeypatch.context() as patch:
        patch.setattr("app.object_storage.LocalDiskStore.get", down)
        assert "503" in refused("capture")  # an outage is not a missing file
    capsys.readouterr()

    key = min(json.loads(before)["store"]["objects"])
    (objects / key).unlink()
    assert restore_check.main(["capture", "--output", str(tmp_path / "second.json")]) == 1
    assert f"MISSING FILE {key}" in capsys.readouterr().out and not (tmp_path / "second.json").exists()

    _use(monkeypatch, restored_engine, objects)  # an empty database: nothing would be compared
    with pytest.raises(SystemExit) as exit_info:
        restore_check.main(["capture", "--output", str(tmp_path / "empty.json")])
    assert exit_info.value.code == 2
