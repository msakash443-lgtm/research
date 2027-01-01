"""Figure quality scores (plan M8.20): every number comes from the spec, the paper's text and Graphviz's layout, so the same
figure always gets the same scores."""

import copy

import pytest

from app import figure_quality, figure_render
from app.config import get_settings
from app.database import SessionLocal
from app.figure_checks import ERROR, WARNING, Finding
from app.figure_quality import Drawing
from app.fulltext import FullText
from app.models import AiCall
from app.routers import figures as figure_routes
from tests.api_helpers import create_project, insert_analysis_run, sign_in
from tests.test_figure_export import DANGLING, SPEC, _export_figure, _export_project
from tests.test_statistical_charts import BAR, OUTPUT, _create_chart

PAPER = FullText(text="Trust predicts collaboration among partners.", pages=(), sections=(), empty_pages=(), sha256="")
CLEAN = Drawing(crossings=0, crossing_pairs=0, text_contrast=21.0, line_contrast=21.0)


@pytest.fixture(autouse=True)
def _quality_with_scratch_store(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "object_storage_root", str(tmp_path / "objects"))
    monkeypatch.setattr(get_settings(), "research_figures_enabled", True)


def _quoted(label, *quotes):
    return {"label": label, "evidence": [{"quote": quote, "section": None} for quote in quotes]}


def _by_name(scores):
    return {item.name: (item.value, item.score) for item in scores}


def _link(tail, head, *points, color="#000000"):
    return {"tail": tail, "head": head, "_draw_": [{"op": "c", "color": color}, {"op": "b", "points": [list(point) for point in points]}]}


def _straight(tail, head, start, end, **options):
    third = [tuple(a + (b - a) * part / 3 for a, b in zip(start, end)) for part in (1, 2)]
    return _link(tail, head, start, *third, end, **options)


def test_fixed_measurements_give_fixed_scores():
    spec = {"nodes": [_quoted("a" * 40, "Trust predicts"), _quoted("b" * 60, "Trust predicts", "never written"), _quoted("c" * 50)], "edges": [_quoted("", "collaboration")]}
    findings = [Finding("x", None, ERROR, ""), Finding("y", None, WARNING, ""), Finding("z", None, WARNING, "")]
    drawing = Drawing(crossings=1, crossing_pairs=4, text_contrast=2.25, line_contrast=6.0)

    scores = figure_quality.sub_scores(spec, PAPER, findings, drawing, fits_preset=False)

    assert _by_name(scores) == {
        "evidence_coverage": (50.0, 50.0),
        "errors": (1, 75.0),
        "warnings": (2, 80.0),
        "label_length": (50.0, 60.0),
        "edge_crossings": (1, 75.0),
        "text_contrast": (2.25, 50.0),
        "line_contrast": (6.0, 100.0),
        "preset_compliance": (0, 0.0),
    }
    assert figure_quality.overall(scores) == 61.2
    assert all(item.formula for item in scores)


def test_an_unsupported_element_lowers_coverage():
    supported = {"nodes": [_quoted("Trust", "Trust predicts")], "edges": []}
    wider = {"nodes": [*supported["nodes"], _quoted("Luck")], "edges": []}

    before, after = (figure_quality.sub_scores(spec, PAPER, [], CLEAN, fits_preset=None)[0].score for spec in (supported, wider))

    assert (before, after) == (100.0, 50.0)


def test_scores_stay_between_0_and_100_and_an_unmeasured_one_is_left_out_of_the_mean():
    spec = {"nodes": [_quoted("x" * 80, "Trust")], "edges": []}
    findings = [Finding("x", None, severity, "") for severity in (ERROR, WARNING) for _ in range(11)]

    scores = figure_quality.sub_scores(spec, PAPER, findings, CLEAN, fits_preset=None)

    assert [item.score for item in scores] == [100.0, 0.0, 0.0, 0.0, 100.0, 100.0, 100.0, None]
    assert figure_quality.overall(scores) == 57.1


@pytest.mark.parametrize(
    "links, crossings, pairs",
    [
        ([_straight(0, 1, (0, 0), (10, 10)), _straight(2, 3, (0, 10), (10, 0))], 1, 1),
        ([_straight(0, 1, (0, 0), (10, 0)), _straight(2, 3, (0, 5), (10, 5))], 0, 1),
        ([_straight(0, 1, (0, 0), (10, 10)), _straight(0, 2, (0, 10), (10, 0))], 0, 0),
        # Curves that cross twice count once: a pair either crosses or does not.
        ([_link(0, 1, (0, 0), (0, 12), (10, 12), (10, 0)), _straight(2, 3, (0, 5), (10, 5))], 1, 1),
        # A joint of one line lies exactly on the other.
        ([_link(0, 1, (0, 0), (2, 2), (4, 4), (5, 5), (6, 6), (8, 8), (10, 10)), _straight(2, 3, (0, 10), (10, 0))], 1, 1),
    ],
    ids=["an-x", "parallel", "from-the-same-element", "twice", "at-a-joint"],
)
def test_crossings_count_pairs_of_links_that_share_no_element(links, crossings, pairs):
    drawing = figure_quality.measure_drawing({"edges": links})
    assert (drawing.crossings, drawing.crossing_pairs) == (crossings, pairs)


