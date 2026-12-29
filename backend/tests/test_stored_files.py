"""References and stored files stay consistent when storage or the database fails (X.300.1)."""

import threading
import uuid
from datetime import timedelta

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app import erasure, project_lifecycle, storage_check, worker
from app.config import get_settings
from app.database import SessionLocal
from app.models import Note, NoteAttachment, NoteKind, NoteStatus, Project, Source, StoredFileDeletion, UploadedDocument, User, utcnow
from app.object_storage import LocalDiskStore, ObjectStorageError, fulltext_key, get_object_store
from app.routers import sources as sources_router
from tests.api_helpers import create_project, create_source, sign_in, sign_in_user
from tests.test_fulltext import make_pdf

FIRST = make_pdf([["The first version of the paper."]])
SECOND = make_pdf([["The corrected version of the paper."]])


@pytest.fixture(autouse=True)
def _scratch_object_store(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "object_storage_root", str(tmp_path / "objects"))


@pytest.fixture
def broken_delete(monkeypatch):
    """Call it with an exception to make every delete fail, or with None to repair the store."""
    real = LocalDiskStore.delete

    def set_error(error):
        def delete(self, key):
            if error is not None:
                raise error
            real(self, key)

        monkeypatch.setattr(LocalDiskStore, "delete", delete)

    return set_error


class Paper:
    def __init__(self, email):
        self.client = sign_in(email)
        self.project_id = create_project(self.client, "Stored files")
        self.source_id = create_source(self.client, self.project_id, "Paper")
        self.url = f"/api/projects/{self.project_id}/sources/{self.source_id}/fulltext"

    def upload(self, pdf=FIRST, client=None):
        return (client or self.client).post(f"{self.url}/upload", content=pdf, headers={"content-type": "application/pdf"})

    def stored_key(self):
        with SessionLocal() as db:
            return db.get(Source, uuid.UUID(self.source_id)).fulltext_path


def _store():
    return get_object_store(get_settings())


def _deletions():
    with SessionLocal() as db:
        return list(db.scalars(select(StoredFileDeletion)))


def _make_due():
    with SessionLocal() as db:
        for row in db.scalars(select(StoredFileDeletion)):
            row.next_attempt_at = utcnow() - timedelta(seconds=1)
        db.commit()


def _fail_db(*args, **kwargs):
    raise OperationalError("UPDATE", {}, Exception("connection lost"))


@pytest.mark.parametrize("error", [ObjectStorageError("S3 DELETE failed: 503"), PermissionError("file in use")])
def test_a_withdrawal_stands_when_storage_is_down_and_the_worker_deletes_the_file_later(broken_delete, capsys, error):
    paper = Paper("sf-storage-down@example.com")
    assert paper.upload().status_code == 201
    key = paper.stored_key()
    broken_delete(error)

    response = paper.client.post(f"{paper.url}/withdraw")

    assert response.status_code == 200, response.text
    assert response.json()["fulltext_path"] is None and response.json()["fulltext_access"]["status"] == "withdrawn"
    assert paper.client.get(paper.url).status_code == 404
    [row] = _deletions()
    assert (row.storage_key, row.reason, row.attempts, row.deleted_at) == (key, "fulltext_withdrawn", 1, None)
    assert storage_check.main([]) == 1 and f"DELETION FAILING {row.id}" in capsys.readouterr().out

    broken_delete(None)
    assert worker.sweep_stored_file_deletions() == 0  # waits before trying again
    _make_due()
    assert worker.sweep_stored_file_deletions() == 1
    assert not _store().exists(key)
    assert _deletions()[0].deleted_at is not None
    assert worker.sweep_stored_file_deletions() == 0
    assert storage_check.main([]) == 0


@pytest.mark.real_db  # rollback mode commits a request that fails before its first flush
def test_a_database_failure_during_withdrawal_keeps_the_reference_and_the_file(monkeypatch):
    paper = Paper("sf-db-down@example.com")
    assert paper.upload().status_code == 201
    monkeypatch.setattr(sources_router, "lapse_reviews", _fail_db)

    with pytest.raises(OperationalError):
        paper.client.post(f"{paper.url}/withdraw")

    assert _store().exists(paper.stored_key())
    assert paper.client.get(paper.url).status_code == 200
    assert _deletions() == []


