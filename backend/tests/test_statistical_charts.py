"""Statistical charts (plan M8.12): the numbers are the analysis run's stored output, unchanged, and no AI is asked."""

import uuid
import xml.etree.ElementTree as ET

import pytest

from app import chart_svg, journal_tables
from app.config import get_settings
from app.database import SessionLocal
from app.models import AnalysisRun, Gate, GateCode, GateStatus
from tests.api_helpers import create_project, insert_analysis_run, sign_in

SVG = "{http://www.w3.org/2000/svg}"
OUTPUT = {
    "descriptives": {
        "trust & <care>": {"n": 41, "mean": 3.14159265, "sd": 0.98765, "min": 1, "max": 5},
        "change": {"n": 41, "mean": -1.23456, "sd": 0.5, "min": -3, "max": 1},
        "single": {"n": 1, "mean": 2, "sd": None, "min": 2, "max": 2},
    },
    "correlations": [
        {"a": "x", "b": "y", "r": 0.123456}, {"a": "x", "b": "z", "r": -0.98}, {"a": "y", "b": "z", "r": 0.0},
    ],
}
BAR = {"kind": "statistical_chart", "table": "descriptives", "chart": "bar"}
HEATMAP = {"kind": "statistical_chart", "table": "correlations", "chart": "heatmap"}


@pytest.fixture(autouse=True)
def _charts_enabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "research_figures_enabled", True)


def _spec(output, table, chart):
    return chart_svg.build_spec(output, run_id="r", output_sha256=None, table=table, chart=chart)


def _drawn(spec):
    root = ET.fromstring(chart_svg.render(spec))
    return root, [node.text for node in root.iter(f"{SVG}title")], [node.text for node in root.iter(f"{SVG}text")]


def _create_chart(client, project_id, run_id, body):
    return client.post(f"/api/projects/{project_id}/figures", json={**body, "analysis_run_id": run_id})


def test_a_bar_chart_holds_the_stored_numbers_unrounded_and_prints_the_table_labels():
    root, titles, texts = _drawn(_spec(OUTPUT, "descriptives", "bar"))

    assert titles == [
        "trust & <care>: n = 41, M = 3.14159265, SD = 0.98765",
        "change: n = 41, M = -1.23456, SD = 0.5",
        "single: n = 1, M = 2, SD = not recorded",
    ]
    assert {"3.14 (0.99)", "-1.23 (0.50)", "trust & <care> (n = 41)"} <= set(texts)
    assert root.get("width") == f"{root.get('viewBox').split()[2]}pt"


def test_bar_heights_and_error_bars_are_proportional_to_the_mean_and_sd():
    output = {"descriptives": {
        "a": {"n": 9, "mean": 2.0, "sd": 1.0, "min": 0, "max": 4}, "b": {"n": 9, "mean": -4.0, "sd": 0.5, "min": -5, "max": 0},
    }}
    root, _, _ = _drawn(_spec(output, "descriptives", "bar"))
    first, second = root.iter(f"{SVG}rect")
    heights = float(first.get("height")), float(second.get("height"))
    error_bars = [
        abs(float(line.get("y2")) - float(line.get("y1")))
        for line in root.iter(f"{SVG}line")
        if float(line.get("x1")) == float(line.get("x2")) == pytest.approx(float(first.get("x")) + float(first.get("width")) / 2, abs=0.05)
    ]

    assert heights[1] == pytest.approx(2 * heights[0], abs=0.05)
    assert error_bars == [pytest.approx(heights[0], abs=0.05)]  # 2 SD tall, with SD half the mean
    assert float(second.get("y")) == pytest.approx(float(first.get("y")) + heights[0], abs=0.05)  # both start at zero


def test_a_heatmap_colours_by_sign_and_shows_each_stored_correlation_once():
    root, titles, texts = _drawn(_spec(OUTPUT, "correlations", "heatmap"))
    fills = [node.get("fill") for node in root.iter(f"{SVG}rect")]

    assert titles == ["y and x: r = 0.123456", "z and x: r = -0.98", "z and y: r = 0.0"]
    assert {".12", "-.98", ".00"} <= set(texts)
    red, blue = (tuple(int(fill[i:i + 2], 16) for i in (1, 3, 5)) for fill in fills[:2])
    assert red[0] > red[2] and blue[2] > blue[0]
    assert fills[2] == "#ffffff"


@pytest.mark.parametrize(
    "stats",
    [pytest.param({"mean": 0.0, "sd": 0.0}, id="all-zero"), pytest.param({"mean": 5e-324, "sd": None}, id="denormal"),
     pytest.param({"mean": 1e299, "sd": None}, id="huge"), pytest.param({"mean": 0.1, "sd": 0.2}, id="crosses-zero")],
)
def test_extreme_but_finite_means_are_still_drawn(stats):
    _, titles, _ = _drawn(_spec({"descriptives": {"v\x01": {"n": 3, "min": 0, "max": 0, **stats}}}, "descriptives", "bar"))

    sd = "not recorded" if stats["sd"] is None else stats["sd"]
    assert titles == [f"v\ufffd: n = 3, M = {stats['mean']!r}, SD = {sd}"]


