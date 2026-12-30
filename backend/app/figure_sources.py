"""Project sources cited by figure elements (plan M8.15, spec 7.3).

The rule is the citation guard's (M1.10.3, `agent/executor.py`): a source counts only while its metadata is verified and
it is not retracted, nor a preprint in a project that takes peer-reviewed work only. It is applied when a version is
written and again on every check and export, because a source can be retracted or lose its verification afterwards.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import figure_spec, manuscript_export
from app.figure_checks import ERROR, Finding, edge_id
from app.models import Project, Source

CODE = "unverified_source"


class UnverifiedSource(figure_spec.SpecError):
    """An element cites a source that cannot be cited. The message names the element and the reason."""


def _elements(spec: dict[str, Any]) -> list[tuple[str, list[str]]]:
    items = [(node["id"], node) for node in spec["nodes"]] + [(edge_id(edge), edge) for edge in spec["edges"]]
    return [(element_id, item["source_ids"]) for element_id, item in items if item.get("source_ids")]


def _load(db: Session, project_id: uuid.UUID, elements: list[tuple[str, list[str]]]) -> dict[str, Source]:
    wanted = {uuid.UUID(source_id) for _, ids in elements for source_id in ids}
    if not wanted:
        return {}
    rows = db.scalars(select(Source).where(Source.project_id == project_id, Source.merged_into.is_(None), Source.id.in_(wanted)))
    return {str(row.id): row for row in rows}


def _problem(source: Source | None, project: Project) -> str | None:
    if source is None:
        return "cites a source that is not in this project"
    flags = source.quality_flags or []
    if "retracted" in flags:
        return f"cites a retracted source: {source.title}"
    if project.peer_reviewed_only and "preprint" in flags:
        return f"cites a preprint, and this project takes peer-reviewed work only: {source.title}"
    if not source.metadata_verified:
        return f"cites a source that has not been verified: {source.title}"
    return None


def findings(db: Session, project: Project, spec: dict[str, Any]) -> list[Finding]:
    """One error per element and source that cannot be cited. `spec` is normalized."""
    elements = _elements(spec)
    sources = _load(db, project.id, elements)
    return [
        Finding(CODE, element_id, ERROR, problem)
        for element_id, ids in elements
        for source_id in ids
        if (problem := _problem(sources.get(source_id), project)) is not None
    ]


def require_citable(db: Session, project_id: uuid.UUID, spec: dict[str, Any]) -> None:
    """Raise `UnverifiedSource` for the first citation that is not allowed. `spec` is normalized."""
    if not _elements(spec):
        return
    problems = findings(db, db.get(Project, project_id), spec)
    if problems:
        raise UnverifiedSource(f"{problems[0].element_id} {problems[0].message}")


def reference_lines(db: Session, project: Project, spec: dict[str, Any], style: str | None) -> list[str]:
    """The reference list of a checked spec in the project's citation style, each source once."""
    elements = _elements(spec)
    sources = _load(db, project.id, elements)
    cited = dict.fromkeys(source_id for _, ids in elements for source_id in ids)
    return manuscript_export.reference_list(
        [manuscript_export.cited_source(sources[source_id]) for source_id in cited], style
    )
