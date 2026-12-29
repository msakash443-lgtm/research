"""Extractions API (plan M3.2, spec 4 Extraction): store and edit what was pulled out of a paper.

Every write is checked against its extraction schema (`check_extraction`: each non-null field carries
a quote and a page or section). Nothing here marks an extraction verified; that is the verification
step's job (M3.4 span check, M3.6 human review), and an extraction someone verified can't be edited.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, fulltext_coverage, project_schemas
from app.ai_item_locks import is_locked, locked_uuids
from app.artifacts import refresh_artifact, register_artifact
from app.ai_controls import require_ai_on
from app.database import get_db
from app.dependencies import APPROVE_ROLES, READ_ROLES, WRITE_ROLES, current_user, project_access
from app.config import get_settings
from app.extraction_schema import SchemaError, check_extraction, schema_version
from app.extraction_spans import check_evidence_spans
from app.extraction_verification import EXTRACTION_KIND, current_rows, schema_for_row, stored_pdf_sha256
from app.document_parser import read_pdf
from app.fulltext import FullText, FullTextError
from app.models import Artifact, Extraction, Gate, GateCode, GateStatus, Project, ProjectStage, Source, Task, TaskStatus, User, utcnow
from app.object_storage import ObjectStorageError, get_object_store
from app.screening import included_sources
from app.task_handlers import AI_EXTRACTION, FULLTEXT_FETCH
from app.task_keys import retry_aware_key
from app.task_queue import enqueue_task

router = APIRouter(prefix="/projects/{project_id}/extractions", tags=["extractions"])

MAX_PAYLOAD_BYTES = 200_000  # fields + evidence of one paper, serialised
LOCKED_MESSAGE = "Gate G4 is approved for this project. Reopen the project at the extraction stage to change an extraction."
PDF_CHANGED_MESSAGE = "The stored PDF is not the one you opened. Reload and check the current PDF."
SHA256_PATTERN = r"^[0-9a-f]{64}$"


def _record_extraction(db: Session, project: Project, row: Extraction, actor: str) -> None:
    """One artifact per extraction: a new one is registered; an edited or verified one is current again (it was redone)."""
    artifact = db.scalar(select(Artifact).where(Artifact.project_id == project.id, Artifact.kind == EXTRACTION_KIND, Artifact.ref_id == str(row.id)))
    if artifact is None:
        register_artifact(db, project.id, EXTRACTION_KIND, str(row.id), ProjectStage.extracted, actor=actor)
    else:
        refresh_artifact(db, artifact)


class ExtractionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: uuid.UUID
    schema_name: str = Field(default="default", max_length=80)  # a built-in name or `project:<name>` (M3.1.2)
    fields: dict[str, Any]
    evidence: dict[str, Any] = Field(default_factory=dict)


class ExtractionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fields: dict[str, Any]
    evidence: dict[str, Any] = Field(default_factory=dict)


class ExtractionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    task_id: uuid.UUID | None
    source_id: uuid.UUID
    schema_version: str
    fields_json: dict
    evidence_spans: dict  # quotes are text from the paper: show them as text only
    confidence_json: dict | None
    agreement_json: dict | None
    verified_by_human: bool
    verified_by: str | None
    verified_at: datetime | None
    verified_pdf_sha256: str | None  # the PDF the last review covered; that review is current only while verified_by_human
    extracted_by: str
    extractor: str
    model_id: str | None
    prompt_version: str | None
    created_at: datetime
    updated_at: datetime


def _locked(db: Session, project: Project) -> bool:
    gate = db.scalar(select(Gate).where(Gate.project_id == project.id, Gate.code == GateCode.G4).with_for_update())
    return gate is not None and gate.status == GateStatus.approved


def _included_or_409(db: Session, project: Project, source: Source) -> None:
    """Require the final, human full-text include decision before evidence enters extraction."""
    if source.id not in {included.id for included in included_sources(db, project)}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only sources included at full text can be extracted.",
        )


def _stored_fulltext(source: Source) -> FullText:
    if not source.fulltext_path:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This source has no stored full-text PDF for quote verification",
        )
    try:
        settings = get_settings()
        pdf = get_object_store(settings).get(source.fulltext_path)
        return read_pdf(pdf, max_pages=settings.fulltext_max_pages)
    except ObjectStorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The source's stored full-text PDF is unavailable for quote verification",
        ) from exc
    except FullTextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The source's stored full-text PDF could not be read for quote verification",
        ) from exc


def _checked(
    db: Session, project: Project, source: Source, schema_name: str,
    fields: dict[str, Any], evidence: dict[str, Any], fulltext: FullText | None = None,
) -> str:
    """The `schema_version` to store, or 422 with every problem found. Reads the stored PDF unless given `fulltext`."""
    try:
        schema = project_schemas.resolve(db, project.id, schema_name)
    except SchemaError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    payload_bytes = json.dumps(
        {"fields": fields, "evidence": evidence}, default=str, ensure_ascii=False
    ).encode("utf-8")
    if len(payload_bytes) > MAX_PAYLOAD_BYTES:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="Extraction is too large")
    problems = check_extraction(schema, fields, evidence)
    if problems:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=problems)
    if not any(value is not None for value in fields.values()):
        return schema_version(schema)
    problems = check_evidence_spans(fulltext or _stored_fulltext(source), fields, evidence)
    if problems:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=problems)
    return schema_version(schema)


def _extraction_or_404(db: Session, project: Project, extraction_id: uuid.UUID) -> Extraction:
    row = db.scalar(select(Extraction).where(Extraction.id == extraction_id, Extraction.project_id == project.id))
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Extraction not found")
    return row




@router.get("", response_model=list[ExtractionRead])
def list_extractions(
    source_id: uuid.UUID | None = None,
    limit: int = Query(200, ge=1, le=1000),
    project: Project = Depends(project_access(READ_ROLES)),
    db: Session = Depends(get_db),
):
    """The project's extractions, oldest first; `source_id` narrows to one paper."""
    query = select(Extraction).where(Extraction.project_id == project.id)
    if source_id:
        query = query.where(Extraction.source_id == source_id)
    return list(db.scalars(query.order_by(Extraction.created_at, Extraction.id).limit(limit)))


