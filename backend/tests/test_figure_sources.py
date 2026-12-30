"""Sources cited by figure elements (plan M8.15): only verified ones, in the edit, the checks and the export's caption."""

import json
import uuid
import xml.etree.ElementTree as ET

import pytest

from app import figure_correction, figure_render, figure_spec, suggestion_store
from app.config import get_settings
from app.database import SessionLocal
from app.models import Project, Source
from tests.api_helpers import create_project, insert_source
from tests.test_figure_export import SPEC, SVG_NS, _export_figure, _export_project

VERIFIED = {"authors": ["Smith, Jane"], "year": 2020, "venue": "Journal of R&D", "doi": "10.1/abc", "metadata_verified": True}


@pytest.fixture(autouse=True)
def _figures_with_scratch_store(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "object_storage_root", str(tmp_path / "objects"))
    monkeypatch.setattr(get_settings(), "research_figures_enabled", True)


def _citing(*node_sources, edge_sources=()):
    spec = json.loads(json.dumps(SPEC))
    spec["nodes"][0]["source_ids"] = list(node_sources)
    spec["edges"][0]["source_ids"] = list(edge_sources)
    return spec


def _set_source(source_id, **fields):
    with SessionLocal() as db:
        row = db.get(Source, uuid.UUID(source_id))
        for name, value in fields.items():
            setattr(row, name, value)
        db.commit()


def test_an_element_without_citations_keeps_the_hash_it_had_before_citations_existed():
    kind = figure_spec.CONCEPTUAL_FRAMEWORK
    assert figure_spec.normalize(_citing(), kind) == figure_spec.normalize(SPEC, kind)
    assert "source_ids" not in json.dumps(figure_spec.schema(kind))


@pytest.mark.parametrize(
    "value", ["not-a-list", ["not-an-id"], [7], [str(uuid.uuid4()) for _ in range(figure_spec.MAX_SOURCES_PER_ITEM + 1)]],
    ids=["string", "bad-id", "number", "too-many"],
)
def test_malformed_source_ids_are_refused(value):
    spec = _citing()
    spec["nodes"][0]["source_ids"] = value
    with pytest.raises(figure_spec.SpecError):
        figure_spec.normalize(spec, figure_spec.CONCEPTUAL_FRAMEWORK)


@pytest.mark.requires_graphviz
def test_a_verified_source_is_listed_once_in_the_exported_caption_in_the_project_style():
    client, pid, upload_id = _export_project("figure-sources-ok@example.com")
    with SessionLocal() as db:
        db.get(Project, uuid.UUID(pid)).discipline = "psychology"
        db.commit()
    first = insert_source(pid, title='Trust & "care"', **VERIFIED)
    second = insert_source(pid, title="Second paper", **{**VERIFIED, "authors": ["Adams, Bo"], "doi": None})
    figure_id = _export_figure(pid, upload_id, SPEC)
    base = f"/api/projects/{pid}/figures/{figure_id}/versions"

    saved = client.post(base, json={"spec": _citing(first.upper(), second, edge_sources=[first])})
    exported = client.get(f"{base}/2/export.svg")

    assert saved.status_code == 201, saved.text
    assert exported.status_code == 200, exported.text
    texts = " ".join("".join(node.itertext()) for node in ET.fromstring(exported.content).iter(f"{SVG_NS}text")).replace("\xa0", " ")
    assert (
        "References Adams, Bo (2020). Second paper. Journal of R&D. "
        'Smith, Jane (2020). Trust & "care". Journal of R&D. https://doi.org/10.1/abc'
    ) in texts
    assert texts.count("Smith, Jane") == 1
    assert b"References" not in client.get(f"{base}/1/export.svg").content


@pytest.mark.parametrize(
    "fields, reason",
    [({"metadata_verified": False}, "not been verified"), ({"quality_flags": ["retracted"]}, "retracted"), ({"quality_flags": ["preprint"]}, "preprint")],
    ids=["unverified", "retracted", "preprint"],
)
def test_a_source_the_citation_guard_would_block_is_refused_when_saving(fields, reason):
    client, pid, upload_id = _export_project(f"figure-sources-{reason[:3].strip()}@example.com")
    with SessionLocal() as db:
        db.get(Project, uuid.UUID(pid)).peer_reviewed_only = True
        db.commit()
    source_id = insert_source(pid, title="Paper", **{**VERIFIED, **fields})
    figure_id = _export_figure(pid, upload_id, SPEC)

    response = client.post(f"/api/projects/{pid}/figures/{figure_id}/versions", json={"spec": _citing(edge_sources=[source_id])})

    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "unverified_source"
    assert reason in response.json()["detail"]["message"]
    assert len(client.get(f"/api/projects/{pid}/figures/{figure_id}").json()["versions"]) == 1


