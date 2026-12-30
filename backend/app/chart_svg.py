"""Statistical charts (plan M8.12, spec 5.9.4): a chart spec from a stored analysis run, and its SVG.

Pure: no database, no model, nothing recomputed. `build_spec` copies the numbers of one `AnalysisRun.output_json`
unchanged, after `journal_tables.build_tables` has accepted that output, and takes the printed labels from the same
table. `render` draws the spec; every number in the drawing comes from it.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from typing import Any

from app import journal_tables

KIND = "statistical_chart"
BAR = "bar"
HEATMAP = "heatmap"
CHART_FOR_TABLE = {"descriptives": BAR, "correlations": HEATMAP}
CHART_NAMES = {BAR: "bar chart", HEATMAP: "heatmap"}

DEFAULT_FONT_PT = 9.0
_CHAR = 0.6  # widest usual glyph width of a sans-serif font, in ems: enough room for any label without measuring fonts
_PLOT_HEIGHT = 180.0
_NOT_XML = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_NEGATIVE, _POSITIVE = (67, 147, 195), (214, 96, 77)  # r = -1 and r = 1; both keep black text above 4.5:1


class ChartError(ValueError):
    """The run has no such table, the chart does not fit the table, or its numbers cannot be drawn."""


def build_spec(output: Any, *, run_id: str, output_sha256: str | None, table: str, chart: str) -> dict[str, Any]:
    """The chart spec for one table of a run's output. Raises `ChartError`, or `journal_tables.TableError` when the
    output is not usable."""
    if CHART_FOR_TABLE.get(table) != chart:
        raise ChartError(f"A {table} table is drawn as a {CHART_FOR_TABLE.get(table)} chart, not {chart}.")
    tables = journal_tables.build_tables(output)
    if table not in tables:
        raise ChartError(f"This analysis run has no {table}.")
    built = tables[table]
    spec: dict[str, Any] = {
        "analysis_run_id": run_id, "output_sha256": output_sha256, "table": table, "chart": chart, "caption": built["caption"],
    }
    if chart == BAR:
        spec["bars"] = [
            {"variable": row[0], "n": int(stats["n"]), "mean": stats["mean"], "sd": stats.get("sd"), "mean_label": row[2], "sd_label": row[3]}
            for stats, row in zip(output[table].values(), built["rows"], strict=True)
        ]
        _bar_range(spec["bars"])
        return spec
    variables = built["columns"][1:]
    recorded = {(pair["a"], pair["b"]): pair["r"] for pair in output[table]}
    spec["variables"] = variables
    spec["cells"] = [
        {"row": row, "column": column, "r": recorded.get((column, row), recorded.get((row, column))), "label": built["rows"][i][j + 1]}
        for i, row in enumerate(variables)
        for j, column in enumerate(variables[:i])
    ]
    return spec


def render(spec: dict[str, Any], *, font_family: str = "Helvetica", font_pt: float = DEFAULT_FONT_PT) -> bytes:
    """The chart as SVG. One user unit is one point, so the width can be compared with a journal's column."""
    draw = _bars if spec["chart"] == BAR else _heatmap
    canvas = _Canvas(font_family, font_pt)
    draw(canvas, spec)
    return canvas.svg(f"{spec['caption']}, {CHART_NAMES[spec['chart']]}")


class _Canvas:
    def __init__(self, font_family: str, font_pt: float) -> None:
        self.font = font_pt
        self.root = ET.Element("svg", {"xmlns": "http://www.w3.org/2000/svg", "font-family": font_family, "font-size": _n(font_pt)})
        self.width = self.height = 0.0

    def room(self, text: str) -> float:
        return len(text) * _CHAR * self.font

    def text(self, x: float, y: float, value: str, *, anchor: str = "middle", rotate: bool = False) -> None:
        attributes = {"x": _n(x), "y": _n(y), "text-anchor": anchor}
        if rotate:
            attributes["transform"] = f"rotate(-90 {_n(x)} {_n(y)})"
        ET.SubElement(self.root, "text", attributes).text = _clean(value)

    def line(self, x1: float, y1: float, x2: float, y2: float, stroke: str = "#000000") -> None:
        ET.SubElement(self.root, "line", {"x1": _n(x1), "y1": _n(y1), "x2": _n(x2), "y2": _n(y2), "stroke": stroke, "stroke-width": "0.75"})

    def rect(self, x: float, y: float, width: float, height: float, fill: str, title: str) -> None:
        node = ET.SubElement(self.root, "rect", {
            "x": _n(x), "y": _n(y), "width": _n(width), "height": _n(height), "fill": fill, "stroke": "#000000", "stroke-width": "0.5",
        })
        ET.SubElement(node, "title").text = _clean(title)

    def svg(self, label: str) -> bytes:
        self.root.attrib.update({
            "width": f"{_n(self.width)}pt", "height": f"{_n(self.height)}pt", "viewBox": f"0 0 {_n(self.width)} {_n(self.height)}",
            "role": "img", "aria-label": label,
        })
        return ET.tostring(self.root, encoding="utf-8")


