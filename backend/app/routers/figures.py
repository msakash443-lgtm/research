"""Research figures (plan M8.3): list and read figures, record a human edit as a new version, preview, check and export a
version, and draw a statistical chart from an analysis run (M8.12).

Every route is behind `RESEARCH_FIGURES_ENABLED` (404 when off). A figure's versions are append-only (the database
refuses UPDATE and DELETE on `figure_versions`); an edit writes version N+1 with origin `human_edited`.

The preview renders the stored spec with Graphviz (`GRAPHVIZ_DOT_PATH`). If `dot` is missing or fails, the route
answers 503 with a `code`; it never returns a placeholder image.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypeVar
from xml.sax.saxutils import escape

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import (  # figure_suggestions also registers the figure suggestion handler
    analysis_approval,
    audit,
    chart_svg,
    figure_checks,
    figure_quality,
    figure_sources,
    figure_spec,
    figure_store,
    figure_suggestions,
    journal_presets,
    journal_tables,
    manuscript_format,
)
from app.agent.llm import LLMConfigurationError
from app.ai_controls import AIOffError, ensure_ai_on, llm_for_project
from app.ai_inputs import AiInputs
from app.ai_item_locks import is_locked
from app.config import get_settings
from app.database import get_db
from app.dependencies import READ_ROLES, WRITE_ROLES, current_user, project_access
from app.discipline import citation_style, figure_rules
from app.figure_edit_task import MAX_INSTRUCTION_CHARS, STALE, edit_inputs
from app.figure_render import POINTS_PER_MM, RenderFailed, RendererUnavailable, render_layout, render_svg, svg_width_mm, to_dot
from app.fulltext import FullText, FullTextError
from app.lookups import figure_or_404, figure_version_or_404, require_figures_enabled
from app.models import (
    AiSuggestion, AnalysisRun, AuditEvent, Figure, FigureCheck, FigureVersion, Project, Task, TaskStatus, UploadedDocument, User,
)
from app.suggestion_store import fence_guidance
from app.task_handlers import FIGURE_ACCURACY_CHECK, FIGURE_CORRECT, FIGURE_EDIT, FIGURE_GENERATE
from app.uploaded_documents import error_code
from app.task_queue import enqueue_task

router = APIRouter(prefix="/projects/{project_id}", tags=["figures"])

Drawn = TypeVar("Drawn", bytes, dict)


class FigureVersionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    figure_id: uuid.UUID
    number: int
    spec_json: dict[str, Any]
    spec_hash: str
    origin: str
    suggestion_id: uuid.UUID | None
    model_id: str | None
    prompt_version: str | None
    created_by: str
    created_at: datetime


class FigureRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    uploaded_document_id: uuid.UUID | None  # what a framework or flowchart was drawn from
    analysis_run_id: uuid.UUID | None  # what a statistical chart was drawn from
    kind: str
    title: str
    created_by: str
    created_at: datetime
    updated_at: datetime


class FigureTaskRead(BaseModel):
    id: uuid.UUID
    action: Literal["generate", "check", "correct", "edit"]
    status: str
    failure_code: str | None  # the stable code of a refused run; None for a run that is not over or stopped unexpectedly
    created_at: datetime


class FigureDetail(FigureRead):
    versions: list[FigureVersionRead]
    task: FigureTaskRead | None  # the newest AI request for this figure


FIGURE_TASK_ACTIONS = {FIGURE_GENERATE: "generate", FIGURE_ACCURACY_CHECK: "check", FIGURE_CORRECT: "correct", FIGURE_EDIT: "edit"}
KIND_TITLES = {
    figure_spec.CONCEPTUAL_FRAMEWORK: "Conceptual framework",
    figure_spec.METHODOLOGY_FLOWCHART: "Methodology flowchart",
}


class FigureVersionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec: dict[str, Any]


class FigureCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    uploaded_document_id: uuid.UUID
    kind: Literal["conceptual_framework", "methodology_flowchart"]


class ChartCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["statistical_chart"]
    analysis_run_id: uuid.UUID
    table: Literal["descriptives", "correlations"]
    chart: Literal["bar", "heatmap"]


class FigureEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_version: int = Field(ge=1)  # the version the person was looking at
    instruction: str = Field(min_length=1, max_length=MAX_INSTRUCTION_CHARS)


class FigureQueued(BaseModel):
    figure_id: uuid.UUID
    task_id: uuid.UUID
    status: str


def _refuse_chart(figure: Figure) -> None:
    """409 for what a statistical chart does not allow: its numbers come from code, so nobody edits or corrects them."""
    if figure.kind == chart_svg.KIND:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "statistical_chart",
                "message": "A statistical chart shows the numbers of its analysis run, so it can't be edited, checked, corrected or scored. Make a new chart instead.",
            },
        )


def _document_text(db: Session, figure: Figure) -> tuple[UploadedDocument, FullText]:
    """The figure's source document and its text. 409 when it was withdrawn; 422 with a `code` when it cannot be read."""
    document = db.get(UploadedDocument, figure.uploaded_document_id)
    if document is None or document.withdrawn_at is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="That uploaded document has been withdrawn")
    try:
        return document, figure_store.document_full_text(get_settings(), document)
    except FullTextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": error_code(exc), "message": str(exc)},
        ) from exc