def test_a_source_of_another_project_is_refused_without_naming_it():
    client, pid, upload_id = _export_project("figure-sources-foreign@example.com")
    foreign = insert_source(create_project(client, "Other"), title="Secret title", **VERIFIED)
    figure_id = _export_figure(pid, upload_id, SPEC)

    response = client.post(f"/api/projects/{pid}/figures/{figure_id}/versions", json={"spec": _citing(foreign)})

    assert (response.status_code, response.json()["detail"]["code"]) == (422, "unverified_source")
    assert "Secret" not in response.text


def test_a_source_retracted_after_it_was_cited_blocks_the_export():
    client, pid, upload_id = _export_project("figure-sources-late@example.com")
    source_id = insert_source(pid, title="Paper", **VERIFIED)
    figure_id = _export_figure(pid, upload_id, _citing(source_id))
    _set_source(source_id, quality_flags=["retracted"])
    base = f"/api/projects/{pid}/figures/{figure_id}/versions/1"

    refused = client.get(f"{base}/export.svg")

    assert refused.status_code == 409, refused.text
    assert [(f["code"], f["element_id"]) for f in refused.json()["detail"]["findings"]] == [("unverified_source", "trust")]
    assert client.get(f"{base}/check").json()["deterministic"] == refused.json()["detail"]["findings"]


def test_a_proposal_edited_to_cite_an_unverified_source_is_not_accepted():
    client, pid, upload_id = _export_project("figure-sources-accept@example.com")
    source_id = insert_source(pid, title="Paper", metadata_verified=False)
    figure_id = _export_figure(pid, upload_id, SPEC)
    with SessionLocal() as db:
        suggestion = suggestion_store.create_suggestion(
            db, project_id=uuid.UUID(pid), target_kind="figure", target_id=figure_id, content=json.dumps(SPEC),
            model_id="fake-model", prompt_version="figure_conceptual_framework@1", producing_agent="test",
        )
        db.commit()
        suggestion_id = str(suggestion.id)

    response = client.post(
        f"/api/projects/{pid}/suggestions/{suggestion_id}/edit-accept", json={"text": json.dumps(_citing(source_id))}
    )

    assert response.status_code == 422, response.text
    assert "not been verified" in response.text
    assert len(client.get(f"/api/projects/{pid}/figures/{figure_id}").json()["versions"]) == 1


def test_a_correction_keeps_the_sources_a_person_cited_and_never_shows_them_to_the_model():
    node, edge = str(uuid.uuid4()), str(uuid.uuid4())
    before = figure_spec.normalize(_citing(node, edge_sources=[edge]), figure_spec.CONCEPTUAL_FRAMEWORK)
    reply = json.loads(json.dumps(SPEC))
    reply["edges"][0]["label"] = "raises"
    reply["edges"].append({**SPEC["edges"][0], "from": "collab", "to": "trust"})

    kept = figure_correction.keep_sources(before, reply)

    assert [item.get("source_ids") for item in kept["nodes"] + kept["edges"]] == [[node], None, [edge], None]
    assert "source_ids" not in figure_correction.draft(before, [])


def test_a_caption_cannot_change_the_drawing_and_wraps_to_the_journal_width():
    dot = figure_render.to_dot(
        figure_spec.CONCEPTUAL_FRAMEWORK, SPEC, caption=['A "]; evil -> node [label="x &lt; ' + "word " * 40], font_pt=5, width_pt=200,
    )
    [caption] = [line for line in dot.splitlines() if "labelloc" in line]

    assert '\\"]; evil' in caption and "&amp;lt;" in caption
    assert max(len(line) for line in caption.split("\\l")[1:-1]) <= (200 - 24) / (5 * 0.6)
