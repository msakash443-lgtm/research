"""How well a figure version is supported and drawn (plan M8.20). Pure: a spec, the paper's text, the deterministic
findings and Graphviz's layout go in, numbers come out. No AI, no database, no network.

Every sub-score is 0 to 100 and carries the measured value and the formula that turns it into the score. The crossings
and colours are read from the drawing itself (`figure_render.render_layout`), so they describe what a reader sees.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Any

from app import figure_checks
from app.figure_render import RenderFailed
from app.fulltext import FullText

ERROR_COST = 25
WARNING_COST = 10
SHORT_LABEL = 30
LONG_LABEL = 80
TEXT_CONTRAST = 4.5  # WCAG 2.2 AA, success criterion 1.4.3 (text)
LINE_CONTRAST = 3.0  # WCAG 2.2 AA, success criterion 1.4.11 (graphics)
_CURVE_STEPS = 7

OVERALL_FORMULA = "mean of the sub-scores that were measured"

Point = tuple[float, float]


@dataclass(frozen=True)
class Drawing:
    crossings: int
    crossing_pairs: int  # pairs of links that share no element, so that could cross
    text_contrast: float | None  # the lowest ratio of any text to what is behind it; None without text
    line_contrast: float | None  # the same for outlines and links


@dataclass(frozen=True)
class SubScore:
    name: str
    value: float | None
    score: float | None
    formula: str


def sub_scores(
    spec: dict[str, Any], full: FullText, findings: list[figure_checks.Finding], drawing: Drawing, *, fits_preset: bool | None,
) -> list[SubScore]:
    """`spec` is normalized and has at least one element. `fits_preset` is None when no journal preset was chosen."""
    elements = [*spec["nodes"], *spec["edges"]]
    coverage = 100 * sum(_supported(item, full) for item in elements) / len(elements)
    errors = sum(finding.severity == figure_checks.ERROR for finding in findings)
    warnings = sum(finding.severity == figure_checks.WARNING for finding in findings)
    labels = [len(item["label"]) for item in elements if item["label"]]
    length = sum(labels) / len(labels) if labels else 0.0
    too_long = (length - SHORT_LABEL) / (LONG_LABEL - SHORT_LABEL)
    crossed = drawing.crossings / drawing.crossing_pairs if drawing.crossing_pairs else 0.0
    return [
        _sub("evidence_coverage", coverage, coverage,
             "100 × elements and links with at least one quote and every quote found in the document ÷ all elements and links"),
        _sub("errors", errors, 100 - ERROR_COST * errors, f"100 − {ERROR_COST} × error findings, at least 0"),
        _sub("warnings", warnings, 100 - WARNING_COST * warnings, f"100 − {WARNING_COST} × warning findings, at least 0"),
        _sub("label_length", length, 100 * (1 - too_long),
             f"mean label length in characters: 100 up to {SHORT_LABEL}, falling evenly to 0 at {LONG_LABEL}"),
        _sub("edge_crossings", drawing.crossings, 100 * (1 - crossed),
             "100 × (1 − pairs of links that cross ÷ pairs of links that share no element)"),
        _contrast("text_contrast", drawing.text_contrast, TEXT_CONTRAST, "text"),
        _contrast("line_contrast", drawing.line_contrast, LINE_CONTRAST, "outlines and links"),
        _sub("preset_compliance", None if fits_preset is None else int(fits_preset), None if fits_preset is None else 100 * fits_preset,
             "100 if the figure fits the chosen journal preset's column, otherwise 0; not measured without a preset"),
    ]


def overall(scores: list[SubScore]) -> float:
    measured = [item.score for item in scores if item.score is not None]
    return round(sum(measured) / len(measured), 1)


def _sub(name: str, value: float | None, score: float | None, formula: str) -> SubScore:
    return SubScore(
        name, None if value is None else round(value, 2), None if score is None else round(min(100.0, max(0.0, score)), 1), formula
    )


def _contrast(name: str, ratio: float | None, needed: float, what: str) -> SubScore:
    # Rounded down, so a ratio just below the limit is not shown as meeting it.
    value = None if ratio is None else int(ratio * 100) / 100
    return _sub(name, value, None if ratio is None else 100 * ratio / needed,
                f"100 × lowest WCAG contrast ratio of the {what} ÷ {needed:g}, at most 100")


def _supported(item: dict[str, Any], full: FullText) -> bool:
    return bool(item["evidence"]) and all(full.find_quote(evidence["quote"]) for evidence in item["evidence"])


# --- The drawing, as `dot -Tjson` reports it: every object lists the operations that draw it, in order.


def measure_drawing(layout: dict[str, Any]) -> Drawing:
    links = layout.get("edges", [])
    lines = [_polyline(link) for link in links]
    apart = [
        (one, other) for one, other in combinations(range(len(links)), 2)
        if not {links[one]["tail"], links[one]["head"]} & {links[other]["tail"], links[other]["head"]}
    ]
    text, line = _contrasts(layout)
    return Drawing(sum(_cross(lines[one], lines[other]) for one, other in apart), len(apart), text, line)


def _polyline(link: dict[str, Any]) -> list[Point]:
    """The link's Bézier curve as short straight segments."""
    points = next((op["points"] for op in link.get("_draw_", []) if op["op"] in "bB"), None)
    if points is None:
        raise RenderFailed("Graphviz's layout does not say where a link is drawn")
    out: list[Point] = [tuple(points[0])]
    for start in range(0, len(points) - 3, 3):
        p0, p1, p2, p3 = points[start:start + 4]
        for step in range(1, _CURVE_STEPS + 1):
            t = step / _CURVE_STEPS
            a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t ** 2, t ** 3
            out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return out