def _chart_findings(db: Session, project: Project, figure: Figure, spec: dict[str, Any]) -> list[figure_checks.Finding]:
    """A chart is exported only while it shows its run's stored numbers and that run may still be reported (X.332)."""
    run = db.get(AnalysisRun, figure.analysis_run_id)
    try:
        current = _chart_spec(run, spec["table"], spec["chart"])
    except (chart_svg.ChartError, journal_tables.TableError):
        current = None
    out = []
    if current != spec:
        out.append(figure_checks.Finding("chart_values_changed", None, figure_checks.ERROR, "the chart no longer matches its analysis run"))
    if run.id not in analysis_approval.reportable_run_ids(db, project):
        out.append(figure_checks.Finding("superseded_run", None, figure_checks.ERROR, "the current G8 approval does not cover the chart's analysis run"))
    return out


def _chart_spec(run: AnalysisRun, table: str, chart: str) -> dict[str, Any]:
    return chart_svg.build_spec(run.output_json, run_id=str(run.id), output_sha256=run.output_sha256, table=table, chart=chart)


def _check(db: Session, project: Project, figure: Figure, spec: dict[str, Any]) -> tuple[list[figure_checks.Finding], dict[str, str]]:
    """The deterministic findings for a spec of this figure, and what identifies the data it was drawn from. 409 and 422
    as for `_document_text`."""
    if figure.kind == chart_svg.KIND:
        origin = {"analysis_run_id": spec["analysis_run_id"], "output_sha256": spec["output_sha256"] or ""}
        return _chart_findings(db, project, figure, spec), origin
    document, full = _document_text(db, figure)
    found = figure_checks.check_figure(spec, full, figure.kind, figure_rules(project.discipline))
    return found + figure_sources.findings(db, project, spec), {"document_sha256": document.sha256}


def _latest_task(db: Session, figure: Figure) -> FigureTaskRead | None:
    task = db.scalar(
        select(Task)
        .where(
            Task.project_id == figure.project_id, Task.type.in_(FIGURE_TASK_ACTIONS),
            Task.payload["figure_id"].as_string() == str(figure.id),
        )
        .order_by(Task.created_at.desc(), Task.id.desc())
        .limit(1)
    )
    if task is None:
        return None
    action = FIGURE_TASK_ACTIONS[task.type]
    failure = None
    if task.status == TaskStatus.failed:
        failure = db.scalar(
            select(AuditEvent.payload_json)
            .where(
                AuditEvent.project_id == figure.project_id, AuditEvent.action == "ai.failed",
                AuditEvent.timestamp >= task.created_at,
                AuditEvent.payload_json["target_id"].as_string() == str(figure.id),
                AuditEvent.payload_json["action"].as_string() == action,
            )
            .order_by(AuditEvent.timestamp.desc())
            .limit(1)
        )
    return FigureTaskRead(
        id=task.id, action=action, status=task.status.value, failure_code=(failure or {}).get("code"), created_at=task.created_at,
    )


def _refuse_without_model(project: Project, inputs: AiInputs) -> None:
    """409 now, instead of a task that can only fail, when no allowed model may read this input. Sends nothing."""
    try:
        llm_for_project(get_settings(), project, purpose="figure", inputs=inputs)
    except LLMConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail={"code": "local_model_required", "message": str(exc)}
        ) from exc


