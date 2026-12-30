"""Idea brief for gate G1 (M4.7, spec 5.1): the chosen idea, its novelty comparators, and the feasibility checklist.

Ideas are captured as context items of kind `idea` (POST .../context). This router reads them, scores each one
against the project's sources with `app.idea_scoping`, and stores the scholar's own brief. Nothing here approves
G1: "ready" means the checklist is complete, and approval stays with a person in the gates list.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.agent.embeddings import OpenAICompatibleEmbeddings
from app.agent.llm import LLMConfigurationError, LLMResponseError
from app.ai_controls import AIOffError, embedder_for_project, require_ai_on
from app.ai_inputs import AiInputs
from app.ai_item_locks import CONTEXT_ITEM_KIND, locked_ids, locked_uuids
from app.artifacts import register_artifact
from app.config import Settings, get_settings
from app.connectors.access import is_enabled
from app.connectors.base import ConnectorError, PaperRecord, SearchRequest
from app.connectors.factory import build_connector
from app.database import get_db
from app.dependencies import READ_ROLES, WRITE_ROLES, current_user, project_access
from app.idea_clustering import Idea, cluster_ideas, extract_contexts
from app.idea_scoping import FEASIBILITY_ITEMS, Reference, feasibility_gaps, novelty
from app.landscape_scan import dedupe_records, summarise
from app.models import ContextKind, IdeaBrief, LandscapeScanRun, Project, ProjectStage, ResearchContextItem, Source, User
from app.semantic_novelty import VectorError, semantic_novelty
from app.thematic_clusters import source_text

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects/{project_id}/idea-brief", tags=["idea-brief"])

FeasibilityItem = Literal["data_availability", "method_fit", "ethics_risk", "time_and_skills"]
FeasibilityStatus = Literal["ok", "concern", "blocker", "unsure"]
NOTE = (
    "Capturing and choosing an idea is yours. Ready means the checklist is complete, not that G1 may pass: "
    "G1 is approved by a person in the gates list."
)


class FeasibilityAnswerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item: FeasibilityItem
    status: FeasibilityStatus
    note: str = Field(default="", max_length=2_000)


class IdeaBriefIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    problem: str = Field(min_length=1, max_length=5_000)
    why_it_matters: str = Field(min_length=1, max_length=5_000)
    risks: str | None = Field(default=None, max_length=5_000)
    selected_idea_id: uuid.UUID | None = None
    feasibility: list[FeasibilityAnswerIn] = Field(default_factory=list, max_length=len(FEASIBILITY_ITEMS))

    @field_validator("problem", "why_it_matters")
    @classmethod
    def _required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("risks")
    @classmethod
    def _optional_text(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("feasibility")
    @classmethod
    def _each_item_once(cls, value: list[FeasibilityAnswerIn]) -> list[FeasibilityAnswerIn]:
        items = [answer.item for answer in value]
        if len(items) != len(set(items)):
            raise ValueError("each feasibility item may be answered once")
        return value


class ComparatorRead(BaseModel):
    source_id: str
    title: str
    year: int | None
    overlap: float
    shared_terms: list[str]


class NoveltyRead(BaseModel):
    idea_terms: list[str]
    distinctiveness: float | None
    comparators: list[ComparatorRead]


class IdeaRead(BaseModel):
    id: uuid.UUID
    content: str
    created_at: datetime
    novelty: NoveltyRead


class ClusterRead(BaseModel):
    member_ids: list[str]
    shared_terms: list[str]


class ConstructRead(BaseModel):
    term: str
    idea_ids: list[str]


class ContextRead(BaseModel):
    kind: str  # "population" | "setting"
    term: str
    idea_ids: list[str]


class IdeaBriefRead(BaseModel):
    """`exists` is false until a brief is saved; `ideas` is always listed so the scholar can choose one."""

    exists: bool
    project_id: uuid.UUID
    problem: str | None = None
    why_it_matters: str | None = None
    risks: str | None = None
    selected_idea_id: uuid.UUID | None = None
    feasibility: list[dict] = Field(default_factory=list)
    open_items: list[str]
    blockers: list[str]
    ready_for_g1: bool
    ideas: list[IdeaRead]
    clusters: list[ClusterRead]
    constructs: list[ConstructRead]
    contexts: list[ContextRead]
    duplicate_ideas: dict[str, str]
    updated_by: str | None = None
    updated_at: datetime | None = None
    note: str = NOTE


def _brief(db: Session, project: Project) -> IdeaBrief | None:
    return db.scalar(select(IdeaBrief).where(IdeaBrief.project_id == project.id))


def _build(db: Session, project: Project, brief: IdeaBrief | None) -> IdeaBriefRead:
    ideas = db.scalars(
        select(ResearchContextItem)
        .where(
            ResearchContextItem.project_id == project.id,
            ResearchContextItem.kind == ContextKind.idea,
            ResearchContextItem.retired_at.is_(None),
        )
        .order_by(ResearchContextItem.created_at.asc(), ResearchContextItem.id.asc())
    ).all()
    # Merged-away sources are duplicates of a kept record; comparing against them would double-count.
    references: list[Reference] = []
    if ideas:
        sources = db.scalars(select(Source).where(Source.project_id == project.id, Source.merged_into.is_(None))).all()
        references = [Reference(str(s.id), s.title, s.year, s.abstract or "") for s in sources]

    answers = {entry["item"]: entry["status"] for entry in (brief.feasibility if brief else [])}
    open_items = feasibility_gaps(answers)
    blockers = [item for item in FEASIBILITY_ITEMS if answers.get(item) == "blocker"]
    ready = bool(brief and brief.selected_idea_id and not open_items and not blockers)
    idea_objs = [Idea(str(i.id), i.content) for i in ideas]
    clustering = cluster_ideas(idea_objs)
    contexts = extract_contexts(idea_objs)
    return IdeaBriefRead(
        exists=brief is not None,
        project_id=project.id,
        problem=brief.problem if brief else None,
        why_it_matters=brief.why_it_matters if brief else None,
        risks=brief.risks if brief else None,
        selected_idea_id=brief.selected_idea_id if brief else None,
        feasibility=list(brief.feasibility) if brief else [],
        open_items=open_items,
        blockers=blockers,
        ready_for_g1=ready,
        ideas=[_idea_read(idea, references) for idea in ideas],
        clusters=[ClusterRead(member_ids=c.member_ids, shared_terms=c.shared_terms) for c in clustering.clusters],
        constructs=[ConstructRead(term=c.term, idea_ids=c.idea_ids) for c in clustering.constructs],
        contexts=[ContextRead(kind=c.kind, term=c.term, idea_ids=c.idea_ids) for c in contexts],
        duplicate_ideas=clustering.duplicates,
        updated_by=brief.updated_by if brief else None,
        updated_at=brief.updated_at if brief else None,
    )


def _idea_read(idea: ResearchContextItem, references: list[Reference]) -> IdeaRead:
    result = novelty(idea.content, references)
    return IdeaRead(
        id=idea.id,
        content=idea.content,
        created_at=idea.created_at,
        novelty=NoveltyRead(
            idea_terms=result.idea_terms,
            distinctiveness=result.distinctiveness,
            comparators=[ComparatorRead(**asdict(c)) for c in result.comparators],
        ),
    )


SEMANTIC_NOTE = (
    "Cosine similarity between embeddings of each idea and of each source's title and abstract. A comparison to read, "
    "not a verdict on novelty: the scholar decides. Nothing is stored; the embedding model is named in model_id."
)


class SemanticComparatorRead(BaseModel):
    source_id: str
    title: str
    year: int | None
    similarity: float


class SemanticIdeaRead(BaseModel):
    id: uuid.UUID
    content: str
    distinctiveness: float | None
    comparators: list[SemanticComparatorRead]


class SemanticNoveltyRead(BaseModel):
    model_id: str | None
    note: str = SEMANTIC_NOTE
    ideas: list[SemanticIdeaRead]


def get_embedder(
    settings: Settings = Depends(get_settings), project: Project = Depends(project_access(WRITE_ROLES))
) -> OpenAICompatibleEmbeddings:
    try:
        return embedder_for_project(settings, project, purpose="semantic_novelty", inputs=AiInputs.project_text())
    except AIOffError as exc:  # the same 409 `require_ai_on` gives in the route body
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


def _embed_all(embedder, texts: list[str], batch_size: int) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        vectors.extend(embedder.embed(texts[start : start + batch_size]))
    if len(vectors) != len(texts):
        raise LLMResponseError("The embedding service returned the wrong number of vectors.")
    return vectors


@router.post("/semantic-novelty", response_model=SemanticNoveltyRead)
def compare_semantic_novelty(
    project: Project = Depends(project_access(WRITE_ROLES)),
    embedder: OpenAICompatibleEmbeddings = Depends(get_embedder),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
):
    require_ai_on(project, embeddings=True)
    ideas = db.scalars(
        select(ResearchContextItem)
        .where(
            ResearchContextItem.project_id == project.id,
            ResearchContextItem.kind == ContextKind.idea,
            ResearchContextItem.retired_at.is_(None),
        )
        .order_by(ResearchContextItem.created_at.asc(), ResearchContextItem.id.asc())
    ).all()
    # As in the lexical comparison: merged-away sources are duplicates of a kept record. Locked ideas and sources
    # ('never send to AI') are never embedded; a locked idea stays in the list with no score.
    locked_ideas = locked_ids(db, project.id, CONTEXT_ITEM_KIND)
    locked_sources = set(locked_uuids(db, project.id, "source"))
    sources = [
        s for s in db.scalars(select(Source).where(Source.project_id == project.id, Source.merged_into.is_(None))).all()
        if s.id not in locked_sources
    ]
    embeddable = [i for i in ideas if str(i.id) not in locked_ideas]
    if not embeddable or not sources:
        # Nothing to compare: no embedding call, so no cost and no model output.
        return SemanticNoveltyRead(
            model_id=embedder.model,
            ideas=[SemanticIdeaRead(id=i.id, content=i.content, distinctiveness=None, comparators=[]) for i in ideas],
        )
    texts = [i.content for i in embeddable] + [source_text(s) for s in sources]
    try:
        vectors = _embed_all(embedder, texts, settings.embedding_batch_size)
    except LLMConfigurationError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except LLMResponseError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    refs = [(Reference(str(s.id), s.title, s.year, ""), v) for s, v in zip(sources, vectors[len(embeddable):])]
    try:
        scored = {
            idea.id: semantic_novelty(v, refs) for idea, v in zip(embeddable, vectors[: len(embeddable)])
        }
    except VectorError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return SemanticNoveltyRead(
        model_id=embedder.model,
        ideas=[
            SemanticIdeaRead(
                id=idea.id,
                content=idea.content,
                distinctiveness=scored[idea.id].distinctiveness if idea.id in scored else None,
                comparators=[
                    SemanticComparatorRead(source_id=c.source_id, title=c.title, year=c.year, similarity=c.similarity)
                    for c in (scored[idea.id].comparators if idea.id in scored else [])
                ],
            )
            for idea in ideas
        ],
    )


LANDSCAPE_CONNECTORS = ("openalex", "crossref", "semantic_scholar")
LANDSCAPE_NOTE = (
    "What these searches returned, not the whole literature. The top-cited list is ranked within the returned, "
    "de-duplicated sample, not globally; citation counts are as each service reports them; a blank count means "
    "the service gave none, not zero. Review titles are a heuristic: check each one. The scholar decides."
)
REVIEW_WINDOW_YEARS = 5
LANDSCAPE_SCAN_KIND = "landscape_scan"


class ServiceScanRead(BaseModel):
    service: str
    status: Literal["ok", "failed"]
    count: int
    total_reported: int | None
    error: str | None


class ScanEntryRead(BaseModel):
    connector: str
    external_id: str
    title: str
    year: int | None
    cited_by_count: int | None
    doi: str | None
    url: str | None


class LandscapeScanRead(BaseModel):
    query: str
    services: list[ServiceScanRead]
    reviews_since: int
    note: str = LANDSCAPE_NOTE
    sample_size: int
    undated: int
    uncounted: int
    duplicates_removed: int
    top_cited_in_sample: list[ScanEntryRead]
    recent_reviews: list[ScanEntryRead]
    volume_by_year_in_sample: dict[int, int]


class LandscapeScanStoreRead(BaseModel):
    id: uuid.UUID
    query: str
    services: list[ServiceScanRead]
    reviews_since: int
    sample_size: int
    record_count: int
    created_at: datetime
    created_by: str


def _enabled_landscape_connectors(settings: Settings) -> list[str]:
    return [n for n in LANDSCAPE_CONNECTORS if is_enabled(n, settings.connectors_enabled, settings.connectors_allow_scraping)]


def _search_services(names: list[str], text: str, limit: int) -> tuple[list[PaperRecord], list[ServiceScanRead]]:
    """Search every named connector. A failure is recorded against that service and the others still run:
    a failed service is listed, never silently dropped."""
    records: list[PaperRecord] = []
    services: list[ServiceScanRead] = []
    for name in names:
        try:
            page = build_connector(name).search(SearchRequest(query=text, limit=limit))
        except ConnectorError as exc:
            logger.warning("landscape scan: %s search failed (%s)", name, type(exc).__name__)
            services.append(ServiceScanRead(
                service=name, status="failed", count=0, total_reported=None,
                error="The literature service could not be reached or returned an error.",
            ))
            continue
        records.extend(page.records)
        services.append(ServiceScanRead(service=name, status="ok", count=len(page.records), total_reported=page.total, error=None))
    return records, services


@router.post("/landscape-scan/preview", response_model=LandscapeScanRead)
def preview_landscape_scan(
    query: str = Query(default="", max_length=300),
    limit: int = Query(default=25, ge=1, le=25),
    project: Project = Depends(project_access(WRITE_ROLES)),
):
    """A keyword search through every enabled scholarly connector. Nothing is stored (POST …/landscape-scan stores
    one so the brief can cite a reproducible scan)."""
    text = query.strip()
    reviews_since = datetime.now(timezone.utc).year - REVIEW_WINDOW_YEARS
    if not text:
        # Nothing to search: an empty scan, with no connector call.
        return LandscapeScanRead(
            query="", services=[], reviews_since=reviews_since, sample_size=0, undated=0,
            uncounted=0, duplicates_removed=0, top_cited_in_sample=[], recent_reviews=[], volume_by_year_in_sample={},
        )
    names = _enabled_landscape_connectors(get_settings())
    if not names:
        raise HTTPException(status.HTTP_409_CONFLICT, "No landscape connector is enabled on this server.")
    records, services = _search_services(names, text, limit)
    scan = summarise(records, reviews_since=reviews_since)
    return LandscapeScanRead(
        query=text,
        services=services,
        reviews_since=reviews_since,
        sample_size=scan.sample_size,
        undated=scan.undated,
        uncounted=scan.uncounted,
        duplicates_removed=scan.duplicates_removed,
        top_cited_in_sample=[ScanEntryRead(**vars(e)) for e in scan.top_cited_in_sample],
        recent_reviews=[ScanEntryRead(**vars(e)) for e in scan.recent_reviews],
        volume_by_year_in_sample=scan.volume_by_year_in_sample,
    )


@router.post("/landscape-scan", response_model=LandscapeScanStoreRead, status_code=status.HTTP_201_CREATED)
def post_landscape_scan(
    query: str = Query(..., max_length=300),
    limit: int = Query(default=25, ge=1, le=25),
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Run the same multi-connector search as the preview and store it, so the idea brief can cite a reproducible scan.
    Only the query, per-service counts/failures and record ids are kept -- never abstracts or titles."""
    text = query.strip()
    if not text:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Give a search phrase.")
    reviews_since = datetime.now(timezone.utc).year - REVIEW_WINDOW_YEARS
    names = _enabled_landscape_connectors(get_settings())
    if not names:
        raise HTTPException(status.HTTP_409_CONFLICT, "No landscape connector is enabled on this server.")
    records, services = _search_services(names, text, limit)
    scan = summarise(records, reviews_since=reviews_since)
    record_ids = [{"connector": r.connector, "external_id": r.external_id} for r in dedupe_records(records)]
    actor = audit.user_actor(user)
    run = LandscapeScanRun(
        project_id=project.id,
        query=text,
        reviews_since=reviews_since,
        services=[s.model_dump() for s in services],
        record_ids=record_ids,
        sample_size=scan.sample_size,
        run_at=datetime.now(timezone.utc),
        created_by=actor,
    )
    db.add(run)
    db.flush()
    register_artifact(db, project.id, LANDSCAPE_SCAN_KIND, str(run.id), ProjectStage.idea, actor=actor)
    audit.record(
        db, actor=actor, action="landscape_scan.created", project_id=project.id,
        payload={
            "run_id": str(run.id),
            "services": [s.service for s in services],
            "failed_services": [s.service for s in services if s.status == "failed"],
            "sample_size": scan.sample_size,
            "record_count": len(record_ids),
        },
    )
    db.commit()
    db.refresh(run)
    return LandscapeScanStoreRead(
        id=run.id, query=run.query, services=services, reviews_since=run.reviews_since,
        sample_size=run.sample_size, record_count=len(record_ids), created_at=run.created_at, created_by=run.created_by,
    )


