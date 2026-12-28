"""What an AI step's prompt is made of, so `app/ai_controls.py` can route it (X.288, Q4).

Every caller must say which kind of text it sends. Text that contains participant data, or that nobody has classified,
may go only to the local model. This module only answers the question; the gateway enforces the answer.
"""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app import research_types
from app.models import DatasetVersion, Project, QualExcerpt, UploadedDocument


class DataClass(enum.Enum):
    literature = "literature"  # published records and their PDFs, criteria, search terms, fixed choices
    project_text = "project_text"  # anything people write in the project: notes, sections, chat, questions, ideas
    uploaded_document = "uploaded_document"  # a file a person uploaded, and whatever was derived from it


@dataclass(frozen=True)
class AiInputs:
    data: DataClass
    items: tuple[tuple[str, uuid.UUID], ...] = ()  # (kind, id) of items whose "never for this item" lock stops the call
    upload_id: uuid.UUID | None = None

    @classmethod
    def literature(cls, *items: tuple[str, uuid.UUID]) -> AiInputs:
        return cls(DataClass.literature, items)

    @classmethod
    def project_text(cls, *items: tuple[str, uuid.UUID]) -> AiInputs:
        return cls(DataClass.project_text, items)

    @classmethod
    def upload(cls, upload_id: uuid.UUID) -> AiInputs:
        return cls(DataClass.uploaded_document, upload_id=upload_id)


def holds_participant_data(db: Session, project: Project) -> bool:
    """Whether participant data has entered the project: a coded excerpt, an uploaded document nobody declared free of
    it, or a dataset in a study with human participants."""
    uploads = exists().where(
        UploadedDocument.project_id == project.id, UploadedDocument.contains_participant_data.is_not(False)
    )
    if db.scalar(select(exists().where(QualExcerpt.project_id == project.id) | uploads)):
        return True
    return research_types.human_participants(project) and bool(
        db.scalar(select(exists().where(DatasetVersion.project_id == project.id)))
    )


def participant_reason(db: Session, project: Project, inputs: AiInputs) -> str | None:
    """Why this input must be treated as participant data, or None when it need not be."""
    if inputs.data is DataClass.literature:
        return None
    if inputs.data is DataClass.project_text:
        return "This project holds participant data." if holds_participant_data(db, project) else None
    declared = db.scalar(
        select(UploadedDocument.contains_participant_data).where(
            UploadedDocument.id == inputs.upload_id, UploadedDocument.project_id == project.id
        )
    )
    if declared is False:
        return None
    return (
        "This document contains participant data." if declared
        else "Nobody has said yet whether this document contains participant data."
    )