@router.get("/figures", response_model=list[FigureRead])
def list_figures(project: Project = Depends(project_access(READ_ROLES)), db: Session = Depends(get_db)):
    require_figures_enabled()
    return figure_store.list_figures(db, project.id)


@router.get("/figures/{figure_id}", response_model=FigureDetail)
def get_figure(figure_id: uuid.UUID, project: Project = Depends(project_access(READ_ROLES)), db: Session = Depends(get_db)):
    require_figures_enabled()
    figure = figure_or_404(db, project, figure_id)
    return FigureDetail(
        **FigureRead.model_validate(figure).model_dump(),
        versions=[FigureVersionRead.model_validate(v) for v in figure_store.list_versions(db, figure)],
        task=_latest_task(db, figure),
    )


def _create_chart(db: Session, project: Project, user: User, body: ChartCreate) -> FigureVersion:
    run = db.get(AnalysisRun, body.analysis_run_id)
    if run is None or run.project_id != project.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="That analysis run is not in this project")
    if chart_svg.CHART_FOR_TABLE[body.table] != body.chart:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "chart_not_for_table", "message": f"{body.table} are drawn as: {chart_svg.CHART_FOR_TABLE[body.table]}"},
        )
    if run.id not in analysis_approval.reportable_run_ids(db, project):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "superseded_run", "message": "The current G8 approval does not cover that analysis run"},
        )
    try:
        spec = _chart_spec(run, body.table, body.chart)
    except (chart_svg.ChartError, journal_tables.TableError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "chart_unavailable", "message": str(exc)}) from exc
    actor = audit.user_actor(user)
    figure = Figure(
        id=uuid.uuid4(), project_id=project.id, analysis_run_id=run.id, kind=chart_svg.KIND,
        title=f"{spec['caption']}: {chart_svg.CHART_NAMES[body.chart]}", created_by=actor,
    )
    db.add(figure)
    db.flush()
    version = figure_store.write_chart_version(db, figure, spec, created_by=actor)
    audit.record(
        db, actor=actor, action="figure.version_created", project_id=project.id,
        payload={
            "figure_id": str(figure.id), "number": version.number, "spec_hash": version.spec_hash, "origin": version.origin,
            "analysis_run_id": str(run.id),
        },
    )
    db.commit()
    db.refresh(version)
    return version


@router.post(
    "/figures", response_model=FigureQueued | FigureVersionRead, status_code=status.HTTP_202_ACCEPTED,
    responses={status.HTTP_201_CREATED: {"model": FigureVersionRead, "description": "A statistical chart, drawn at once"}},
)
def request_figure(
    body: Annotated[FigureCreate | ChartCreate, Body(discriminator="kind")],
    response: Response,
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Queue a draft conceptual framework or flowchart from an uploaded paper (plan M8.4). The draft becomes a pending
    suggestion on the new figure; no version is written until a person accepts it. 409 when AI is off for the project.

    A `statistical_chart` is drawn from an analysis run's stored output instead (plan M8.12): no AI is involved, so its
    first version is written at once and returned with 201."""
    require_figures_enabled()
    if isinstance(body, ChartCreate):
        response.status_code = status.HTTP_201_CREATED
        return FigureVersionRead.model_validate(_create_chart(db, project, user, body))
    try:
        ensure_ai_on(project)
    except AIOffError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "ai_off", "message": str(exc)}) from exc
    document = db.get(UploadedDocument, body.uploaded_document_id)
    if document is None or document.project_id != project.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="That uploaded document is not in this project")
    if document.withdrawn_at is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="That uploaded document has been withdrawn")
    _refuse_without_model(project, AiInputs.upload(document.id))
    actor = audit.user_actor(user)
    figure = Figure(
        id=uuid.uuid4(), project_id=project.id, uploaded_document_id=document.id, kind=body.kind,
        title=f"{KIND_TITLES[body.kind]}: {document.filename}"[:200], created_by=actor,
    )
    db.add(figure)
    db.flush()
    task = enqueue_task(
        db, project.id, FIGURE_GENERATE,
        payload={"project_id": str(project.id), "figure_id": str(figure.id), "actor": actor},
        actor=actor,
    )
    audit.record(
        db, actor=actor, action="ai.requested", project_id=project.id,
        payload={"task_id": str(task.id), "action": "generate", "target_kind": "figure", "target_id": str(figure.id)},
    )
    db.commit()
    return FigureQueued(figure_id=figure.id, task_id=task.id, status=task.status.value)


@router.post("/figures/{figure_id}/versions", response_model=FigureVersionRead, status_code=status.HTTP_201_CREATED)
def edit_figure(
    figure_id: uuid.UUID,
    body: FigureVersionCreate,
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Record a person's edit of the figure as version N+1. The spec is validated for the figure's kind (422 with
    the first problem found), and each cited source must be verified (422 `unverified_source`, plan M8.15); nothing is
    written when it is invalid. 409 for a statistical chart."""
    require_figures_enabled()
    figure = figure_or_404(db, project, figure_id)
    _refuse_chart(figure)
    actor = audit.user_actor(user)
    try:
        version = figure_store.write_version(
            db, figure, body.spec, origin=figure_store.ORIGIN_HUMAN_EDITED, created_by=actor
        )
    except figure_sources.UnverifiedSource as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail={"code": figure_sources.CODE, "message": str(exc)}
        ) from exc
    except figure_spec.SpecError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    previous = figure_store.version_by_number(db, figure, version.number - 1) if version.number > 1 else None
    changed = figure_spec.diff(previous.spec_json if previous else {"nodes": [], "edges": []}, version.spec_json)
    audit.record(
        db, actor=actor, action="figure.version_created", project_id=project.id,
        payload={
            "figure_id": str(figure.id), "number": version.number, "spec_hash": version.spec_hash, "origin": version.origin,
            "changes": {key: len(value) for key, value in changed.items()},
        },
    )
    db.commit()
    db.refresh(version)
    return version


