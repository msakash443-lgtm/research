"""Project-wide AI controls (X.31.7): the one place that decides whether, and through which model, a project's AI calls run.

Every step that sends project text to a model builds its adapter with `llm_for_project`, so "AI off" and
"local model only" cannot be forgotten by one caller. Off means no project text goes to any AI.
"""

from __future__ import annotations

import uuid

from fastapi import HTTPException, status

from app.agent.llm import OpenAICompatibleLLM
from app.config import Settings
from app.llm_usage import ProjectMeter
from app.models import AiInvolvement, AiModelRoute, Project

AI_OFF_MESSAGE = "AI is turned off for this project, so nothing was sent to a model. A project owner can change this in the project's AI settings."
LOCAL_ROUTE_EMBEDDINGS_MESSAGE = (
    "This project is set to use only the local model, and the embedding model is not covered by that setting, "
    "so no text was sent to it. Change the project's model route to use embeddings."
)


class AIOffError(RuntimeError):
    """The project's AI setting is Off: no project text may be sent to a model."""


class ExtractionLLM:
    """Use the dedicated extraction model; retry the whole model attempt on a validated fallback only."""

    def __init__(self, primary: OpenAICompatibleLLM, fallback: OpenAICompatibleLLM | None = None):
        self.primary = primary
        self.fallback = fallback
        self.fallback_used = False
        self.fallback_error: str | None = None
        self._active = primary

    @property
    def _model(self) -> str:
        return self._active.model

    @property
    def fallback_provenance(self) -> dict[str, str] | None:
        if not self.fallback_used or self.fallback is None:
            return None
        return {"primary_model_id": self.primary.model, "fallback_model_id": self.fallback.model,
                "reason": self.fallback_error or "primary_failed"}

    def complete_json(self, *args, **kwargs):
        try:
            self._active = self.primary
            return self.primary.complete_json(*args, **kwargs)
        except Exception as exc:
            from app.agent.llm import LLMSchemaError, LLMResponseError
            if self.fallback is None or not isinstance(exc, (LLMResponseError, LLMSchemaError)):
                raise
            self.fallback_used = True
            self.fallback_error = type(exc).__name__
            self._active = self.fallback
            return self.fallback.complete_json(*args, **kwargs)


def ensure_ai_on(project: Project) -> None:
    if project.ai_involvement == AiInvolvement.off:
        raise AIOffError(AI_OFF_MESSAGE)


def ensure_embeddings_allowed(project: Project) -> None:
    """Embedding calls send source text to `EMBEDDING_*`, which has no local-only variant: refuse on Off or a local route."""
    ensure_ai_on(project)
    if project.ai_model_route == AiModelRoute.local:
        raise AIOffError(LOCAL_ROUTE_EMBEDDINGS_MESSAGE)


def require_ai_on(project: Project, *, embeddings: bool = False) -> None:
    """For request handlers: refuse with 409 (the project's setting is the conflict) instead of queueing work that would only fail."""
    try:
        (ensure_embeddings_allowed if embeddings else ensure_ai_on)(project)
    except AIOffError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


def llm_for_project(settings: Settings, project: Project, *, purpose: str, run_id: uuid.UUID | None = None) -> OpenAICompatibleLLM:
    """The model adapter for one of this project's AI steps, metered against the project's token budget.

    Raises `AIOffError` when the project's AI is Off, and `LLMConfigurationError` when the project is routed to
    the local model and none is configured (never a silent fallback to the third-party model). Standard-route
    calls always use the configured API model only.
    """
    ensure_ai_on(project)
    meter = ProjectMeter(project.id, settings, purpose=purpose, run_id=run_id, budget_override=project.token_budget_override)
    if project.ai_model_route == AiModelRoute.local:
        return OpenAICompatibleLLM.local(settings, meter=meter)
    return OpenAICompatibleLLM(settings, meter=meter)


def extraction_llm_for_project(settings: Settings, project: Project) -> ExtractionLLM | OpenAICompatibleLLM:
    """Dedicated local extraction route; standard-route projects retain their configured provider."""
    if project.ai_model_route != AiModelRoute.local or not settings.extraction_local_llm_model:
        return llm_for_project(settings, project, purpose="extraction")
    ensure_ai_on(project)
    meter = ProjectMeter(project.id, settings, purpose="extraction", budget_override=project.token_budget_override)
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