@router.get("/verification-queue")
def verification_queue(
    schema_name: str | None = None,
    project: Project = Depends(project_access(READ_ROLES)), db: Session = Depends(get_db),
) -> list[dict]:
    items = []
    for source, row in current_rows(db, project, schema_name=schema_name):
        stale = False
        critical = []
        if row:
            try:
                critical = [field.key for field in schema_for_row(db, project, row).fields if field.critical]
            except SchemaError:
                stale = True
        items.append({"source_id": str(source.id), "title": source.title,
                      "extraction_id": str(row.id) if row else None,
                      "verified_by_human": row.verified_by_human if row else False,
                      "schema_version": row.schema_version if row else None,
                      "critical_fields": critical, "schema_stale": stale, "pdf_sha256": stored_pdf_sha256(source),
                      "coverage": fulltext_coverage.coverage(source)})
    return items


@router.get("/{extraction_id}", response_model=ExtractionRead)
def get_extraction(
    extraction_id: uuid.UUID,
    project: Project = Depends(project_access(READ_ROLES)),
    db: Session = Depends(get_db),
):
    return _extraction_or_404(db, project, extraction_id)


@router.get("/{extraction_id}/pdf")
def extraction_pdf(
    extraction_id: uuid.UUID,
    sha256: str | None = Query(default=None, pattern=SHA256_PATTERN),
    project: Project = Depends(project_access(READ_ROLES)), db: Session = Depends(get_db),
) -> Response:
    """The paper's stored PDF. With `sha256`, only that exact file: 409 when another one is stored now."""
    row = _extraction_or_404(db, project, extraction_id)
    source = db.scalar(select(Source).where(Source.id == row.source_id, Source.project_id == project.id))
    if source is None or not source.fulltext_path:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Stored PDF not found")
    try:
        pdf = get_object_store(get_settings()).get(source.fulltext_path)
    except ObjectStorageError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Stored PDF is unavailable") from exc
    if sha256 is not None and hashlib.sha256(pdf).hexdigest() != sha256:
        raise HTTPException(status.HTTP_409_CONFLICT, PDF_CHANGED_MESSAGE)
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": 'inline; filename="source.pdf"',
        "X-Content-Type-Options": "nosniff", "X-Frame-Options": "SAMEORIGIN",
        "Content-Security-Policy": "default-src 'none'; frame-ancestors 'self'",
    })


class ExtractionVerificationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pdf_sha256: str = Field(pattern=SHA256_PATTERN)  # the PDF the person checked, from the verification queue
    confirmed_critical_fields: list[str]
    # X.63(e): a critical field the paper does not report (null) needs its own explicit confirmation.
    confirmed_not_reported_fields: list[str] = Field(default_factory=list)