def _style(preset: journal_presets.Preset | None) -> dict[str, Any]:
    """A preset sets the font and draws all text at the journal's smallest size, which keeps the figure as narrow as it
    may be."""
    return {} if preset is None else {"font_family": preset.font_family, "font_pt": preset.min_font_pt}


def _graphviz(
    draw: Callable[..., Drawn], figure: Figure, spec: dict[str, Any], *, preset: journal_presets.Preset | None = None,
    width_mm: float | None = None, caption: list[str] | None = None,
) -> Drawn:
    """Draw a spec with `render_svg` or `render_layout`. 422 if the spec cannot be drawn faithfully; 503 with a `code` if
    Graphviz is missing (`figure_renderer_unavailable`) or fails or emits unsafe output (`figure_render_failed`)."""
    style = _style(preset)
    if width_mm is not None:
        style["width_pt"] = width_mm * POINTS_PER_MM
    settings = get_settings()
    with _drawing_errors():
        dot = to_dot(figure.kind, spec, caption=caption or (), **style)
        return draw(dot, dot_path=settings.graphviz_dot_path, timeout_seconds=settings.figure_render_timeout_seconds)


def _render(figure: Figure, spec: dict[str, Any], *, preset: journal_presets.Preset | None = None, **options: Any) -> bytes:
    """The SVG of a spec: a chart is drawn directly, anything else with Graphviz (`_graphviz`)."""
    if figure.kind == chart_svg.KIND:
        return chart_svg.render(spec, **_style(preset))
    return _graphviz(render_svg, figure, spec, preset=preset, **options)


@contextmanager
def _drawing_errors():
    try:
        yield
    except figure_spec.SpecError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "figure_spec_invalid", "message": str(exc)},
        ) from exc
    except RendererUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "figure_renderer_unavailable", "message": str(exc)},
        ) from exc
    except RenderFailed as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "figure_render_failed", "message": str(exc)},
        ) from exc


@router.get("/figures/{figure_id}/versions/{number}/preview.svg")
def preview_figure_version(
    figure_id: uuid.UUID,
    number: int,
    project: Project = Depends(project_access(READ_ROLES)),
    db: Session = Depends(get_db),
):
    """Render one version to SVG with Graphviz. 422 if the stored spec cannot be drawn faithfully; 503 with a
    `code` if Graphviz is missing (`figure_renderer_unavailable`) or fails or emits unsafe output (`figure_render_failed`)."""
    require_figures_enabled()
    figure = figure_or_404(db, project, figure_id)
    version = figure_version_or_404(db, figure, number)
    return Response(content=_render(figure, version.spec_json), media_type="image/svg+xml")


