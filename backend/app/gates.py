"""Who may decide each human gate, and gate bootstrap for new projects.

Policy (agreed 2026-10-03): scientific-direction and content gates can be decided by an
owner or a supervisor; the commitments that lock the study or go out under the authors'
names (ethics/design G7, analysis plan G8, final sign-off G11) need an owner.
"""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import audit
from app.models import Gate, GateCode, GateStatus, Project, ProjectRole, ProjectStage, Task, TaskStatus
from app.stage_order import chain as stage_chain, gate_order
from app.task_registry import REQUIRED_GATES
OWNER_OR_SUPERVISOR = frozenset({ProjectRole.owner, ProjectRole.supervisor})
OWNER_ONLY = frozenset({ProjectRole.owner})

GATE_APPROVER_ROLES: dict[GateCode, frozenset[ProjectRole]] = {
    GateCode.G1: OWNER_OR_SUPERVISOR,
    GateCode.G2: OWNER_OR_SUPERVISOR,
    GateCode.G3: OWNER_OR_SUPERVISOR,
    GateCode.G4: OWNER_OR_SUPERVISOR,
    GateCode.G5: OWNER_OR_SUPERVISOR,
    GateCode.G6: OWNER_OR_SUPERVISOR,
    GateCode.G7: OWNER_ONLY,
    GateCode.G8: OWNER_ONLY,
    GateCode.G9: OWNER_OR_SUPERVISOR,
    GateCode.G10: OWNER_OR_SUPERVISOR,
    GateCode.G11: OWNER_ONLY,
}


def required_roles(code: GateCode) -> frozenset[ProjectRole]:
    return GATE_APPROVER_ROLES[code]


def new_gates() -> list[Gate]:
    """All eleven gates, pending, for a project that is being created."""
    return [Gate(code=code) for code in GateCode]


def ensure_gates(db: Session, project: Project) -> list[Gate]:
    """The project's active gates in workflow order, creating any that are missing."""
    active_codes = gate_order(GATE_STAGES, project)
    existing = {g.code: g for g in db.scalars(select(Gate).where(Gate.project_id == project.id))}
    missing = [code for code in active_codes if code not in existing]
    if missing:
        try:
            with db.begin_nested():
                db.add_all(Gate(project_id=project.id, code=code) for code in missing)
        except IntegrityError:
            pass
        existing = {g.code: g for g in db.scalars(select(Gate).where(Gate.project_id == project.id))}
    return [existing[code] for code in active_codes]


def gate_is_approved(db: Session, project_id, code: GateCode) -> bool:
    """True only if a person has approved this gate. A missing gate row counts as not approved."""
    return db.scalar(select(Gate.status).where(Gate.project_id == project_id, Gate.code == code)) == GateStatus.approved


# ---- ordering and reopening (M0.5.10, Decisions log 2026-10-07) ------------------------------------



def pending_earlier_gates(gates: list[Gate], code: GateCode, project: Project) -> list[GateCode]:
    """Gates before `code` in the project's own chain that are not yet approved."""
    status = {g.code: g.status for g in gates}
    order = gate_order(GATE_STAGES, project)
    return [c for c in order[: order.index(code)] if status.get(c) != GateStatus.approved]


def approved_later_gates(gates: list[Gate], code: GateCode, project: Project) -> list[GateCode]:
    """Gates after `code` in the project's own chain that are already approved."""
    status = {g.code: g.status for g in gates}
    order = gate_order(GATE_STAGES, project)
    return [c for c in order[order.index(code) + 1 :] if status.get(c) == GateStatus.approved]