def test_contrast_is_measured_against_what_is_behind_the_text():
    text = [{"op": "c", "color": "#000000"}, {"op": "T"}]
    outline = [{"op": "c", "color": "#767676"}, {"op": "p"}]
    filled = [{"op": "c", "color": "#000000"}, {"op": "C", "color": "#595959"}, {"op": "P"}]
    page = [{"op": "c", "color": "#fffffe00"}, {"op": "C", "color": "#ffffff"}, {"op": "P"}]

    plain = figure_quality.measure_drawing({"_draw_": page, "objects": [{"_draw_": outline, "_ldraw_": text}]})
    dark = figure_quality.measure_drawing({"_draw_": page, "objects": [{"_draw_": filled, "_ldraw_": text}]})

    assert plain.text_contrast == pytest.approx(21) and plain.line_contrast == pytest.approx(4.54, abs=0.01)
    assert dark.text_contrast == pytest.approx(3.0, abs=0.01)
    with pytest.raises(figure_render.RenderFailed):
        figure_quality.measure_drawing({"objects": [{"_draw_": [{"op": "c", "color": "teal"}, {"op": "p"}]}]})


def _bipartite(size):
    """Every element on the left linked to every one on the right: with 3 a side it can't be drawn without a crossing."""
    nodes = [{"id": f"{side}{i}", "label": f"{side}{i}", "role": "control", "evidence": []} for side in "lr" for i in range(size)]
    edges = [
        {"from": f"l{i}", "to": f"r{j}", "kind": "direct", "label": "", "evidence": []} for i in range(size) for j in range(size)
    ]
    return {"nodes": nodes, "edges": edges}


@pytest.mark.requires_graphviz
def test_a_real_drawing_is_scored_the_same_every_time_and_no_ai_is_asked(fake_llm):
    client, pid, upload_id = _export_project("quality-real@example.com")
    figure_id = _export_figure(pid, upload_id, SPEC)
    url = f"/api/projects/{pid}/figures/{figure_id}/versions/1/quality"

    first, second = client.get(url), client.get(url)

    assert first.status_code == 200, first.text
    body = first.json()
    assert body == second.json() and body["preset"] is None and body["column"] is None
    scores = {item["name"]: (item["value"], item["score"]) for item in body["sub_scores"]}
    assert scores == {
        "evidence_coverage": (33.33, 33.3), "errors": (0, 100.0), "warnings": (0, 100.0), "label_length": (8.67, 100.0),
        "edge_crossings": (0, 100.0), "text_contrast": (21.0, 100.0), "line_contrast": (21.0, 100.0), "preset_compliance": (None, None),
    }
    assert body["overall"] == 90.5
    assert fake_llm.requests == []
    with SessionLocal() as db:
        assert db.query(AiCall).count() == 0


@pytest.mark.requires_graphviz
def test_crossings_are_found_in_what_graphviz_draws():
    settings = get_settings()

    def drawn(spec):
        dot = figure_render.to_dot("conceptual_framework", spec)
        return figure_quality.measure_drawing(
            figure_render.render_layout(dot, dot_path=settings.graphviz_dot_path, timeout_seconds=settings.figure_render_timeout_seconds)
        )

    crossed, plain = drawn(_bipartite(3)), drawn(SPEC)

    assert crossed.crossings >= 1 and crossed.crossing_pairs == 18
    assert (plain.crossings, plain.crossing_pairs) == (0, 0)


@pytest.mark.requires_graphviz
def test_a_preset_the_figure_does_not_fit_lowers_the_score_instead_of_refusing_it():
    client, pid, upload_id = _export_project("quality-preset@example.com")
    wide = copy.deepcopy(SPEC)
    wide["nodes"] += [{"id": f"n{i}", "label": "A rather long label for one construct", "role": "control", "evidence": []} for i in range(12)]
    figures = {name: _export_figure(pid, upload_id, spec) for name, spec in (("wide", wide), ("narrow", SPEC))}

    def compliance(name):
        response = client.get(
            f"/api/projects/{pid}/figures/{figures[name]}/versions/1/quality", params={"preset": "nature", "column": "single"}
        )
        assert response.status_code == 200, response.text
        assert (response.json()["preset"], response.json()["column"]) == ("nature", "single")
        return next(item["score"] for item in response.json()["sub_scores"] if item["name"] == "preset_compliance")

    assert (compliance("wide"), compliance("narrow")) == (0.0, 100.0)


def test_what_cannot_be_scored_is_refused_with_a_reason(monkeypatch):
    client, pid, upload_id = _export_project("quality-refused@example.com")
    monkeypatch.setattr(figure_routes, "render_layout", lambda dot, *, dot_path, timeout_seconds: {"edges": [{"tail": 0, "head": 1}]})

    def refusal(spec, **params):
        url = f"/api/projects/{pid}/figures/{_export_figure(pid, upload_id, spec)}/versions/1/quality"
        response = client.get(url, params=params)
        return response.status_code, response.json()["detail"]["code"]

    assert refusal({"nodes": [], "edges": []}) == (409, "no_elements")
    assert refusal(DANGLING) == (422, "figure_spec_invalid")
    assert refusal(SPEC, preset="missing") == (422, "unknown_preset")
    assert refusal(SPEC) == (503, "figure_render_failed")  # a layout without the links' lines is not scored as if it had none


def test_a_statistical_chart_is_not_scored():
    client = sign_in("quality-chart@example.com")
    pid = create_project(client, "Quality chart")
    chart = _create_chart(client, pid, insert_analysis_run(pid, OUTPUT), BAR).json()

    refused = client.get(f"/api/projects/{pid}/figures/{chart['figure_id']}/versions/1/quality")

    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "statistical_chart")