def _with_metadata(svg: bytes, fields: dict[str, str]) -> bytes:
    """Insert a `<metadata>` element as the first child of the root `<svg>`. Graphviz writes the root start tag with no
    `>` inside its attributes, so the first `>` after `<svg` closes it."""
    start = svg.index(b"<svg")
    end = svg.index(b">", start) + 1
    children = "".join(f"<{name}>{escape(value)}</{name}>" for name, value in fields.items())
    return svg[:end] + f"<metadata>{children}</metadata>".encode("utf-8") + svg[end:]


def _load_preset(name: str) -> journal_presets.Preset:
    if name not in journal_presets.available_presets():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "unknown_preset",
                "message": f"There is no figure preset {name!r}. Presets: {', '.join(journal_presets.available_presets())}",
            },
        )
    return journal_presets.load_preset(name)


def _preset_problems(
    svg: bytes, version: FigureVersion, preset: journal_presets.Preset, width_mm: float
) -> tuple[float, list[dict[str, Any]]]:
    """The drawing's width in mm and `manuscript_format`'s findings when it does not fit the journal's column. An SVG has
    no resolution of its own: it meets any, and the export's metadata carries the one the journal asks for."""
    with _drawing_errors():
        drawn = round(svg_width_mm(svg), 1)
    return drawn, manuscript_format.check_figure_specs(
        [{"name": f"version {version.number}", "width_mm": drawn, "dpi": preset.dpi}],
        {"max_width_mm": width_mm, "min_dpi": preset.dpi},
    )


def _refuse_unmet_preset(svg: bytes, version: FigureVersion, preset: journal_presets.Preset, width_mm: float) -> None:
    drawn, problems = _preset_problems(svg, version, preset, width_mm)
    if problems:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "figure_preset_not_met",
                "message": f"The figure is {drawn:g} mm wide; {preset.label} allows {width_mm:g} mm",
                "findings": problems,
            },
        )


def _reference_caption(db: Session, project: Project, spec: dict[str, Any]) -> list[str]:
    references = figure_sources.reference_lines(db, project, spec, citation_style(project.discipline, project.config_json))
    return ["References", *references] if references else []


@router.get("/figures/{figure_id}/versions/{number}/export.svg")
def export_figure_version(
    figure_id: uuid.UUID,
    number: int,
    preset: str | None = Query(default=None, max_length=60),
    column: journal_presets.Column = "double",
    project: Project = Depends(project_access(READ_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Export one version as a downloadable SVG with embedded provenance (plan M8.8). A version with deterministic
    `error` findings is refused: 409 `figure_has_errors` lists them. 409 when the source document was withdrawn; 422
    with a `code` when its text cannot be read; 422 and 503 as for the preview.

    Sources cited by the figure are listed below the drawing in the project's citation style (plan M8.15). `preset` draws
    it for a journal (plan M8.18): 422 `unknown_preset`, and 409 `figure_preset_not_met` when it is wider than the
    journal's `column` allows."""
    require_figures_enabled()
    journal = _load_preset(preset) if preset is not None else None
    figure = figure_or_404(db, project, figure_id)
    version = figure_version_or_404(db, figure, number)
    found, origin = _check(db, project, figure, version.spec_json)
    errors = [finding.as_dict() for finding in found if finding.severity == figure_checks.ERROR]
    if errors:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "figure_has_errors", "findings": errors})
    caption = [] if figure.kind == chart_svg.KIND else _reference_caption(db, project, version.spec_json)
    width_mm = getattr(journal.width_mm, column) if journal is not None else None
    svg = _render(figure, version.spec_json, preset=journal, width_mm=width_mm, caption=caption)
    exported: dict[str, Any] = {}
    if journal is not None:
        _refuse_unmet_preset(svg, version, journal, width_mm)
        exported = {"preset": journal.name, "column": column}
        origin |= {
            **exported, "preset_dpi": str(journal.dpi), "preset_color_mode": journal.color_mode, "preset_source_url": journal.source_url,
        }
    svg = _with_metadata(
        svg,
        {
            "figure_id": str(figure.id),
            "version": str(version.number),
            "origin": version.origin,
            "model_id": version.model_id or "",
            "prompt_version": version.prompt_version or "",
            **origin,
            "exported_at": datetime.now(UTC).isoformat(),
        },
    )
    audit.record(
        db, actor=audit.user_actor(user), action="figure.exported", project_id=project.id,
        payload={"figure_id": str(figure.id), "number": version.number, "spec_hash": version.spec_hash, **exported},
    )
    db.commit()
    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={"Content-Disposition": f'attachment; filename="figure-{figure.id}-v{version.number}.svg"'},
    )