@router.post("/{extraction_id}/verify", response_model=ExtractionRead)
def verify_extraction(
    extraction_id: uuid.UUID, payload: ExtractionVerificationIn,
    project: Project = Depends(project_access(WRITE_ROLES | APPROVE_ROLES)),
    user: User = Depends(current_user), db: Session = Depends(get_db),
):
    """A person confirms every critical field after checking the stored PDF. The review covers that exact file (X.293)."""
    db.refresh(project, with_for_update=True)
    if _locked(db, project):
        raise HTTPException(status.HTTP_409_CONFLICT, LOCKED_MESSAGE)
    row = _extraction_or_404(db, project, extraction_id)
    if row.verified_by_human:
        return row
    schema_name = row.schema_version.rpartition("@")[0]
    if row.id not in {current.id for _, current in current_rows(db, project, schema_name=schema_name) if current is not None}:
        raise HTTPException(status.HTTP_409_CONFLICT, "This extraction is no longer the current one for its paper")
    try:
        schema = schema_for_row(db, project, row)
    except SchemaError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    required = {field.key for field in schema.fields if field.critical}
    if len(payload.confirmed_critical_fields) != len(required) or set(payload.confirmed_critical_fields) != required:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            f"Confirm every critical field: {', '.join(sorted(required))}")
    not_reported = {key for key in required if row.fields_json.get(key) is None}
    if len(payload.confirmed_not_reported_fields) != len(not_reported) or set(payload.confirmed_not_reported_fields) != not_reported:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "Confirm each critical field the paper does not report, and only those: "
                            f"{', '.join(sorted(not_reported)) or 'none'}")
    source = db.get(Source, row.source_id)
    if source is None or not source.fulltext_path:
        raise HTTPException(status.HTTP_409_CONFLICT, "This source has no stored full-text PDF for review")
    fulltext = _stored_fulltext(source)
    if fulltext.sha256 != payload.pdf_sha256:
        raise HTTPException(status.HTTP_409_CONFLICT, PDF_CHANGED_MESSAGE)
    _checked(db, project, source, schema.name, row.fields_json, row.evidence_spans, fulltext)
    row.verified_by_human = True
    row.verified_pdf_sha256 = fulltext.sha256
    row.verified_by = audit.user_actor(user)
    row.verified_at = utcnow()
    audit.record(db, actor=row.verified_by, action="extraction.verified", project_id=project.id,
                 payload={"extraction_id": str(row.id), "source_id": str(source.id), "pdf_sha256": fulltext.sha256,
                          "critical_fields": sorted(required), "confirmed_not_reported": sorted(not_reported)})
    _record_extraction(db, project, row, row.verified_by)  # X.42.1: a verified extraction goes stale on re-entry
    db.commit()
    db.refresh(row)
    return row


class AiExtractionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: uuid.UUID
    schema_name: str = Field(default="default", max_length=80)


class AiExtractionQueued(BaseModel):
    task_id: uuid.UUID
    source_id: uuid.UUID
    status: str


class AiAutoExtractionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_name: str = Field(default="default", max_length=80)


class AiAutoExtractionOutcome(BaseModel):
    source_id: uuid.UUID
    status: str
    task_id: uuid.UUID | None = None
    detail: str | None = None


class AiAutoExtractionResponse(BaseModel):
    outcomes: list[AiAutoExtractionOutcome]


