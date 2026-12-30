"""Journal figure presets (plan M8.18): what a preset file must hold, and what exporting with one does."""

import xml.etree.ElementTree as ET

import pytest

from app import journal_presets
from app.config import get_settings
from app.routers import figures as figure_routes
from tests.api_helpers import create_project, insert_analysis_run, sign_in
from tests.test_figure_export import SPEC, SVG_NS, _export_figure, _export_project, _exported_events

GOOD = journal_presets.PRESET_DIR.joinpath("nature.toml").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _presets_with_scratch_store(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "object_storage_root", str(tmp_path / "objects"))
    monkeypatch.setattr(get_settings(), "research_figures_enabled", True)


def _wide(monkeypatch, width_mm):
    points = width_mm * 72 / 25.4
    svg = f'<svg width="{points}pt" height="9pt" xmlns="http://www.w3.org/2000/svg"></svg>'.encode()
    monkeypatch.setattr(figure_routes, "render_svg", lambda dot, *, dot_path, timeout_seconds: svg)


def test_every_shipped_preset_loads_and_names_its_guideline():
    presets = [journal_presets.load_preset(name) for name in journal_presets.available_presets()]

    assert len(presets) >= 3
    assert all(preset.source_url.startswith("https://") and preset.width_mm.single < preset.width_mm.double for preset in presets)


@pytest.mark.parametrize(
    "old, new",
    [('source_url = "https://www.nature.com/nature/for-authors/final-submission"', ""), ('"rgb"', '"cmyk"'), ("single = 89", "single = 0"),
     ('name = "nature"', 'name = "other"'), ("dpi = 300", "dpi = = 300")],
    ids=["no-source-url", "colour-mode-not-produced", "zero-width", "wrong-name", "not-toml"],
)
def test_an_invalid_preset_file_does_not_load(tmp_path, monkeypatch, old, new):
    assert old in GOOD
    (tmp_path / "nature.toml").write_text(GOOD.replace(old, new), encoding="utf-8")
    monkeypatch.setattr(journal_presets, "PRESET_DIR", tmp_path)

    with pytest.raises(journal_presets.PresetError):
        journal_presets.load_preset("nature")


@pytest.mark.parametrize("name", ["missing", "../profiles/psychology", ""])
def test_exporting_with_an_unknown_preset_is_refused(name):
    client, pid, upload_id = _export_project("presets-unknown@example.com")
    figure_id = _export_figure(pid, upload_id, SPEC)

    response = client.get(f"/api/projects/{pid}/figures/{figure_id}/versions/1/export.svg", params={"preset": name})

    assert (response.status_code, response.json()["detail"]["code"]) == (422, "unknown_preset")


def test_a_figure_wider_than_the_column_is_refused_with_the_width_finding(monkeypatch):
    client, pid, upload_id = _export_project("presets-narrow@example.com")
    figure_id = _export_figure(pid, upload_id, SPEC)
    _wide(monkeypatch, 120)
    url = f"/api/projects/{pid}/figures/{figure_id}/versions/1/export.svg"

    refused = client.get(url, params={"preset": "nature", "column": "single"})

    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "figure_preset_not_met"
    assert refused.json()["detail"]["findings"] == [{"figure": "version 1", "measure": "width_mm", "value": 120.0, "limit": 89.0}]
    assert _exported_events(pid) == []
    assert client.get(url, params={"preset": "nature", "column": "double"}).status_code == 200


@pytest.mark.requires_graphviz
def test_a_preset_sets_the_font_and_is_recorded_in_the_file_and_the_audit():
    client, pid, upload_id = _export_project("presets-applied@example.com")
    figure_id = _export_figure(pid, upload_id, SPEC)

    response = client.get(
        f"/api/projects/{pid}/figures/{figure_id}/versions/1/export.svg", params={"preset": "plos_one", "column": "single"}
    )

    assert response.status_code == 200, response.text
    root = ET.fromstring(response.content)
    texts = list(root.iter(f"{SVG_NS}text"))
    assert texts and all(node.get("font-size") == "8.00" and "Arial" in node.get("font-family") for node in texts)
    metadata = {child.tag.removeprefix(SVG_NS): child.text for child in root.find(f"{SVG_NS}metadata")}
    assert (metadata["preset"], metadata["column"], metadata["preset_dpi"]) == ("plos_one", "single", "300")
    [event] = _exported_events(pid)
    assert (event.payload_json["preset"], event.payload_json["column"]) == ("plos_one", "single")


def test_a_chart_with_many_variables_does_not_fit_a_single_column():
    client = sign_in("presets-chart@example.com")
    pid = create_project(client, "Preset chart")
    stats = {"n": 9, "mean": 1.0, "sd": 0.5, "min": 0, "max": 2}
    run_id = insert_analysis_run(pid, {"descriptives": {f"variable {i}": stats for i in range(12)}})
    created = client.post(
        f"/api/projects/{pid}/figures",
        json={"kind": "statistical_chart", "analysis_run_id": run_id, "table": "descriptives", "chart": "bar"},
    ).json()
    url = f"/api/projects/{pid}/figures/{created['figure_id']}/versions/1/export.svg"

    refused = client.get(url, params={"preset": "nature", "column": "single"})
    fits = client.get(url, params={"preset": "nature", "column": "double"})

    assert refused.json()["detail"]["findings"][0]["measure"] == "width_mm"
    assert fits.status_code == 200, fits.text
    assert b'font-size="5"' in fits.content and b'font-family="Arial"' in fits.content