class FigureSubScoreRead(BaseModel):
    name: str
    value: float | None  # what was measured, in the formula's unit; None when it was not measured
    score: float | None  # 0 to 100; None when it was not measured
    formula: str


class FigureQualityRead(BaseModel):
    figure_id: uuid.UUID
    number: int
    preset: str | None
    column: journal_presets.Column | None
    overall: float
    overall_formula: str
    sub_scores: list[FigureSubScoreRead]


@router.get("/figures/{figure_id}/versions/{number}/quality", response_model=FigureQualityRead)
def score_figure_version(
    figure_id: uuid.UUID,
    number: int,
    preset: str | None = Query(default=None, max_length=60),
    column: journal_presets.Column = "double",
    project: Project = Depends(project_access(READ_ROLES)),
    db: Session = Depends(get_db),
):
    """How well one version is supported and drawn, computed now by code; no AI is involved (plan M8.20). Every sub-score
    comes with the measured value and its formula. The compliance sub-score is measured only when a `preset` is named.

    409 `no_elements` for an empty figure, and for a statistical chart; 409 and 422 as for the version's check; 422 and
    503 as for its preview."""
    require_figures_enabled()
    journal = _load_preset(preset) if preset is not None else None
    figure = figure_or_404(db, project, figure_id)
    _refuse_chart(figure)
    version = figure_version_or_404(db, figure, number)
    spec = version.spec_json
    if not spec["nodes"] and not spec["edges"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail={"code": "no_elements", "message": "The figure has no elements to score."}
        )
    findings, _ = _check(db, project, figure, spec)
    _, full = _document_text(db, figure)
    width_mm = getattr(journal.width_mm, column) if journal is not None else None
    with _drawing_errors():
        drawing = figure_quality.measure_drawing(_graphviz(render_layout, figure, spec, preset=journal, width_mm=width_mm))
    fits = None
    if journal is not None:
        # As the export draws it, with the reference list; a list with a source that can't be cited is never exported.
        citable = all(finding.code != figure_sources.CODE for finding in findings)
        caption = _reference_caption(db, project, spec) if citable else []
        svg = _render(figure, spec, preset=journal, width_mm=width_mm, caption=caption)
        fits = not _preset_problems(svg, version, journal, width_mm)[1]
    scores = figure_quality.sub_scores(spec, full, findings, drawing, fits_preset=fits)
    return FigureQualityRead(
        figure_id=figure.id, number=version.number, preset=journal.name if journal else None, column=column if journal else None,
        overall=figure_quality.overall(scores), overall_formula=figure_quality.OVERALL_FORMULA,
        sub_scores=[FigureSubScoreRead(**asdict(score)) for score in scores],
    )


class FigureCheckRead(BaseModel):
    id: uuid.UUID
    status: str
    reason: str | None
    labels: dict[str, str]
    model_id: str | None
    prompt_version: str | None
    created_by: str
    created_at: datetime


class FigureCheckDetail(BaseModel):
    deterministic: list[dict[str, Any]]
    ai: FigureCheckRead | None


def _check_read(check: FigureCheck) -> FigureCheckRead:
    return FigureCheckRead(
        id=check.id, status=check.status, reason=check.reason, labels=dict(check.labels_json or {}),
        model_id=check.model_id, prompt_version=check.prompt_version, created_by=check.created_by,
        created_at=check.created_at,
    )