@router.post("/ai/auto", response_model=AiAutoExtractionResponse, status_code=status.HTTP_202_ACCEPTED)
def request_auto_extractions(
    payload: AiAutoExtractionIn,
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Queue fetch-and-extract work for final full-text inclusions only."""
    if _locked(db, project):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=LOCKED_MESSAGE)
    require_ai_on(project)
    try:
        schema = project_schemas.resolve(db, project.id, payload.schema_name)
    except SchemaError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    # Same rule as the evidence matrix (`evidence_matrix.build`): an extraction made under an older version of this
    # schema still counts, so the matrix never shows a paper as extracted while this route queues it again.
    extracted_ids = {
        row.source_id for row in db.scalars(select(Extraction).where(
            Extraction.project_id == project.id,
            Extraction.schema_version.startswith(f"{schema.name}@", autoescape=True),
        ))
    }
    actor = audit.user_actor(user)
    included = included_sources(db, project)
    open_tasks = db.scalars(select(Task).where(
        Task.project_id == project.id,
        Task.type.in_((FULLTEXT_FETCH, AI_EXTRACTION)),
        Task.status.in_((TaskStatus.queued, TaskStatus.running, TaskStatus.blocked, TaskStatus.paused)),
    )).all()
    outcomes: list[AiAutoExtractionOutcome] = []
    locked_sources = set(locked_uuids(db, project.id, "source"))
    for source in included:
        if source.id in locked_sources:
            outcomes.append(AiAutoExtractionOutcome(source_id=source.id, status="ai_locked", detail="This source is marked 'never send to AI'."))
            continue
        if source.id in extracted_ids:
            outcomes.append(AiAutoExtractionOutcome(source_id=source.id, status="completed", detail="An extraction already exists for this schema."))
            continue
        existing = next((task for task in open_tasks if task.type == AI_EXTRACTION
                         and (task.payload or {}).get("source_id") == str(source.id)
                         and task.payload.get("schema_name") == payload.schema_name), None)
        if existing is not None:
            outcomes.append(AiAutoExtractionOutcome(source_id=source.id, status="already_queued", task_id=existing.id))
            continue
        fetch = next((task for task in open_tasks if task.type == FULLTEXT_FETCH
                      and (task.payload or {}).get("source_id") == str(source.id)), None)
        if fetch is not None and not source.fulltext_path:
            # Serialize with the worker's final ownership check, not its network call.
            db.refresh(fetch, with_for_update=True)
            db.refresh(source, attribute_names=["fulltext_path"])
            if not source.fulltext_path and fetch.status in (TaskStatus.queued, TaskStatus.running, TaskStatus.blocked, TaskStatus.paused):
                if fetch.payload.get("fetch_finished"):
                    outcomes.append(AiAutoExtractionOutcome(source_id=source.id, status="manual_upload",
                                                            detail="The lookup finished without a stored PDF."))
                    continue
                requests = fetch.payload.get("extraction_requests", {})
                already = payload.schema_name in requests or (
                    fetch.payload.get("auto_extract") and fetch.payload.get("schema_name", "default") == payload.schema_name
                )
                if not already:
                    fetch.payload = {**fetch.payload, "extraction_requests": {**requests, payload.schema_name: actor}}
                outcomes.append(AiAutoExtractionOutcome(source_id=source.id, status="already_queued" if already else "fetch_queued",
                                                        task_id=fetch.id))
                continue
        if source.fulltext_path:
            task = enqueue_task(
                db, project.id, AI_EXTRACTION,
                payload={"project_id": str(project.id), "source_id": str(source.id), "schema_name": payload.schema_name,
                         "requested_by": actor},
                actor=actor,
                idempotency_key=retry_aware_key(db, project.id, f"ai-extraction:{source.id}:{payload.schema_name}"),
            )
            outcomes.append(AiAutoExtractionOutcome(source_id=source.id, status="queued", task_id=task.id))
            continue
        if not source.doi:
            outcomes.append(AiAutoExtractionOutcome(source_id=source.id, status="manual_upload", detail="No DOI is available for an OA lookup."))
            continue
        task = enqueue_task(
            db, project.id, FULLTEXT_FETCH,
            payload={"project_id": str(project.id), "source_id": str(source.id), "requested_by": actor,
                     "auto_extract": True, "schema_name": payload.schema_name},
            actor=actor,
            idempotency_key=retry_aware_key(db, project.id, f"fulltext-auto:{source.id}:{payload.schema_name}"),
        )
        outcomes.append(AiAutoExtractionOutcome(source_id=source.id, status="fetch_queued", task_id=task.id))
    if outcomes:
        audit.record(db, actor=actor, action="extraction.ai_auto_requested", project_id=project.id,
                     payload={"count": len(outcomes), "schema_name": payload.schema_name})
    db.commit()
    return AiAutoExtractionResponse(outcomes=outcomes)

@router.post("/ai", response_model=AiExtractionQueued, status_code=status.HTTP_202_ACCEPTED)
def request_ai_extraction(
    payload: AiExtractionIn,
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Queue an evidence-grounded AI extraction from the source's stored PDF text."""
    if _locked(db, project):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=LOCKED_MESSAGE)
    require_ai_on(project)
    source = db.scalar(select(Source).where(
        Source.id == payload.source_id, Source.project_id == project.id, Source.merged_into.is_(None)
    ))
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found")
    _included_or_409(db, project, source)
    if is_locked(db, project.id, "source", source.id):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={"code": "ai_locked", "message": "This source is marked 'never send to AI', so nothing was sent."},
        )
    if not source.fulltext_path:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This source has no stored full-text PDF")
    try:
        project_schemas.resolve(db, project.id, payload.schema_name)
    except SchemaError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    actor = audit.user_actor(user)
    open_tasks = db.scalars(select(Task).where(
        Task.project_id == project.id, Task.type == AI_EXTRACTION,
        Task.status.in_((TaskStatus.queued, TaskStatus.running, TaskStatus.blocked, TaskStatus.paused)),
    )).all()
    open_task = next((candidate for candidate in open_tasks
                      if (candidate.payload or {}).get("source_id") == str(source.id)
                      and (candidate.payload or {}).get("schema_name") == payload.schema_name), None)
    if open_task is not None:
        task = open_task
    else:
        task = enqueue_task(
            db, project.id, AI_EXTRACTION,
            payload={"project_id": str(project.id), "source_id": str(source.id), "schema_name": payload.schema_name,
                     "requested_by": actor},
            actor=actor,
        )
        audit.record(db, actor=actor, action="extraction.ai_requested", project_id=project.id,
                     payload={"task_id": str(task.id), "source_id": str(source.id), "schema_name": payload.schema_name})
    db.commit()
    return AiExtractionQueued(task_id=task.id, source_id=source.id, status=task.status.value)