def test_a_late_delete_does_not_remove_the_same_file_uploaded_again(broken_delete):
    paper = Paper("sf-late-delete@example.com")
    assert paper.upload().status_code == 201
    broken_delete(ObjectStorageError("down"))
    assert paper.client.post(f"{paper.url}/withdraw").status_code == 200
    broken_delete(None)

    assert paper.upload().status_code == 201
    _make_due()
    assert worker.sweep_stored_file_deletions() == 1

    assert paper.client.get(paper.url).status_code == 200


@pytest.mark.real_db
def test_a_failed_save_after_storing_does_not_block_uploading_a_corrected_file(monkeypatch):
    paper = Paper("sf-save-fails@example.com")
    with monkeypatch.context() as patch:
        patch.setattr(sources_router.audit, "record", _fail_db)
        with pytest.raises(OperationalError):
            paper.upload(FIRST)
    assert paper.stored_key() is None

    assert paper.upload(SECOND).status_code == 201
    assert _store().get(paper.stored_key()) == SECOND


@pytest.mark.real_db  # two requests with their own connections must wait for each other
def test_of_two_uploads_at_once_one_is_kept_and_the_other_is_refused(monkeypatch):
    paper = Paper("sf-race@example.com")
    both_stored = threading.Barrier(2, timeout=20)
    real_put = LocalDiskStore.put

    def put(self, key, data):
        stored = real_put(self, key, data)
        both_stored.wait()
        return stored

    monkeypatch.setattr(LocalDiskStore, "put", put)
    results = {}

    def upload(pdf):
        client = sign_in("sf-race@example.com")
        results[pdf] = paper.upload(pdf, client)

    threads = [threading.Thread(target=upload, args=(pdf,)) for pdf in (FIRST, SECOND)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert sorted(response.status_code for response in results.values()) == [201, 409]
    [winner] = [pdf for pdf, response in results.items() if response.status_code == 201]
    assert _store().get(paper.stored_key()) == winner
    assert [path.name for path in _store().root.rglob("*.pdf")] == [paper.stored_key().rsplit("/", 1)[1]]  # the other is gone


def _project_with_files(email):
    """An owner and a project without history (so it can be deleted) that has one stored file of each kind."""
    client, user_id = sign_in_user(email)
    store = _store()
    with SessionLocal() as db:
        project = Project(owner_id=uuid.UUID(user_id), title="Files")
        db.add(project)
        db.flush()
        source = Source(project_id=project.id, title="Paper")
        note = Note(owner_id=uuid.UUID(user_id), project_id=project.id, client_id="sf", kind=NoteKind.photo, body="",
                    status=NoteStatus.filed, captured_at=utcnow())
        db.add_all([source, note])
        db.flush()
        source.fulltext_path = store.put(fulltext_key(project.id, source.id, "pdf"), FIRST).key
        photo = store.put(f"notes/{user_id}/{note.id}/photo.png", b"png").key
        document = store.put(f"projects/{project.id}/uploaded-documents/{uuid.uuid4()}/original.pdf", SECOND).key
        db.add(NoteAttachment(note_id=note.id, path=photo, media_type="image/png", size=3, sha256="0" * 64))
        db.add(UploadedDocument(project_id=project.id, filename="d.pdf", media_type="application/pdf", sha256="0" * 64,
                                size=len(SECOND), storage_key=document, uploaded_by=f"user:{user_id}"))
        db.commit()
        return client, project.id, {source.fulltext_path, photo, document}


def test_deleting_a_project_while_storage_is_down_leaves_its_files_to_the_worker(broken_delete):
    client, project_id, keys = _project_with_files("sf-project@example.com")
    broken_delete(ObjectStorageError("down"))

    assert client.delete(f"/api/projects/{project_id}").status_code == 204

    with SessionLocal() as db:
        assert db.get(Project, project_id) is None
    assert {row.storage_key for row in _deletions()} == keys
    broken_delete(None)
    _make_due()
    assert worker.sweep_stored_file_deletions() == 3
    assert not any(_store().exists(key) for key in keys)


@pytest.mark.real_db
def test_a_database_failure_while_deleting_a_project_keeps_every_file(monkeypatch):
    client, project_id, keys = _project_with_files("sf-project-db@example.com")
    monkeypatch.setattr(project_lifecycle, "_delete_indirect_children", _fail_db)

    with pytest.raises(OperationalError):
        client.delete(f"/api/projects/{project_id}")

    assert all(_store().exists(key) for key in keys)
    with SessionLocal() as db:
        assert db.get(Project, project_id) is not None


@pytest.mark.real_db
def test_a_database_failure_during_account_erasure_keeps_the_attachment(monkeypatch):
    client = sign_in("sf-erase@example.com")
    note = client.post("/api/notes/photo?client_id=p1", content=b"png", headers={"content-type": "image/png"})
    assert note.status_code == 201, note.text
    with monkeypatch.context() as patch:
        patch.setattr(erasure.audit, "record", _fail_db)
        with pytest.raises(OperationalError):
            client.post("/api/auth/erase-account", json={"confirm_email": "sf-erase@example.com"})
    with SessionLocal() as db:
        key = db.scalar(select(NoteAttachment.path))
        assert db.scalar(select(User.erased_at).where(User.email == "sf-erase@example.com")) is None
    assert _store().exists(key)

    assert client.post("/api/auth/erase-account", json={"confirm_email": "sf-erase@example.com"}).status_code == 204
    assert not _store().exists(key)


def test_the_storage_check_names_every_reference_whose_file_is_missing(capsys):
    _, _, keys = _project_with_files("sf-check@example.com")
    assert storage_check.main(["--test-write-once"]) == 0
    assert "0 missing file(s)" in capsys.readouterr().out
    for key in keys:
        _store().delete(key)

    assert storage_check.main([]) == 1

    lines = capsys.readouterr().out.splitlines()
    assert {line.split()[-1] for line in lines if line.startswith("MISSING")} == keys
    assert {line.split()[1] for line in lines if line.startswith("MISSING")} == {"source", "note_attachment", "uploaded_document"}


def test_a_source_whose_file_is_missing_can_be_withdrawn_and_uploaded_again():
    paper = Paper("sf-repair@example.com")
    assert paper.upload().status_code == 201
    _store().delete(paper.stored_key())
    assert paper.client.get(paper.url).status_code == 404

    assert paper.client.post(f"{paper.url}/withdraw").status_code == 200
    assert paper.upload().status_code == 201
    assert paper.client.get(paper.url).status_code == 200


def test_the_storage_check_reports_a_store_that_replaces_files_or_cannot_be_reached(monkeypatch, capsys):
    class Overwriting:
        def put(self, key, data): ...
        def delete(self, key): ...

    monkeypatch.setattr(storage_check, "get_object_store", lambda settings: Overwriting())
    assert storage_check.main(["--test-write-once"]) == 1
    assert "NOT WRITE-ONCE" in capsys.readouterr().out

    def unreachable(settings):
        raise ObjectStorageError("S3 HEAD failed: ConnectError")

    monkeypatch.setattr(storage_check, "get_object_store", unreachable)
    with pytest.raises(SystemExit) as stopped:
        storage_check.main([])
    assert stopped.value.code == 2


def test_the_migration_cannot_be_undone_while_files_wait_for_deletion(migrator):
    config, engine = migrator
    command.upgrade(config, "20261229_0125")
    with engine.begin() as db:
        db.execute(sa.text("INSERT INTO stored_file_deletions (id, storage_key, reason, next_attempt_at) VALUES (:id, 'k', 'r', now())"),
                   {"id": uuid.uuid4()})
    with pytest.raises(RuntimeError, match="still has files to delete"):
        command.downgrade(config, "20261228_0124")
    with engine.begin() as db:
        db.execute(sa.text("UPDATE stored_file_deletions SET deleted_at = now()"))
    command.downgrade(config, "20261228_0124")
    command.upgrade(config, "head")
    command.check(config)
