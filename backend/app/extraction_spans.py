"""Verify extraction evidence against the stored source full text (M3.4)."""

from __future__ import annotations

from typing import Any

from app.fulltext import FullText


def correct_locations(fulltext: FullText, evidence: dict[str, Any]) -> dict[str, Any]:
    """AI evidence with a wrong page or section corrected when the quote can only be in one place (X.351).

    A span is corrected only when its quote is not at the cited location and occurs on exactly one page. The corrected
    span keeps what the model cited under `cited_by_model`. Anything else is returned unchanged, so
    `check_evidence_spans` still rejects a quote that is not in the paper, or that could be on several pages.
    Never use this for evidence a person entered: their mistake is theirs to fix.
    """
    corrected = dict(evidence)
    for field, span in evidence.items():
        cited = {"page": span["page"], "section": span["section"]}
        if fulltext.find_quote(span["quote"], **cited):
            continue
        matches = fulltext.find_quote(span["quote"])
        pages = {number for match in matches for number in match.pages}
        if len(pages) != 1:
            continue
        sections = {match.section.title if match.section else None for match in matches}
        corrected[field] = {
            "quote": span["quote"], "page": pages.pop(),
            "section": sections.pop() if len(sections) == 1 else None, "cited_by_model": cited,
        }
    return corrected


def check_evidence_spans(
    fulltext: FullText,
    fields: dict[str, Any],
    evidence: dict[str, Any],
) -> list[str]:
    """Return field-specific errors for claims without a matching cited span.

    Any future human-verification path (M3.6) must call this against the
    source's stored PDF before setting ``verified_by_human``. Current extraction
    write paths call it before persistence and always store unverified rows.
    """
    problems = []
    for field, value in fields.items():
        if value is None:
            continue
        span = evidence.get(field)
        if not isinstance(span, dict):
            # Shape errors are reported by check_extraction; keep this guard so
            # callers cannot accidentally persist unchecked evidence.
            problems.append(f"{field}: no verifiable evidence span")
            continue
        matches = fulltext.find_quote(
            span["quote"], page=span.get("page"), section=span.get("section")
        )
        if not matches:
            anchor = []
            if span.get("page") is not None:
                anchor.append(f"page {span['page']}")
            if span.get("section") is not None:
                anchor.append(f"section {span['section']!r}")
            location = f" at cited {' and '.join(anchor)}" if anchor else ""
            problems.append(f"{field}: quote does not appear verbatim{location} in the stored source")
    return problems
