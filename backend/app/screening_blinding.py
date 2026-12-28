"""Who may see the AI's screening judgment on a record (X.224, X.298.3, X.335).

One rule, for every role and in single and dual-screen projects alike: a person sees what the AI said about a record
only while they have their own current title/abstract decision on it. Taking the decision back hides it again. The
audit trail, the seed check, the auto-exclude audit sample and the replication package all ask this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import ARRAY, ColumnElement, Text, all_, and_, any_, func, literal, or_, select
from sqlalchemy.orm import Session

from app.models import AiSuggestion, AuditEvent, Project, SeedCheckRun
from app.screening import decided_keys
from app.screening_suggestions import STAGE as PRESCREEN_STAGE
from app.screening_suggestions import TARGET_KIND as SCREENING_TARGET

# Audit events that state or imply the AI's judgment on the source they name.
AI_JUDGMENT_ACTIONS = frozenset({
    "screening.ai_suggested", "screening.ai_failed", "screening.autoexclude_sampled", "screening.autoexclude_reviewed",
})
SEED_CHECK_ACTION = "screening.seed_check_run"


@dataclass(frozen=True)
class JudgmentView:
    """What one person may see in one project, as ids in text form."""

    decided_sources: frozenset[str]
    hidden_suggestions: frozenset[str]
    hidden_seed_runs: frozenset[str]


def undecided_entries(entries: list[dict[str, Any]], decided_sources: frozenset[str]) -> list[dict[str, Any]]:
    """The seed-check entries that hold an AI answer (or why it was rejected) on a record not decided yet. The run's
    summary counts those answers, so one such entry withholds the whole run."""
    return [e for e in entries if ("decision" in e or "reason" in e) and e["source_id"] not in decided_sources]


def decided_sources(db: Session, project: Project, viewer: str) -> frozenset[str]:
    return frozenset(str(source_id) for source_id, stage in decided_keys(db, project, viewer) if stage == PRESCREEN_STAGE)


def judgment_view(db: Session, project: Project, viewer: str) -> JudgmentView:
    decided = decided_sources(db, project, viewer)
    suggestions = db.execute(
        select(AiSuggestion.id, AiSuggestion.target_id)
        .where(AiSuggestion.project_id == project.id, AiSuggestion.target_kind == SCREENING_TARGET)
    )
    runs = db.execute(select(SeedCheckRun.id, SeedCheckRun.entries).where(SeedCheckRun.project_id == project.id))
    return JudgmentView(
        decided_sources=decided,
        hidden_suggestions=frozenset(str(suggestion_id) for suggestion_id, target_id in suggestions if target_id not in decided),
        hidden_seed_runs=frozenset(str(run_id) for run_id, entries in runs if undecided_entries(entries, decided)),
    )


def visible_events(view: JudgmentView) -> ColumnElement[bool]:
    """The audit events this person may see. A person's decision made from a suggestion repeats it, so events that name
    a hidden suggestion are withheld too."""

    def payload(key: str) -> ColumnElement[str]:
        return func.coalesce(AuditEvent.payload_json[key].as_string(), "")

    def ids(values: frozenset[str]) -> ColumnElement[Any]:
        return literal(list(values), ARRAY(Text))  # one bind parameter, however many ids

    hidden_suggestions = ids(view.hidden_suggestions)
    return and_(
        or_(AuditEvent.action.not_in(AI_JUDGMENT_ACTIONS), payload("source_id") == any_(ids(view.decided_sources))),
        or_(AuditEvent.action != SEED_CHECK_ACTION, payload("run_id") != all_(ids(view.hidden_seed_runs))),
        payload("suggestion_id") != all_(hidden_suggestions),
        payload("from_suggestion_id") != all_(hidden_suggestions),
    )