def _cross(one: list[Point], other: list[Point]) -> bool:
    segments = [pair for pair in zip(one, one[1:]) if _near(pair, other)]
    if not segments:
        return False
    return any(_segments_cross(*first, *second) for second in zip(other, other[1:]) if _near(second, one) for first in segments)


def _near(segment: tuple[Point, Point], line: list[Point]) -> bool:
    """Whether the segment's bounding box meets the line's: a cheap way to skip most of the work."""
    return all(
        min(a, b) <= max(point[axis] for point in line) and max(a, b) >= min(point[axis] for point in line)
        for axis, (a, b) in enumerate(zip(*segment))
    )


def _segments_cross(a: Point, b: Point, c: Point, d: Point) -> bool:
    # A point exactly on the other line counts as lying on one fixed side, so a crossing at a joint is still found.
    return _left(a, b, c) != _left(a, b, d) and _left(c, d, a) != _left(c, d, b)


def _left(a: Point, b: Point, p: Point) -> bool:
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) > 0


def _contrasts(layout: dict[str, Any]) -> tuple[float | None, float | None]:
    page = _painted(layout.get("_draw_", []), "#ffffff")
    text = _ink(layout.get("_ldraw_", []), "T", page)
    line: list[float] = []
    for item in layout.get("objects", []):
        behind = _painted(item.get("_draw_", []), page)
        text += _ink(item.get("_ldraw_", []), "T", behind)
        line += _ink(item.get("_draw_", []), "pPeE", page)
    for link in layout.get("edges", []):
        text += _ink(link.get("_ldraw_", []), "T", page)
        line += _ink(link.get("_draw_", []), "bB", page)
    return min(text, default=None), min(line, default=None)


def _painted(operations: list[dict[str, Any]], behind: str) -> str:
    """The colour of the last filled shape, or `behind` when nothing is filled."""
    fill = "#000000"
    for op in operations:
        if op["op"] == "C":
            fill = _color(op)
        elif op["op"] in "PE" and not _transparent(fill):
            behind = fill
    return behind


def _ink(operations: list[dict[str, Any]], kinds: str, behind: str) -> list[float]:
    """The contrast with `behind` of everything of these kinds that is drawn in the pen colour."""
    pen, out = "#000000", []
    for op in operations:
        if op["op"] == "c":
            pen = _color(op)
        elif op["op"] in kinds and not _transparent(pen):
            out.append(contrast(pen, behind))
    return out


def _color(op: dict[str, Any]) -> str:
    color = op.get("color", "")
    if len(color) not in (7, 9) or not color.startswith("#"):
        raise RenderFailed("Graphviz's layout has a colour that can't be read")
    return color


def _transparent(color: str) -> bool:
    return color[7:] == "00"


def contrast(one: str, other: str) -> float:
    """The WCAG contrast ratio of two `#rrggbb` colours: 1 (the same) to 21 (black on white)."""
    lighter, darker = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def _luminance(color: str) -> float:
    channels = (int(color[start:start + 2], 16) / 255 for start in (1, 3, 5))
    red, green, blue = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue
