"""Pre-collection analysis requirements follow the project's frozen stage order."""

from app import analysis_plan, stage_order
from app.models import PreregisteredAnalysis, Project, ProjectStage


def required(project: Project) -> bool:
    stages = stage_order.chain(project)
    lock, collect = ProjectStage.plan_locked, ProjectStage.data_collected
    return lock in stages and collect in stages and stages.index(lock) < stages.index(collect)


def digest(spec: dict) -> str:
    return analysis_plan.sha256_hex(analysis_plan.canonical({"spec": spec, "environment": analysis_plan.ENVIRONMENT}))


def intact(row: PreregisteredAnalysis | None) -> bool:
    return row is not None and row.spec_sha256 == digest(row.spec_json)