@router.post("/figures/{figure_id}/versions/{number}/check", response_model=FigureQueued, status_code=status.HTTP_202_ACCEPTED)
def request_figure_check(
    figure_id: uuid.UUID,
    number: int,
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Queue an AI labelling of one figure version against its paper (plan M8.6). The check is stored for a person to
    read; the figure is not changed. 409 when AI is off for the project, and for a statistical chart."""
    require_figures_enabled()
    try:
        ensure_ai_on(project)
    except AIOffError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "ai_off", "message": str(exc)}) from exc
    figure = figure_or_404(db, project, figure_id)
    _refuse_chart(figure)
    version = figure_version_or_404(db, figure, number)
    _refuse_without_model(project, AiInputs.upload(figure.uploaded_document_id))
    actor = audit.user_actor(user)
    task = enqueue_task(
        db, project.id, FIGURE_ACCURACY_CHECK,
        payload={"project_id": str(project.id), "figure_id": str(figure.id), "number": version.number, "actor": actor},
        actor=actor,
    )
    audit.record(
        db, actor=actor, action="ai.requested", project_id=project.id,
        payload={"task_id": str(task.id), "action": "check", "target_kind": "figure", "target_id": str(figure.id)},
    )
    db.commit()
    return FigureQueued(figure_id=figure.id, task_id=task.id, status=task.status.value)


@router.post("/figures/{figure_id}/versions/{number}/correct", response_model=FigureQueued, status_code=status.HTTP_202_ACCEPTED)
def request_figure_correction(
    figure_id: uuid.UUID,
    number: int,
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Queue an AI correction of one figure version whose deterministic checks fail (plan M8.7). The corrected spec is
    stored as a pending suggestion on the figure only if it passes the checks; nothing is accepted automatically. 409 when AI is off,
    and for a statistical chart."""
    require_figures_enabled()
    try:
        ensure_ai_on(project)
    except AIOffError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "ai_off", "message": str(exc)}) from exc
    figure = figure_or_404(db, project, figure_id)
    _refuse_chart(figure)
    version = figure_version_or_404(db, figure, number)
    _refuse_without_model(project, AiInputs.upload(figure.uploaded_document_id))
    actor = audit.user_actor(user)
    task = enqueue_task(
        db, project.id, FIGURE_CORRECT,
        payload={"project_id": str(project.id), "figure_id": str(figure.id), "number": version.number, "actor": actor},
        actor=actor,
    )
    audit.record(
        db, actor=actor, action="ai.requested", project_id=project.id,
        payload={"task_id": str(task.id), "action": "correct", "target_kind": "figure", "target_id": str(figure.id)},
    )
    db.commit()
    return FigureQueued(figure_id=figure.id, task_id=task.id, status=task.status.value)


@router.post("/figures/{figure_id}/edit-requests", response_model=FigureQueued, status_code=status.HTTP_202_ACCEPTED)
def request_figure_edit(
    figure_id: uuid.UUID,
    body: FigureEditRequest,
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Queue a change to the figure's newest version, described in the person's own words (plan M8.11). The changed
    figure is stored as a pending suggestion only if it passes the checks; "ask again" on that suggestion continues from
    it. 409 `stale_base_version` when `base_version` is not the newest version, `ai_locked` for a figure marked "never
    for this item", when AI is off, and for a statistical chart."""
    require_figures_enabled()
    try:
        ensure_ai_on(project)
    except AIOffError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "ai_off", "message": str(exc)}) from exc
    figure = figure_or_404(db, project, figure_id)
    _refuse_chart(figure)
    latest = figure_store.latest_version(db, figure)
    if latest is None or latest.number != body.base_version:
        newest = f"The newest version is {latest.number}" if latest else "This figure has no accepted version yet"
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": STALE, "message": f"{newest}, so version {body.base_version} can't be changed."},
        )
    if is_locked(db, project.id, figure_suggestions.TARGET_KIND, figure.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "ai_locked", "message": "This figure is marked 'never send to AI', so nothing was sent."},
        )
    _, instruction, flags = fence_guidance(body.instruction, MAX_INSTRUCTION_CHARS)
    if not instruction:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "empty_instruction", "message": "Say what should change in the figure."},
        )
    _refuse_without_model(project, edit_inputs(figure))
    actor = audit.user_actor(user)
    task = enqueue_task(
        db, project.id, FIGURE_EDIT,
        payload={
            "project_id": str(project.id), "figure_id": str(figure.id), "number": latest.number, "instruction": instruction,
            "actor": actor,
        },
        actor=actor,
    )
    audit.record(
        db, actor=actor, action="ai.requested", project_id=project.id,
        payload={
            "task_id": str(task.id), "action": "edit", "target_kind": "figure", "target_id": str(figure.id),
            "guidance_flags": list(flags),
        },
    )
    db.commit()
    return FigureQueued(figure_id=figure.id, task_id=task.id, status=task.status.value)