def _n(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _clean(text: str) -> str:
    """Column names come from a data file; a character XML cannot hold is shown as the replacement character."""
    return _NOT_XML.sub("\ufffd", text)


def _bar_range(bars: list[dict[str, Any]]) -> tuple[float, float]:
    """The axis range: zero, every mean and every error bar."""
    ends = [0.0]
    for bar in bars:
        sd = bar["sd"] or 0.0
        ends += [bar["mean"] - sd, bar["mean"] + sd]
    low, high = min(ends), max(ends)
    if not high - low < 1e300:
        raise ChartError("The means and standard deviations are too large to draw.")
    return (low, high) if high - low > 1e-300 else (0.0, 1.0)


def _ticks(low: float, high: float) -> list[float]:
    """Round tick values covering low to high, about five of them."""
    rough = (high - low) / 5
    power = 10.0 ** math.floor(math.log10(rough))
    step = next(factor * power for factor in (1, 2, 5, 10) if factor * power >= rough * (1 - 1e-9))
    first, last = math.floor(low / step), math.ceil(high / step)
    return [index * step for index in range(first, last + 1)]


def _bars(canvas: _Canvas, spec: dict[str, Any]) -> None:
    font, bars = canvas.font, spec["bars"]
    ticks = _ticks(*_bar_range(bars))
    tick_labels = [f"{tick:.6g}" for tick in ticks]
    value_labels = [f"{bar['mean_label']} ({bar['sd_label']})" for bar in bars]
    names = [f"{bar['variable']} (n = {bar['n']})" for bar in bars]
    note = "Bars: mean. Error bars: 1 SD either side."

    slot = max(4 * font, *(canvas.room(label) + font for label in value_labels))
    left = max(canvas.room(label) for label in tick_labels) + 3 * font
    top = 2 * font
    bottom = top + _PLOT_HEIGHT
    canvas.width = max(left + slot * len(bars) + font, canvas.room(note) + 2 * font)
    names_height = max(canvas.room(name) for name in names)
    canvas.height = bottom + names_height + 3.5 * font

    low, high = ticks[0], ticks[-1]

    def y(value: float) -> float:
        return bottom - (value - low) / (high - low) * _PLOT_HEIGHT

    right = left + slot * len(bars)
    for tick, label in zip(ticks, tick_labels, strict=True):
        canvas.line(left - font / 3, y(tick), left, y(tick))
        canvas.text(left - font / 2, y(tick) + font / 3, label, anchor="end")
    canvas.line(left, top, left, bottom)
    canvas.text(font, (top + bottom) / 2, "Mean", rotate=True)
    for index, (bar, value_label, name) in enumerate(zip(bars, value_labels, names, strict=True)):
        middle = left + slot * (index + 0.5)
        mean, sd = bar["mean"], bar["sd"]
        canvas.rect(
            middle - slot * 0.3, min(y(mean), y(0)), slot * 0.6, abs(y(mean) - y(0)), "#9ecae1",
            f"{bar['variable']}: n = {bar['n']}, M = {mean!r}, SD = {'not recorded' if sd is None else repr(sd)}",
        )
        upper = max(mean, 0)
        if sd is not None:
            upper = max(upper, mean + sd)
            canvas.line(middle, y(mean - sd), middle, y(mean + sd))
            for end in (mean - sd, mean + sd):
                canvas.line(middle - font / 2, y(end), middle + font / 2, y(end))
        canvas.text(middle, y(upper) - font / 3, value_label)
        canvas.text(middle + font / 3, bottom + font / 2, name, anchor="end", rotate=True)
    canvas.line(left, y(0), right, y(0))
    canvas.text(font, canvas.height - font, note, anchor="start")


def _heatmap(canvas: _Canvas, spec: dict[str, Any]) -> None:
    font, variables = canvas.font, spec["variables"]
    size = 4 * font
    names = max(canvas.room(name) for name in variables)
    left, top = names + 1.5 * font, font
    bottom = top + size * len(variables)
    note = "Pearson r. Blue: negative. Red: positive."
    canvas.width = max(left + size * len(variables) + font, canvas.room(note) + 2 * font)
    canvas.height = bottom + names + 3.5 * font
    for index, name in enumerate(variables):
        middle = (index + 0.5) * size
        canvas.text(left - font / 2, top + middle + font / 3, name, anchor="end")
        canvas.text(left + middle + font / 3, bottom + font / 2, name, anchor="end", rotate=True)
        canvas.text(left + middle, top + middle + font / 3, journal_tables.DIAGONAL)
    position = {name: index for index, name in enumerate(variables)}
    for cell in spec["cells"]:
        x, y = left + position[cell["column"]] * size, top + position[cell["row"]] * size
        value = "not recorded" if cell["r"] is None else repr(cell["r"])
        canvas.rect(x, y, size, size, _shade(cell["r"]), f"{cell['row']} and {cell['column']}: r = {value}")
        canvas.text(x + size / 2, y + size / 2 + font / 3, cell["label"])
    canvas.text(font, canvas.height - font, note, anchor="start")


def _shade(r: float | None) -> str:
    """White at zero, towards red for positive and blue for negative."""
    if r is None:
        return "#ffffff"
    end = _POSITIVE if r > 0 else _NEGATIVE
    strength = min(abs(r), 1.0)
    return "#" + "".join(f"{round(255 + (channel - 255) * strength):02x}" for channel in end)
