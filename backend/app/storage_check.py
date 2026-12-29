"""Compare the database with object storage from the deployment shell (X.300.1). Changes no record and no research file.

Lists references whose stored file is missing and deletions that have failed at least once. Exit status: 0 nothing
found, 1 something to repair, 2 the check could not be completed.
"""

import argparse
import uuid
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.database import SessionLocal
from app.models import NoteAttachment, Source, StoredFileDeletion, UploadedDocument
from app.object_storage import InvalidObjectKey, ObjectConflict, ObjectStorageError, ObjectStore, get_object_store


class Reference(NamedTuple):
    kind: str
    row_id: uuid.UUID
    key: str


# Every column that names a stored file. A withdrawn uploaded document keeps its bytes, so it counts too.
_COLUMNS = (
    ("source", Source.id, Source.fulltext_path),
    ("note_attachment", NoteAttachment.id, NoteAttachment.path),
    ("uploaded_document", UploadedDocument.id, UploadedDocument.storage_key),
)


def references() -> list[Reference]:
    with SessionLocal() as db:
        return [
            Reference(kind, row_id, key)
            for kind, id_column, key_column in _COLUMNS
            for row_id, key in db.execute(select(id_column, key_column).where(key_column.is_not(None)).order_by(id_column))
        ]


def _is_missing(store: ObjectStore, key: str) -> bool:
    try:
        return not store.exists(key)
    except InvalidObjectKey:
        return True


def missing_files(store: ObjectStore) -> list[Reference]:
    """References whose file is not in the store. No transaction is open while the store is asked."""
    missing = [reference for reference in references() if _is_missing(store, reference.key)]
    if not missing:
        return []
    # A withdrawal during the check drops the reference before the file, so only what is still referenced counts.
    current = set(references())
    return [reference for reference in missing if reference in current]


def failed_deletions() -> list[StoredFileDeletion]:
    with SessionLocal() as db:
        return list(db.scalars(
            select(StoredFileDeletion)
            .where(StoredFileDeletion.deleted_at.is_(None), StoredFileDeletion.attempts > 0)
            .order_by(StoredFileDeletion.created_at)
        ))


def store_is_write_once(store: ObjectStore) -> bool:
    """Write two different test files under one new key: the second must be refused. Both are removed again."""
    key = f"storage-check/{uuid.uuid4()}.txt"
    store.put(key, b"first")
    try:
        store.put(key, b"second")
    except ObjectConflict:
        return True
    else:
        return False
    finally:
        store.delete(key)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test-write-once", action="store_true",
                        help="also write and remove a small test file, to prove the store refuses to replace a file")
    args = parser.parse_args(argv)
    try:
        store = get_object_store(get_settings())
        write_once = store_is_write_once(store) if args.test_write_once else True
        missing, failed = missing_files(store), failed_deletions()
    except SQLAlchemyError:
        parser.exit(2, "Database operation failed. Check the deployment database and permissions.\n")
    except (ObjectStorageError, OSError) as exc:
        parser.exit(2, f"Object storage could not be checked: {exc}\n")
    if not write_once:
        print("NOT WRITE-ONCE: the store replaced an existing file. Do not use it for research files.")
    for reference in missing:
        print(f"MISSING {reference.kind} {reference.row_id} {reference.key}")
    for row in failed:
        print(f"DELETION FAILING {row.id} {row.reason} attempts={row.attempts} {row.storage_key}")
    print(f"{len(missing)} missing file(s), {len(failed)} failing deletion(s)")
    return 0 if write_once and not missing and not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