def reblock_tasks_for_gate(db: Session, project_id, code: GateCode, actor: str) -> int:
    """A reopened gate holds its tasks again: queued tasks of a type that needs `code` go back to `blocked`.

    A task already running finishes its attempt (it was released by a then-valid approval); if it is
    retried, the worker's claim-time gate check blocks it. The caller commits.
    """
    types = [task_type for task_type, gate in REQUIRED_GATES.items() if gate == code]
    if not types:
        return 0
    queued_ids = db.scalars(
        select(Task.id).where(Task.project_id == project_id, Task.status == TaskStatus.queued, Task.type.in_(types))
    ).all()
    # Conditional write: a worker may claim a task after it was read above; only a still-queued task is held.
    blocked_ids = []
    for task_id in queued_ids:
        written = db.execute(
            update(Task)
            .where(Task.id == task_id, Task.status == TaskStatus.queued)
            .values(status=TaskStatus.blocked, blocked_by_gate=code)
            .execution_options(synchronize_session=False)
        ).rowcount
        if written == 1:
            blocked_ids.append(task_id)
    if blocked_ids:
        audit.record(
            db, actor=actor, action="task.blocked", project_id=project_id,
            payload={"gate": code.value, "blocked": len(blocked_ids), "task_ids": [str(t) for t in blocked_ids], "via": "gate.reopened"},
        )
    return len(blocked_ids)


def _release_blocked(db: Session, project_id, code: GateCode, actor: str, **audit_extra) -> int:
    """Queue the tasks still blocked on `code` when the database writes, and audit exactly those."""
    released = db.scalars(
        update(Task)
        .where(Task.project_id == project_id, Task.status == TaskStatus.blocked, Task.blocked_by_gate == code)
        .values(status=TaskStatus.queued, blocked_by_gate=None, run_after=None)
        .returning(Task.id)
        .execution_options(synchronize_session=False)
    ).all()
    if released:
        audit.record(
            db, actor=actor, action="task.released", project_id=project_id,
            payload={"gate": code.value, "released": len(released), "task_ids": [str(t) for t in released], **audit_extra},
        )
    return len(released)


def release_tasks_for_gate(db: Session, project_id, code: GateCode, actor: str) -> int:
    """Queue the tasks that were waiting on `code`. Called by `decide_gate` right after a person approves it.

    Nothing else may call this: a blocked task is released by a human approval and nothing
    else (plan rule 21). The caller commits.
    """
    return _release_blocked(db, project_id, code, actor)


def release_tasks_for_approved_gates(db: Session) -> int:
    """Worker sweep: queue blocked tasks whose gate a person has *already* approved.

    This approves nothing. It only heals the race where a task was blocked just as its gate
    was being approved (so `decide_gate` found nothing to release). The caller commits.
    """
    stuck = db.execute(
        select(Task.project_id, Task.blocked_by_gate)
        .join(Gate, (Gate.project_id == Task.project_id) & (Gate.code == Task.blocked_by_gate))
        .where(Task.status == TaskStatus.blocked, Gate.status == GateStatus.approved)
        .distinct()
    ).all()
    released = 0
    for project_id, code in stuck:
        # Gate decisions, reopening and re-entry hold the project row, so the approval read next stays in place
        # until this commits.
        db.execute(select(Project.id).where(Project.id == project_id).with_for_update(read=True, key_share=True))
        if gate_is_approved(db, project_id, code):
            released += _release_blocked(db, project_id, code, audit.SYSTEM_WORKER, via="sweep")
    return released


# The stage each gate completes (spec Appendix C: SCOPED(G1) -> SEARCH_PLANNED(G2) -> ... -> SUBMISSION_READY(G11)).
# A project that is *at* a stage has passed that stage's gate; going back before the stage voids the approval.
GATE_STAGES: dict[GateCode, ProjectStage] = {
    GateCode.G1: ProjectStage.scoped,
    GateCode.G2: ProjectStage.search_planned,
    GateCode.G3: ProjectStage.screened,
    GateCode.G4: ProjectStage.extracted,
    GateCode.G5: ProjectStage.gaps_selected,
    GateCode.G6: ProjectStage.framework,
    GateCode.G7: ProjectStage.design_approved,
    GateCode.G8: ProjectStage.plan_locked,
    GateCode.G9: ProjectStage.analyzed,
    GateCode.G10: ProjectStage.drafted,
    GateCode.G11: ProjectStage.submission_ready,
}

GATE_ORDER: list[GateCode] = gate_order(GATE_STAGES)
