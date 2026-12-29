"""Keep database references and stored files consistent when either side fails (X.300.1).

Storing: the bytes go first, under a key no other upload uses, and the reference is saved afterwards. A failure in
between leaves an unreferenced file, never a reference without its file.

Deleting: the reference is dropped and the deletion queued in one transaction; the bytes go only after that commit.
The request tries at once and the worker retries whatever is left, so a failure at any point is picked up again.
`python -m app.storage_check` lists references whose file is missing and deletions that keep failing.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Project, Source, StoredFileDeletion, utcnow
from app.object_storage import ObjectStorageError, ObjectStore, StoredObject, fulltext_key, get_object_store

logger = logging.getLogger(__name__)

DELETIONS_PER_PASS = 100
MAX_RETRY_MINUTES = 60


class FullTextAlreadyStored(Exception):
    """The source got a stored PDF, or was merged away, while this one was being stored."""


def store_fulltext(db: Session, store: ObjectStore, project_id: uuid.UUID, source: Source, data: bytes) -> StoredObject:
    """Store `data` and make it the source's full text. The caller sets `fulltext_access`, audits and commits.

    The project and source rows stay locked until that commit. If someone else stored a file first, theirs is kept,
    this transaction is rolled back and `FullTextAlreadyStored` is raised.
    """
    stored = store.put(fulltext_key(project_id, source.id, "pdf"), data)
    # Project before source: the order withdrawal and the fetch tasks take them in.
    db.execute(select(Project.id).where(Project.id == project_id).with_for_update(key_share=True))
    current = db.execute(
        select(Source.fulltext_path, Source.merged_into).where(Source.id == source.id).with_for_update()
    ).one_or_none()
    if current is None or current.fulltext_path or current.merged_into:
        db.rollback()
        try:
            store.delete(stored.key)
        except (ObjectStorageError, OSError) as exc:
            logger.warning("Could not delete an unused full-text file (%s)", type(exc).__name__)
        raise FullTextAlreadyStored("Full text was stored for this source meanwhile, or it was merged; it was not replaced")
    source.fulltext_path = stored.key
    return stored


def queue_deletion(db: Session, key: str, reason: str) -> uuid.UUID:
    """Record that the file under `key` must go. Call it in the transaction that drops the last reference to it, and
    pass the id to `delete_queued` after the commit."""
    row = StoredFileDeletion(id=uuid.uuid4(), storage_key=key, reason=reason, next_attempt_at=utcnow())
    db.add(row)
    return row.id


def delete_queued(db: Session, ids: Sequence[uuid.UUID] | None = None) -> int:
    """Delete the files of these queued deletions, or of every one that is due. Returns how many were deleted.

    Commits per file. Deleting twice is harmless, because a key is never used again, so no lock is held during the
    storage call. The first failure ends the pass: the store is probably down, and the rest stay due.
    """
    query = select(StoredFileDeletion).where(StoredFileDeletion.deleted_at.is_(None))
    if ids is None:
        query = query.where(StoredFileDeletion.next_attempt_at <= utcnow())
    else:
        query = query.where(StoredFileDeletion.id.in_(ids))
    rows = db.scalars(query.order_by(StoredFileDeletion.next_attempt_at).limit(DELETIONS_PER_PASS)).all()
    deleted = 0
    for row in rows:
        row.attempts += 1
        try:
            get_object_store(get_settings()).delete(row.storage_key)
        except (ObjectStorageError, OSError) as exc:
            row.next_attempt_at = utcnow() + timedelta(minutes=min(2 ** min(row.attempts, 10), MAX_RETRY_MINUTES))
            db.commit()
            logger.warning("Could not delete stored file for deletion %s (attempt %s, %s); the worker will retry",
                           row.id, row.attempts, type(exc).__name__)
            break
        row.deleted_at = utcnow()
        db.commit()
        deleted += 1
    return deleted
