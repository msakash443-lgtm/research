"""Project-wide AI controls (X.31.7): the one place that decides whether, and through which model, a project's AI calls run.

Every step that sends project text to a model builds its adapter with `llm_for_project`, so "AI off" and
"local model only" cannot be forgotten by one caller. Off means no project text goes to any AI.

Each caller also says what its prompt contains (`AiInputs`, X.288). Participant data, and anything not yet classified,
goes only to the local model. The rules are checked when the adapter is built and again before every request, so a
setting, classification or item lock changed during a long task still stops the next request.
"""

from __future__ import annotations

import uuid

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.agent.embeddings import OpenAICompatibleEmbeddings
from app.agent.llm import LLMConfigurationError, LLMResponseError, OpenAICompatibleLLM
from app.ai_inputs import AiInputs, holds_participant_data, participant_reason
from app.ai_item_locks import any_locked
from app.config import Settings
from app.database import SessionLocal
from app.llm_usage import ProjectMeter
from app.models import AiInvolvement, AiModelRoute, Project
from app.requester_access import RequesterAccess

AI_OFF_MESSAGE = "AI is turned off for this project, so nothing was sent to a model. A project owner can change this in the project's AI settings."
LOCAL_ROUTE_EMBEDDINGS_MESSAGE = (
    "This project is set to use only the local model, and the embedding model is not covered by that setting, "
    "so no text was sent to it. Change the project's model route to use embeddings."
)


class AIOffError(RuntimeError):
    """The project's AI setting is Off: no project text may be sent to a model."""


class AiInputRefused(LLMConfigurationError):
    """This input may not be sent to the model the call was built for; the call was not made."""


class ExtractionLLM:
    """The dedicated extraction model with one validated fallback, decided per extraction pass.

    A pass is one whole extraction attempt (`begin_pass`; double extraction runs two). It starts on the primary
    model and moves to the fallback only when the primary is unavailable or its answer is empty or invalid:
    either the call fails (`complete_json`) or the caller rejects the answer (`fall_back`). The fallback then runs
    the whole pass again, never part of it. Each pass records which model answered, so a double extraction says
    which of its two passes used the fallback.

    A quota refusal (`LLMQuotaError`) counts as the primary being unavailable and does fall back.
    """

    def __init__(self, primary: OpenAICompatibleLLM, fallback: OpenAICompatibleLLM | None = None):
        self.primary = primary
        self.fallback = fallback
        self.passes: list[dict[str, object]] = []
        self._active = primary

    def begin_pass(self) -> None:
        self._active = self.primary
        self.passes.append({"pass": len(self.passes) + 1, "fallback": False, "reason": None})

    @property
    def model(self) -> str:
        """The model that supplied the latest reply."""
        return self._active.model

    def fall_back(self, reason: str) -> bool:
        """Move the current pass to the fallback model. False when there is none or the pass is already on it."""
        if self.fallback is None or self._active is self.fallback:
            return False
        self._active = self.fallback
        self.passes[-1].update(fallback=True, reason=reason)
        return True

    @property
    def fallback_provenance(self) -> dict[str, object] | None:
        """None when every pass stayed on the primary; otherwise the models and what happened in each pass."""
        if self.fallback is None or not any(entry["fallback"] for entry in self.passes):
            return None
        return {
            "primary_model_id": self.primary.model, "fallback_model_id": self.fallback.model,
            "passes": [{**entry, "model_id": (self.fallback if entry["fallback"] else self.primary).model} for entry in self.passes],
        }

    def complete_json(self, *args, **kwargs):
        if not self.passes:
            self.begin_pass()
        try:
            return self._active.complete_json(*args, **kwargs)
        except LLMResponseError as exc:
            if not self.fall_back(type(exc).__name__):
                raise
            return self.fallback.complete_json(*args, **kwargs)


def ensure_ai_on(project: Project) -> None:
    if project.ai_involvement == AiInvolvement.off:
        raise AIOffError(AI_OFF_MESSAGE)


def ensure_embeddings_allowed(project: Project) -> None:
    """Embedding calls send source text to `EMBEDDING_*`, which has no local-only variant: refuse on Off or a local route."""
    ensure_ai_on(project)
    if project.ai_model_route == AiModelRoute.local:
        raise AIOffError(LOCAL_ROUTE_EMBEDDINGS_MESSAGE)


def _participant_reason(project: Project, inputs: AiInputs) -> str | None:
    with SessionLocal() as db:
        return participant_reason(db, project, inputs)


def _refusal(db: Session, settings: Settings, project_id: uuid.UUID, inputs: AiInputs, *, standard: bool) -> str | None:
    """Why the next request may not be sent under the project's current settings, classifications and locks."""
    project = db.get(Project, project_id)
    if project is None:
        return "The project no longer exists, so nothing further was sent."
    if project.ai_involvement == AiInvolvement.off:
        return AI_OFF_MESSAGE
    if standard and project.ai_model_route == AiModelRoute.local:
        return "The project was switched to the local model only, so nothing further was sent. Ask again to use the local model."
    if standard and settings.participant_data_requires_local_model and (reason := participant_reason(db, project, inputs)):
        return f"{reason} Nothing further was sent. Ask again to use the local model."
    if any_locked(db, project_id, inputs.items):
        return "This item is marked 'never send to AI', so nothing further was sent."
    return None