def test_numbers_that_cannot_be_drawn_or_tabulated_are_refused():
    huge = {"descriptives": {"v": {"n": 3, "mean": 1e308, "sd": 1e308, "min": 0, "max": 0}}}
    with pytest.raises(chart_svg.ChartError):
        _spec(huge, "descriptives", "bar")
    with pytest.raises(chart_svg.ChartError):
        _spec({"correlations": OUTPUT["correlations"]}, "descriptives", "bar")
    with pytest.raises(journal_tables.TableError):
        _spec({"descriptives": {"v": {"n": 3, "mean": float("nan"), "sd": 1, "min": 0, "max": 0}}}, "descriptives", "bar")


def test_a_chart_is_created_from_the_run_without_ai_and_exports_with_its_provenance(fake_llm):
    client = sign_in("charts-create@example.com")
    pid = create_project(client, "Charts")
    assert client.put(f"/api/projects/{pid}/ai-settings", json={"ai_involvement": "off"}).status_code == 200
    run_id = insert_analysis_run(pid, OUTPUT)

    created = _create_chart(client, pid, run_id, BAR)

    assert created.status_code == 201, created.text
    version = created.json()
    assert (version["number"], version["origin"], version["model_id"], version["suggestion_id"]) == (1, "human_edited", None, None)
    assert [(bar["variable"], bar["n"], bar["mean"], bar["sd"]) for bar in version["spec_json"]["bars"]] == [
        (name, stats["n"], stats["mean"], stats["sd"]) for name, stats in OUTPUT["descriptives"].items()
    ]
    figure = client.get(f"/api/projects/{pid}/figures/{version['figure_id']}").json()
    assert (figure["kind"], figure["analysis_run_id"], figure["uploaded_document_id"]) == ("statistical_chart", run_id, None)
    base = f"/api/projects/{pid}/figures/{version['figure_id']}/versions/1"
    assert client.get(f"{base}/check").json() == {"deterministic": [], "ai": None}
    assert client.get(f"{base}/preview.svg").status_code == 200
    exported = client.get(f"{base}/export.svg")
    assert exported.status_code == 200, exported.text
    metadata = {child.tag.removeprefix(SVG): child.text for child in ET.fromstring(exported.content).find(f"{SVG}metadata")}
    assert metadata["analysis_run_id"] == run_id
    assert fake_llm.requests == []


def test_a_run_from_another_project_is_not_found():
    client = sign_in("charts-other@example.com")
    pid, other = create_project(client, "Mine"), create_project(client, "Other")

    assert _create_chart(client, pid, insert_analysis_run(other, OUTPUT), BAR).status_code == 404
    assert _create_chart(client, pid, str(uuid.uuid4()), BAR).status_code == 404
    assert client.get(f"/api/projects/{pid}/figures").json() == []


def test_a_chart_that_does_not_fit_the_table_or_the_output_is_refused():
    client = sign_in("charts-refused@example.com")
    pid = create_project(client, "Charts refused")
    run_id = insert_analysis_run(pid, {"descriptives": OUTPUT["descriptives"]})

    mismatch = _create_chart(client, pid, run_id, {**BAR, "chart": "heatmap"})
    missing = _create_chart(client, pid, run_id, HEATMAP)

    assert (mismatch.status_code, mismatch.json()["detail"]["code"]) == (422, "chart_not_for_table")
    assert (missing.status_code, missing.json()["detail"]["code"]) == (409, "chart_unavailable")


def test_a_chart_cannot_be_edited_checked_by_ai_or_corrected(fake_llm):
    client = sign_in("charts-locked@example.com")
    pid = create_project(client, "Charts locked")
    figure_id = _create_chart(client, pid, insert_analysis_run(pid, OUTPUT), HEATMAP).json()["figure_id"]
    base = f"/api/projects/{pid}/figures/{figure_id}/versions"

    for response in (
        client.post(base, json={"spec": {"nodes": [], "edges": []}}), client.post(f"{base}/1/check"), client.post(f"{base}/1/correct"),
    ):
        assert (response.status_code, response.json()["detail"]["code"]) == (409, "statistical_chart")
    assert fake_llm.requests == []


def test_a_chart_is_not_exported_once_its_run_changed_or_g8_was_reopened():
    client = sign_in("charts-superseded@example.com")
    pid = create_project(client, "Charts superseded")
    run_id = insert_analysis_run(pid, OUTPUT)
    figure_id = _create_chart(client, pid, run_id, HEATMAP).json()["figure_id"]
    with SessionLocal() as db:
        db.get(AnalysisRun, uuid.UUID(run_id)).output_json = {"correlations": [{"a": "x", "b": "y", "r": 0.9}]}
        db.query(Gate).filter_by(project_id=uuid.UUID(pid), code=GateCode.G8).one().status = GateStatus.pending
        db.commit()

    refused = client.get(f"/api/projects/{pid}/figures/{figure_id}/versions/1/export.svg")

    assert refused.status_code == 409, refused.text
    assert [finding["code"] for finding in refused.json()["detail"]["findings"]] == ["chart_values_changed", "superseded_run"]
    again = _create_chart(client, pid, run_id, HEATMAP)
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "superseded_run")
