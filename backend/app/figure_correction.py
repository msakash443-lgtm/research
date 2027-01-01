"""Correction of a figure version that fails its deterministic checks (plan M8.7). Pure: no DB, no network.

The model's corrected spec is accepted for storage only when `check_figure` reports no ERROR-severity finding.
"""

from __future__ import annotations

import json
from typing import Any

from app import figure_checks
from app.untrusted_text import Cleaned, clean_untrusted

PROMPT = ("figure_correction", 1)
CODE = "correction_still_invalid"
MAX_SPEC_CHARS = 24_000
MAX_MESSAGE_CHARS = 500


class CorrectionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def render_spec(spec: dict[str, Any]) -> Cleaned:
    """The spec as cleaned model-facing JSON. Cited sources are left out: the model may not cite, so `keep_sources`
    puts them back on its reply."""
    shown = {
        key: [{name: value for name, value in item.items() if name != "source_ids"} for item in items]
        for key, items in spec.items()
    }
    return clean_untrusted(json.dumps(shown, sort_keys=True), MAX_SPEC_CHARS)


def draft(spec: dict[str, Any], findings: list[figure_checks.Finding]) -> str:
    """Render the draft and deterministic findings as cleaned model-facing text."""
    lines = [render_spec(spec).text, "", "Checks it fails:"]
    if not findings:
        lines.append("none")
    for finding in findings:
        element_id = clean_untrusted(str(finding.element_id or ""), 200).text
        message = clean_untrusted(finding.message, MAX_MESSAGE_CHARS).text
        lines.append(f"- {finding.code} ({element_id}): {message}")
    return "\n".join(lines)


def keep_sources(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """`after` with the sources a person cited in `before`, on every node and edge that is still there. An edge is the
    same one if it links the same nodes in the same way; its label decides only between several of those."""

    def with_sources(item: dict[str, Any], matches: list[dict[str, Any]]) -> dict[str, Any]:
        sources = matches[0].get("source_ids") if len(matches) == 1 else None
        return {**item, "source_ids": list(sources)} if sources else item

    def same_edges(edge: dict[str, Any]) -> list[dict[str, Any]]:
        matches = [old for old in before["edges"] if all(old[key] == edge[key] for key in ("from", "to", "kind"))]
        return matches if len(matches) < 2 else [old for old in matches if old["label"] == edge["label"]]

    return {
        "nodes": [with_sources(node, [old for old in before["nodes"] if old["id"] == node["id"]]) for node in after["nodes"]],
        "edges": [with_sources(edge, same_edges(edge)) for edge in after["edges"]],
    }


def verify(spec: dict[str, Any], full: Any, kind: str) -> None:
    """Raise `CorrectionError` unless the corrected spec has no ERROR-severity finding against the paper's text."""
    errors = [
        finding for finding in figure_checks.check_figure(spec, full, kind)
        if finding.severity == figure_checks.ERROR
    ]
    if errors:
        codes = ", ".join(sorted({finding.code for finding in errors}))
        raise CorrectionError(CODE, f"corrected figure still fails checks: {codes}")
