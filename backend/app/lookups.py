"""Shared "row in this project or 404" lookups for routers (X.69.1, X.69.2)."""

from __future__ import annotations

import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import figure_store
from app.config import get_settings
from app.models import Document, Figure, FigureVersion, Project, Source


def project_document_or_404(db: Session, project: Project, document_id: uuid.UUID) -> Document:
    document = db.get(Document, document_id)
    if document is None or document.project_id != project.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    return document


def live_source_or_404(db: Session, project: Project, source_id: uuid.UUID) -> Source:
    """A source of this project that has not been merged into another one."""
    source = db.scalar(select(Source).where(Source.id == source_id, Source.project_id == project.id, Source.merged_into.is_(None)))
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found")
    return source


def require_figures_enabled() -> None:
    if not get_settings().research_figures_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Research figures are not enabled")


def figure_or_404(db: Session, project: Project, figure_id: uuid.UUID) -> Figure:
    figure = figure_store.get_figure(db, project.id, figure_id)
    if figure is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Figure not found")
    return figure


def figure_version_or_404(db: Session, figure: Figure, number: int) -> FigureVersion:
    version = figure_store.version_by_number(db, figure, number)
    if version is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Figure version not found")
    return version