@router.get("/figures/{figure_id}/versions/{number}/check", response_model=FigureCheckDetail)
def get_figure_check(
    figure_id: uuid.UUID,
    number: int,
    project: Project = Depends(project_access(READ_ROLES)),
    db: Session = Depends(get_db),
):
    """The deterministic findings for one version, computed now against the stored spec and the paper's text or the
    chart's analysis run (plan M8.6), and the latest AI check, if any. 409 when the source document was withdrawn; 422
    with a `code` when its text cannot be read."""
    require_figures_enabled()
    figure = figure_or_404(db, project, figure_id)
    version = figure_version_or_404(db, figure, number)
    findings, _ = _check(db, project, figure, version.spec_json)
    latest = db.scalars(
        select(FigureCheck)
        .where(FigureCheck.figure_version_id == version.id)
        .order_by(FigureCheck.created_at.desc())
        .limit(1)
    ).first()
    return FigureCheckDetail(deterministic=[f.as_dict() for f in findings], ai=_check_read(latest) if latest else None)


class FigureSuggestionRead(BaseModel):
    id: uuid.UUID
    action: str | None
    model_id: str | None
    prompt_version: str | None
    base_number: int | None
    proposed: dict[str, Any]
    diff: dict[str, list[str]]


def _figure_suggestion(db: Session, figure: Figure, suggestion_id: uuid.UUID) -> tuple[AiSuggestion, dict[str, Any]]:
    """An AI proposal for this figure and its spec. 404 when it belongs to anything else."""
    suggestion = db.get(AiSuggestion, suggestion_id)
    if (
        suggestion is None
        or suggestion.project_id != figure.project_id
        or suggestion.target_kind != figure_suggestions.TARGET_KIND
        or suggestion.target_id != str(figure.id)
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Figure suggestion not found")
    return suggestion, figure_spec.normalize(json.loads(suggestion.content), figure.kind)


@router.get("/figures/{figure_id}/suggestions/{figure_suggestion_id}", response_model=FigureSuggestionRead)
def get_figure_suggestion(
    figure_id: uuid.UUID,
    figure_suggestion_id: uuid.UUID,
    project: Project = Depends(project_access(READ_ROLES)),
    db: Session = Depends(get_db),
):
    """A pending figure suggestion's proposed spec and its diff from the version it was made from (plan M8.7). The base
    is the version whose spec hash the suggestion records; a generated draft has no base and diffs from an empty figure."""
    require_figures_enabled()
    figure = figure_or_404(db, project, figure_id)
    suggestion, proposed = _figure_suggestion(db, figure, figure_suggestion_id)
    base: dict[str, Any] = {"nodes": [], "edges": []}
    base_number: int | None = None
    if suggestion.input_hash:
        for candidate in figure_store.list_versions(db, figure):
            if candidate.spec_hash == suggestion.input_hash:
                base, base_number = candidate.spec_json, candidate.number
                break
    return FigureSuggestionRead(
        id=suggestion.id, action=suggestion.action, model_id=suggestion.model_id,
        prompt_version=suggestion.prompt_version, base_number=base_number,
        proposed=proposed, diff=figure_spec.diff(base, proposed),
    )


@router.get("/figures/{figure_id}/suggestions/{figure_suggestion_id}/preview.svg")
def preview_figure_suggestion(
    figure_id: uuid.UUID,
    figure_suggestion_id: uuid.UUID,
    project: Project = Depends(project_access(READ_ROLES)),
    db: Session = Depends(get_db),
):
    """Draw a proposal so a person can look at it before deciding (plan M8.10). Writes nothing; 422 and 503 as for a
    version's preview."""
    require_figures_enabled()
    figure = figure_or_404(db, project, figure_id)
    _, proposed = _figure_suggestion(db, figure, figure_suggestion_id)
    return Response(content=_render(figure, proposed), media_type="image/svg+xml")


@router.get("/figures/{figure_id}/suggestions/{figure_suggestion_id}/check", response_model=list[dict[str, Any]])
def check_figure_suggestion(
    figure_id: uuid.UUID,
    figure_suggestion_id: uuid.UUID,
    project: Project = Depends(project_access(READ_ROLES)),
    db: Session = Depends(get_db),
):
    """The deterministic findings for a proposal, computed now against the paper's text (plan M8.10). 409 and 422 as for
    a version's check."""
    require_figures_enabled()
    figure = figure_or_404(db, project, figure_id)
    _, proposed = _figure_suggestion(db, figure, figure_suggestion_id)
    findings, _ = _check(db, project, figure, proposed)
    return [finding.as_dict() for finding in findings]
