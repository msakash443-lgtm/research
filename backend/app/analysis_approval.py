"""Which analysis runs count under the current G8 approval (X.296, spec 5.9 and 8).

A formal run records the G8 approval it was made under (`AnalysisRun.g8_approved_at`). A re-entry resets G8, so the next
approval has another time and the earlier runs stop counting; they stay on record. Research types that never lock an
analysis plan have no such approval, and there every stored run counts.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AnalysisPlan, AnalysisRun, Gate, GateCode, GateStatus, PreregisteredAnalysis, Project, ProjectStage, RobustnessCheck,
)
from app.stage_order import chain


class NotApproved(ValueError):
    """G8 does not currently cover this analysis. The message says what to do."""


def needs_g8(project: Project) -> bool:
    return ProjectStage.plan_locked in chain(project)


def g8_approved_at(db: Session, project_id: uuid.UUID) -> datetime | None:
    """When the approval in force was given, or None while G8 is not approved. Identifies that approval."""
    return db.scalar(
        select(Gate.decided_at).where(
            Gate.project_id == project_id, Gate.code == GateCode.G8, Gate.status == GateStatus.approved
        )
    )


def require_approval(db: Session, project: Project) -> datetime | None:
    """The approval in force, or None if this research type has no G8. Raises `NotApproved` if it is missing."""
    if not needs_g8(project):
        return None
    approved_at = g8_approved_at(db, project.id)
    if approved_at is None:
        raise NotApproved("Gate G8 must be approved by a person before this analysis can run.")
    return approved_at


def require_approved_plan(db: Session, project: Project, plan: AnalysisPlan) -> datetime | None:
    """As `require_approval`, and the approval must cover `plan`: the bound plan of a pre-registered study, otherwise
    one that was locked when G8 was approved (robustness checks lock their own plans afterwards)."""
    approved_at = require_approval(db, project)
    if approved_at is None:
        return None
    registration = db.get(PreregisteredAnalysis, project.id)
    if registration is not None:
        covered = plan.id == registration.bound_plan_id
    else:
        covered = plan.locked_at is not None and plan.locked_at <= approved_at
    if not covered:
        raise NotApproved("Gate G8 did not approve this plan, so it can't be run as the formal analysis.")
    return approved_at


def current_runs(db: Session, project: Project) -> list[AnalysisRun]:
    """The runs G9 may rest on, oldest first."""
    query = select(AnalysisRun).where(AnalysisRun.project_id == project.id)
    if needs_g8(project):
        approved_at = g8_approved_at(db, project.id)
        if approved_at is None:
            return []
        query = query.where(AnalysisRun.g8_approved_at == approved_at)
    return list(db.scalars(query.order_by(AnalysisRun.created_at)))


def reportable_run_ids(db: Session, project: Project) -> set[uuid.UUID]:
    """The runs a manuscript may take numbers from (X.332): the current ones and the robustness variants compared with them."""
    current = {run.id for run in current_runs(db, project)}
    variants = db.scalars(
        select(RobustnessCheck.compare_run_id).where(
            RobustnessCheck.base_run_id.in_(current), RobustnessCheck.compare_run_id.is_not(None)
        )
    )
    return current | set(variants)
