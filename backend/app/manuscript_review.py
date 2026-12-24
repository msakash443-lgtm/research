"""Pure assembly of manuscript review findings (X.210).

The assembler does not call a model, mutate documents, approve sections or rewrite prose. Database-aware
routers provide section reports; this module only orders and summarizes those evidence-backed reports.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def assemble(section_reports: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Return a stable review document from per-section deterministic reports.

    Each report has ``document_id``, ``title`` and optional ``findings``. Findings are copied into document
    order and sorted by kind/subject/message, so repeated requests are reproducible.
    """
    sections = []
    findings = []
    for report in section_reports:
        section = {
            "document_id": str(report["document_id"]),
            "title": str(report.get("title") or ""),
            "findings": sorted(
                [dict(finding) for finding in report.get("findings", [])],
                key=lambda item: (str(item.get("kind", "")), str(item.get("subject", "")), str(item.get("message", ""))),
            ),
        }
        sections.append(section)
        findings.extend({**finding, "document_id": section["document_id"], "document_title": section["title"]}
                        for finding in section["findings"])
    sections.sort(key=lambda item: (item["title"].casefold(), item["document_id"]))
    findings.sort(key=lambda item: (item["document_title"].casefold(), item["kind"], item["subject"], item["message"]))
    return {
        "sections": sections,
        "findings": findings,
        "section_count": len(sections),
        "finding_count": len(findings),
        "ok": not findings,
    }