@router.get("", response_model=IdeaBriefRead)
def get_idea_brief(project: Project = Depends(project_access(READ_ROLES)), db: Session = Depends(get_db)):
    return _build(db, project, _brief(db, project))


@router.put("", response_model=IdeaBriefRead)
def save_idea_brief(
    body: IdeaBriefIn,
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    if body.selected_idea_id is not None:
        idea = db.get(ResearchContextItem, body.selected_idea_id)
        if idea is None or idea.project_id != project.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Idea not found in this project.")
        if idea.kind != ContextKind.idea:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Only a context item of kind idea can be selected.")
    brief = _brief(db, project)
    created = brief is None
    if brief is None:
        brief = IdeaBrief(project_id=project.id)
        db.add(brief)
    brief.problem = body.problem
    brief.why_it_matters = body.why_it_matters
    brief.risks = body.risks
    brief.selected_idea_id = body.selected_idea_id
    brief.feasibility = [answer.model_dump(mode="json") for answer in body.feasibility]
    brief.updated_by = str(user.id)
    answers = {answer.item: answer.status for answer in body.feasibility}
    audit.record(
        db, actor=audit.user_actor(user), action="idea_brief.created" if created else "idea_brief.updated", project_id=project.id,
        payload={
            "selected": body.selected_idea_id is not None,
            "open_items": len(feasibility_gaps(answers)),
            "blockers": sum(1 for s in answers.values() if s == "blocker"),
        },
    )
    db.commit()
    db.refresh(brief)
    return _build(db, project, brief)
