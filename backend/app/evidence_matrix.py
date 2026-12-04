"""Read-only papers by schema fields view of the project's current extractions."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from urllib.parse import quote, urlsplit
from xml.sax.saxutils import escape

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import fulltext_coverage
from app.dedupe import doi_key
from app.extraction_schema import schema_version
from app.models import Extraction, Project, Task, TaskStatus
from app.project_schemas import resolve
from app.screening import included_sources, rows_for_stage
from app.source_flags import PREPRINT_LABEL, is_preprint
from app.thematic_clusters import clusterable_sources


def original_url(source) -> str | None:
    """Where a reader can open the paper itself (X.63(b)): its DOI, else its http(s) page; never the stored PDF."""
    doi = doi_key(source.doi)
    if doi:
        return "https://doi.org/" + quote(doi, safe="/:()<>;")
    parts = urlsplit((source.url or "").strip())
    return source.url.strip() if parts.scheme in ("http", "https") and parts.netloc else None


def _version_number(stored: str) -> int:
    try:
        return int(stored.rpartition("@")[2])
    except ValueError:
        return 0


def build(db: Session, project: Project, name: str = "default") -> dict:
    """Papers by fields view. Extractions made under an older version of the same schema name stay in the
    view (a bumped schema must not hide existing human work); their cells are read by field key, and each
    paper reports the `extraction_schema_version` it actually came from."""
    schema = resolve(db, project.id, name)
    version = schema_version(schema)
    task_rows = db.scalars(select(Task).where(Task.project_id == project.id, Task.type.in_(("fulltext_fetch", "ai_extraction")))).all()
    tasks_by_source = {}
    for task in task_rows:
        payload = task.payload or {}
        source_key = str(payload.get("source_id") or "")
        if not source_key:
            continue
        task_schema = payload.get("schema_name")
        if task.type == "ai_extraction" and task_schema != name:
            continue
        key = (source_key, task_schema if task.type == "ai_extraction" else None)
        previous = tasks_by_source.get(key)
        rank = (task.status in {TaskStatus.queued, TaskStatus.running, TaskStatus.blocked, TaskStatus.paused},
                task.updated_at or task.created_at, str(task.id))
        previous_rank = (
            previous is not None and previous.status in {TaskStatus.queued, TaskStatus.running, TaskStatus.blocked, TaskStatus.paused},
            previous.updated_at or previous.created_at, str(previous.id),
        ) if previous is not None else None
        if previous is None or rank > previous_rank:
            tasks_by_source[key] = task
    active = {TaskStatus.queued, TaskStatus.running, TaskStatus.blocked, TaskStatus.paused}

    def task_for(source_id, has_pdf):
        """The extraction task for this schema; failing that the PDF fetch, but only while it is still working or
        when there is no stored PDF. A finished or failed fetch says nothing about extraction once a PDF is stored
        (a manual upload after a failed OA fetch must not show the fetch error as an extraction failure)."""
        extraction = tasks_by_source.get((str(source_id), name)) if has_pdf else None
        if extraction is not None:
            return extraction
        fetch = tasks_by_source.get((str(source_id), None))
        if has_pdf and fetch is not None and fetch.status not in active:
            return None
        return fetch
    same_schema = Extraction.schema_version.startswith(name + "@", autoescape=True)
    screening_rows = rows_for_stage(db, project, "title_abstract")
    screening_rows.update(rows_for_stage(db, project, "full_text"))
    if screening_rows:
        included_ids = {source.id for source in included_sources(db, project)}
        extracted_ids = {
            row.source_id for row in db.scalars(select(Extraction).where(
                Extraction.project_id == project.id, same_schema
            ))
        }
        source_rows = [
            source for source in clusterable_sources(db, project)
            if source.id in included_ids or source.id in extracted_ids
        ]
    else:
        source_rows = clusterable_sources(db, project)
    sources = {source.id: source for source in source_rows}
    chosen = {}
    for row in db.scalars(select(Extraction).where(
        Extraction.project_id == project.id, same_schema
    )):
        if row.source_id not in sources:
            continue
        previous = chosen.get(row.source_id)
        rank = lambda item: (
            item.verified_by_human, item.schema_version == version, _version_number(item.schema_version),
            item.updated_at or item.created_at, str(item.id),
        )
        if previous is None or rank(row) > rank(previous):
            chosen[row.source_id] = row
    papers = []
    for source_id, source in sources.items():
        row = chosen.get(source_id)
        task = task_for(source_id, bool(source.fulltext_path))
        link = original_url(source)
        cells = {}
        for field in schema.fields:
            value = (row.fields_json or {}).get(field.key) if row else None
            span = (row.evidence_spans or {}).get(field.key) or {} if row else {}
            cells[field.key] = {
                "value": value, "status": "not_extracted" if row is None else "absent" if value is None else (
                    "checked" if row.verified_by_human else "matched"
                ),
                "quote": span.get("quote"), "page": span.get("page"), "section": span.get("section"),
                "original_url": link,
                "source_text_url": (
                    f"/api/projects/{project.id}/evidence-matrix/{row.id}/fields/{field.key}/source-text"
                    if row and value is not None else None
                ),
            }
        papers.append({
            "source_id": str(source_id), "title": source.title, "coverage": fulltext_coverage.coverage(source),
            "publication_status": PREPRINT_LABEL if is_preprint(source) else None,
            "peer_reviewed_only_excluded": bool(project.peer_reviewed_only and is_preprint(source)),
            "extraction_id": str(row.id) if row else None,
            "extraction_schema_version": row.schema_version if row else None,
            "verified_by_human": row.verified_by_human if row else False,
            "extracted_by": row.extracted_by if row else None,
            "model_id": row.model_id if row else None,
            "prompt_version": row.prompt_version if row else None,
            "created_at": row.created_at.isoformat() if row else None,
            "task_id": str(task.id) if task else None,
            "task_status": task.status.value if task else None,
            "task_error": task.error if task and task.status == TaskStatus.failed else None,
            "task_type": task.type if task else None,
            "cells": cells,
        })
    papers.sort(key=lambda paper: (paper["title"].casefold(), paper["source_id"]))
    return {
        "schema_version": version, "schema_label": schema.label,
        "fields": [{"key": field.key, "description": field.description, "critical": field.critical}
                   for field in schema.fields],
        "papers": papers,
    }


def _safe(value) -> str:
    text = "" if value is None else (json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value))
    return "'" + text if re.match(r"^\s*[=+@\-\t\r]", text) else text


def tabular(matrix: dict) -> tuple[list[str], list[list[str]]]:
    headers = ["source_id", "title", "extraction_id", "schema_version", "verified_by_human"]
    for field in matrix["fields"]:
        headers.extend(f"{field['key']}_{part}" for part in ("value", "status", "quote", "page", "section"))
    rows = []
    for paper in matrix["papers"]:
        row = [paper["source_id"], paper["title"], paper["extraction_id"],
               paper.get("extraction_schema_version") or matrix["schema_version"], str(paper["verified_by_human"]).lower()]
        for field in matrix["fields"]:
            cell = paper["cells"][field["key"]]
            row.extend(_safe(cell[part]) for part in ("value", "status", "quote", "page", "section"))
        rows.append([_safe(value) for value in row])
    return headers, rows


def csv_bytes(matrix: dict) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    headers, rows = tabular(matrix)
    writer.writerow(headers)
    writer.writerows(rows)
    return ("\ufeff" + output.getvalue()).encode("utf-8")


def xlsx_bytes(matrix: dict) -> bytes:
    """Small XLSX with inline strings; all user data remains text, never formulas."""
    headers, rows = tabular(matrix)
    def cell(value: str) -> str:
        valid = "".join(char for char in value if char in "\t\n\r" or 0x20 <= ord(char) <= 0xD7FF
                        or 0xE000 <= ord(char) <= 0xFFFD or 0x10000 <= ord(char) <= 0x10FFFF)
        return f'<c t="inlineStr"><is><t xml:space="preserve">{escape(valid)}</t></is></c>'
    sheet = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
    for index, row in enumerate([headers, *rows], 1):
        sheet += f'<row r="{index}">' + "".join(cell(value) for value in row) + '</row>'
    sheet += '</sheetData></worksheet>'
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        archive.writestr('_rels/.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        archive.writestr('xl/workbook.xml', '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Evidence" sheetId="1" r:id="rId1"/></sheets></workbook>')
        archive.writestr('xl/_rels/workbook.xml.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        archive.writestr('xl/worksheets/sheet1.xml', sheet)
    return output.getvalue()
