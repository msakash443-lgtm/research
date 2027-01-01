"""Changing a figure by typed instruction (plan M8.11).

Two ways in, one step behind both (`_edit`):
- the `figure_edit` task proposes a change to the figure's newest version;
- "ask again" on any pending figure suggestion (`suggestion_store.PRODUCERS["figure"]`) proposes a change to that
  suggestion, so a conversation is a chain of suggestions linked by `parent_id`.

Each answer is a pending suggestion that a person accepts or not. It is stored only when it passes the deterministic
checks with no ERROR finding. A proposal always starts from the newest version: when a person saves another one first,
the request is refused as stale. A refused or failed request writes an `ai.failed` audit event with a stable code and
no text, and stores nothing.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app import audit, figure_correction, figure_generation, figure_spec, figure_store, figure_suggestions, suggestion_store
from app.agent.llm import LLMConfigurationError, LLMResponseError
from app.ai_controls import AIOffError, llm_for_project
from app.ai_inputs import AiInputs
from app.ai_item_locks import is_locked
from app.config import get_settings
from app.database import SessionLocal
from app.figure_generation import FigureGenerationError
from app.fulltext import FullTextError
from app.models import AiSuggestion, Figure, Project, UploadedDocument
from app.prompt_registry import load_prompt
from app.requester_access import RequesterAccess, RequesterAccessLost
from app.task_registry import ClaimedTask, PermanentTaskError
from app.uploaded_documents import error_code
from app.workspace_ai_task import _record_failure

PRODUCER = "figure_edit"
ACTION = "edit"
ASK_AGAIN_ACTION = "ask_again"  # audited apart, so its failure is not taken for the failure of a queued edit
PURPOSE = "figure_edit"
MAX_INSTRUCTION_CHARS = 2_000
STALE = "stale_base_version"

# Module-level (name, version) constant: the evaluation rule (evals/baselines.py) finds prompts by this.
FIGURE_EDIT_PROMPT = ("figure_edit", 1)


class EditRefused(Exception):
    """No proposal was made. `code` is the stable audit code and `status_code` the HTTP answer to "ask again"."""

    def __init__(self, code: str, message: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class Edited:
    content: str
    model_id: str
    prompt_ref: str
    input_chars: int


def edit_inputs(figure: Figure) -> AiInputs:
    """What the prompt is made of. The person's own words make it project text, which is routed at least as strictly as
    the uploaded document: an upload that may hold participant data keeps all of the project's text on the local model."""
    return AiInputs.project_text((figure_suggestions.TARGET_KIND, figure.id))


def _require_newest(db: Session, figure: Figure, base_hash: str | None) -> None:
    """`base_hash` is the spec hash of the version a proposal starts from; None for a first draft, before any version."""
    latest = figure_store.latest_version(db, figure)
    if (latest.spec_hash if latest else None) != base_hash:
        raise EditRefused(STALE, "The figure has a newer version than this request was made from. Ask again on that one.", 409)


def _edit(
    db: Session, project: Project, figure: Figure, base: dict[str, Any], base_hash: str | None, request: str,
    requester: RequesterAccess,
) -> Edited:
    """The figure after the requested change, or `EditRefused`. `base` is a normalized spec; `request` is the fenced
    instruction. On return the project row is locked until the caller commits (`RequesterAccess.before_save`)."""
    settings = get_settings()
    _require_newest(db, figure, base_hash)
    if is_locked(db, project.id, figure_suggestions.TARGET_KIND, figure.id):
        raise EditRefused("ai_locked", "This figure is marked 'never send to AI', so nothing was sent.", 409)
    document = db.get(UploadedDocument, figure.uploaded_document_id)
    if document is None or document.withdrawn_at is not None:
        raise EditRefused("document_withdrawn", "The document this figure was drawn from was withdrawn.", 409)
    try:
        full = figure_store.document_full_text(settings, document)
    except FullTextError as exc:
        raise EditRefused(error_code(exc), str(exc), 422) from exc
    shown = figure_correction.render_spec(base)
    if shown.truncated:
        raise EditRefused("figure_too_large", "This figure is too large to send to the AI whole. Edit it by hand.", 422)

    prompt = load_prompt(*FIGURE_EDIT_PROMPT)
    fenced = figure_generation.fence(figure_generation.passages(full, figure.kind))
    try:
        llm = llm_for_project(settings, project, purpose=PURPOSE, inputs=edit_inputs(figure), requester=requester)
        reply = llm.complete_json(
            prompt.system,
            prompt.render_user(document=fenced.block, figure=shown.text, request=request),
            figure_spec.schema(figure.kind),
        )
        spec = figure_generation.check_reply(reply, full, kind=figure.kind, system=prompt.system, nonce=fenced.nonce)
        figure_correction.verify(spec, full, figure.kind)
    except AIOffError as exc:
        raise EditRefused("ai_off", str(exc), 409) from exc
    except LLMConfigurationError as exc:
        raise EditRefused("llm_not_configured", str(exc), 503) from exc
    except LLMResponseError as exc:
        raise EditRefused("llm_response_invalid", "The AI service could not be reached, or its answer could not be used.", 502) from exc
    except FigureGenerationError as exc:
        raise EditRefused(exc.code, f"The AI's answer was refused: {exc}. Nothing was changed.", 502) from exc
    except figure_correction.CorrectionError as exc:
        raise EditRefused("edit_invalid", "The figure would have errors after that change, so it was not proposed.", 502) from exc
    spec = figure_correction.keep_sources(base, spec)
    if spec == base:
        raise EditRefused("edit_no_change", "The AI changed nothing. Describe a change to this figure's elements or links.", 422)

    requester.before_save(db)
    _require_newest(db, figure, base_hash)  # a person may have saved a version while the model was answering
    return Edited(json.dumps(spec, sort_keys=True), llm.model, prompt.ref, len(fenced.block) + len(shown.text) + len(request))