@router.post("", response_model=ExtractionRead, status_code=status.HTTP_201_CREATED)
def create_extraction(
    payload: ExtractionIn,
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Record a person's extraction of one paper. It starts unverified."""
    if _locked(db, project):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=LOCKED_MESSAGE)
    source = db.scalar(select(Source).where(Source.id == payload.source_id, Source.project_id == project.id, Source.merged_into.is_(None)))
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found")
    _included_or_409(db, project, source)
    version = _checked(db, project, source, payload.schema_name, payload.fields, payload.evidence)
    actor = audit.user_actor(user)
    row = Extraction(
        project_id=project.id, source_id=source.id, schema_version=version, fields_json=payload.fields,
        evidence_spans=payload.evidence, confidence_json=None, verified_by_human=False, extracted_by="human", extractor=actor,
    )
    db.add(row)
    db.flush()
    _record_extraction(db, project, row, actor)
    audit.record(
        db, actor=actor, action="extraction.created", project_id=project.id,
        payload={"extraction_id": str(row.id), "source_id": str(source.id), "schema_version": version,
                 "fields": sorted(k for k, v in payload.fields.items() if v is not None)},
    )
    db.commit()
    db.refresh(row)
    return row


@router.put("/{extraction_id}", response_model=ExtractionRead)
def update_extraction(
    extraction_id: uuid.UUID,
    payload: ExtractionUpdate,
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Replace an unverified extraction's fields and evidence, checked against the schema it was made with."""
    if _locked(db, project):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=LOCKED_MESSAGE)
    row = _extraction_or_404(db, project, extraction_id)
    if row.verified_by_human:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This extraction has been verified and can't be edited.")
    name = row.schema_version.partition("@")[0]
    try:
        current_schema = project_schemas.resolve(db, project.id, name)
    except SchemaError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    version = schema_version(current_schema)
    if version != row.schema_version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"This extraction was made with {row.schema_version}; the schema is now {version}. Create a new extraction instead.",
        )
    source = db.get(Source, row.source_id)
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found")
    _included_or_409(db, project, source)
    _checked(db, project, source, name, payload.fields, payload.evidence)
    before = sorted(k for k, v in row.fields_json.items() if v is not None)
    row.fields_json = payload.fields
    row.evidence_spans = payload.evidence
    row.verified_by = row.verified_at = row.verified_pdf_sha256 = None  # a lapsed review covered the old values
    audit.record(
        db, actor=audit.user_actor(user), action="extraction.updated", project_id=project.id,
        payload={"extraction_id": str(row.id), "source_id": str(row.source_id), "fields_before": before,
                 "fields": sorted(k for k, v in payload.fields.items() if v is not None)},
    )
    _record_extraction(db, project, row, audit.user_actor(user))
    db.commit()
    db.refresh(row)
    return row