def _meter(
    settings: Settings, project: Project, inputs: AiInputs, *, purpose: str, standard: bool,
    run_id: uuid.UUID | None = None, requester: RequesterAccess | None = None,
) -> ProjectMeter:
    """The project's meter, which also rechecks the requester and the input rules before every request.
    `standard` says whether the adapter may reach a third-party service."""
    project_id = project.id

    def before_send() -> None:
        if requester is not None:
            requester.before_send()
        with SessionLocal() as db:
            refusal = _refusal(db, settings, project_id, inputs, standard=standard)
        if refusal:
            raise AiInputRefused(refusal)

    return ProjectMeter(
        project_id, settings, purpose=purpose, run_id=run_id, budget_override=project.token_budget_override,
        before_send=before_send,
    )


def web_retrieval_block_reason(db: Session, project: Project, settings: Settings) -> str | None:
    if project.ai_model_route == AiModelRoute.local:
        return (
            "Web retrieval is unavailable for local-model-only projects because it sends the question "
            "to external search services. Run without web retrieval."
        )
    if settings.participant_data_requires_local_model and holds_participant_data(db, project):
        return (
            "Web retrieval is unavailable because this project holds participant data and web retrieval sends the "
            "question to external search services. Run without web retrieval."
        )
    return None


def require_ai_on(project: Project, *, embeddings: bool = False) -> None:
    """For request handlers: refuse with 409 (the project's setting is the conflict) instead of queueing work that would only fail."""
    try:
        (ensure_embeddings_allowed if embeddings else ensure_ai_on)(project)
    except AIOffError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


def llm_for_project(
    settings: Settings, project: Project, *, purpose: str, inputs: AiInputs, run_id: uuid.UUID | None = None,
    requester: RequesterAccess | None = None,
) -> OpenAICompatibleLLM:
    """The model adapter for one of this project's AI steps, metered against the project's token budget.

    Raises `AIOffError` when the project's AI is Off, and `LLMConfigurationError` when the project's route or its
    `inputs` need the local model and none is configured (never a silent fallback to the third-party model).
    Other standard-route calls always use the configured API model only. Queued work passes its `requester`, who is
    rechecked before every request.
    """
    ensure_ai_on(project)

    def meter(*, standard: bool) -> ProjectMeter:
        return _meter(settings, project, inputs, purpose=purpose, standard=standard, run_id=run_id, requester=requester)

    if project.ai_model_route == AiModelRoute.local:
        return OpenAICompatibleLLM.local(settings, meter=meter(standard=False))
    reason = _participant_reason(project, inputs)
    if reason is None:
        return OpenAICompatibleLLM(settings, meter=meter(standard=True))
    has_local = bool(settings.local_llm_api_base_url and settings.local_llm_model)
    if settings.participant_data_requires_local_model and not has_local:
        raise LLMConfigurationError(
            f"{reason} Its text may go only to a local model, and none is configured, so nothing was sent. "
            "An administrator can set LOCAL_LLM_API_BASE_URL and LOCAL_LLM_MODEL."
        )
    return OpenAICompatibleLLM.for_participant_data(settings, meter=meter(standard=not has_local))


def extraction_llm_for_project(
    settings: Settings, project: Project, *, inputs: AiInputs, requester: RequesterAccess
) -> ExtractionLLM | OpenAICompatibleLLM:
    """Dedicated local extraction route; standard-route projects retain their configured provider."""
    if project.ai_model_route != AiModelRoute.local or not settings.extraction_local_llm_model:
        return llm_for_project(settings, project, purpose="extraction", inputs=inputs, requester=requester)
    ensure_ai_on(project)
    meter = _meter(settings, project, inputs, purpose="extraction", standard=False, requester=requester)
    if not settings.local_llm_api_base_url:
        return OpenAICompatibleLLM.local(settings, meter=meter)
    def model(name: str) -> OpenAICompatibleLLM:
        return OpenAICompatibleLLM(
            settings, api_key=settings.local_llm_api_key, api_base_url=settings.local_llm_api_base_url,
            model=name, timeout_seconds=settings.local_llm_timeout_seconds, require_api_key=False,
            allow_local_quota_fallback=False, meter=meter,
        )
    primary = model(settings.extraction_local_llm_model)
    fallback = model(settings.extraction_local_llm_fallback_model) if settings.extraction_local_llm_fallback_model else None
    return ExtractionLLM(primary, fallback)


def participant_llm_for_project(
    settings: Settings, project: Project, *, purpose: str, run_id: uuid.UUID | None = None
) -> OpenAICompatibleLLM:
    """The model adapter for prompts that contain participant data: the local endpoint only, metered.

    Raises `AIOffError` when the project's AI is Off and `LLMConfigurationError` when no local model is configured
    and the deployment requires one for participant data (never a silent fallback to the third-party model).
    """
    ensure_ai_on(project)
    meter = ProjectMeter(project.id, settings, purpose=purpose, run_id=run_id, budget_override=project.token_budget_override)
    return OpenAICompatibleLLM.for_participant_data(settings, meter=meter)


def embedder_for_project(
    settings: Settings, project: Project, *, purpose: str, inputs: AiInputs, requester: RequesterAccess | None = None
) -> OpenAICompatibleEmbeddings:
    """The embedding adapter for one of this project's AI steps, metered against its token budget.

    Raises `AIOffError` when the project's AI is Off or routed to the local model only, or its `inputs` need the
    local model: embeddings have no local-only variant, so no text may be sent.
    """
    ensure_embeddings_allowed(project)
    if settings.participant_data_requires_local_model and (reason := _participant_reason(project, inputs)):
        raise AIOffError(
            f"{reason} Its text may go only to a local model, and the embedding model is not covered by that rule, "
            "so no text was sent to it."
        )
    meter = _meter(settings, project, inputs, purpose=purpose, standard=True, requester=requester)
    return OpenAICompatibleEmbeddings(settings, meter=meter)