def scrub_figure_edit_payload(payload: dict) -> dict:
    """The payload kept once the task has ended, without the person's text; a stored suggestion keeps it as `guidance`."""
    return {key: value for key, value in payload.items() if key != "instruction"}


def run_figure_edit(payload: dict, task: ClaimedTask) -> None:
    """The body of the `figure_edit` task. Raises `PermanentTaskError` on any refusal or failure."""
    try:
        project_id = uuid.UUID(str(payload["project_id"]))
        figure_id = uuid.UUID(str(payload["figure_id"]))
        number = int(payload["number"])
        instruction = str(payload["instruction"])
        actor = str(payload.get("actor") or audit.SYSTEM_WORKER)
    except (KeyError, ValueError, TypeError) as exc:
        raise PermanentTaskError("A figure_edit task needs project_id, figure_id, number and instruction.") from exc

    requester = RequesterAccess(project_id, actor, PURPOSE)
    with SessionLocal() as db:
        project = requester.open_project(db)
        figure = db.get(Figure, figure_id)
        if figure is None or figure.project_id != project.id:
            raise PermanentTaskError("The figure for this request no longer exists.")
        version = figure_store.version_by_number(db, figure, number)
        if version is None:
            raise PermanentTaskError("The figure version for this request no longer exists.")
        request, guidance, _ = suggestion_store.fence_guidance(instruction, MAX_INSTRUCTION_CHARS)
        try:
            edited = _edit(db, project, figure, version.spec_json, version.spec_hash, request, requester)
        except EditRefused as exc:
            _record_failure(db, project, actor, ACTION, exc.code, target_kind=figure_suggestions.TARGET_KIND, target_id=str(figure_id))
            raise PermanentTaskError(f"figure edit stopped: {exc.code}") from exc

        task.ensure_owned(db)
        suggestion = suggestion_store.create_suggestion(
            db,
            project_id=project.id,
            target_kind=figure_suggestions.TARGET_KIND,
            target_id=str(figure.id),
            target_field="spec",
            content=edited.content,
            model_id=edited.model_id,
            prompt_version=edited.prompt_ref,
            producing_agent=PRODUCER,
            action=ACTION,
            guidance=guidance,
            input_hash=version.spec_hash,
            input_chars=edited.input_chars,
            parent_id=version.suggestion_id,
        )
        audit.record(
            db, actor=actor, action="ai.proposed", project_id=project.id,
            payload={
                "action": ACTION, "target_kind": figure_suggestions.TARGET_KIND, "target_id": str(figure.id),
                "suggestion_id": str(suggestion.id), "proposed": 1,
            },
            model_id=edited.model_id, prompt_version=edited.prompt_ref,
        )
        task.finish(db)
        db.commit()


def _ask_again(db: Session, previous: AiSuggestion, request: str, actor: str) -> suggestion_store.Produced:
    """The suggestion after one more change. It keeps the version the thread started from, so its diff shows everything
    accepting it would change."""
    project = db.get(Project, previous.project_id)
    figure = db.get(Figure, uuid.UUID(previous.target_id))
    base = figure_spec.normalize(json.loads(previous.content), figure.kind)
    base_hash = previous.input_hash
    try:
        edited = _edit(db, project, figure, base, base_hash, request, RequesterAccess(project.id, actor, PURPOSE))
    except EditRefused as exc:
        _record_failure(
            db, project, actor, ASK_AGAIN_ACTION, exc.code,
            target_kind=figure_suggestions.TARGET_KIND, target_id=previous.target_id,
        )
        raise suggestion_store.ProducerRefused(exc.code, exc.message, exc.status_code) from exc
    except RequesterAccessLost as exc:  # already recorded
        raise suggestion_store.ProducerRefused("requester_access_lost", str(exc), 409) from exc
    return suggestion_store.Produced(
        content=edited.content, model_id=edited.model_id, prompt_version=edited.prompt_ref, producing_agent=PRODUCER,
        action=ACTION, input_hash=base_hash, input_chars=edited.input_chars,
    )


suggestion_store.PRODUCERS[figure_suggestions.TARGET_KIND] = _ask_again
