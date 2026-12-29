import csv
import io
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree

from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.extraction_verification import g4_problem
from app.main import app
from app.models import Extraction, Project, Source, Task, TaskStatus
from tests.test_fulltext import make_pdf


def _world():
    client = TestClient(app)
    tag = uuid.uuid4().hex[:8]
    client.post("/api/auth/development/login", json={"email": f"evidence-{tag}@example.com", "display_name": "E"})
    project = client.post("/api/projects", json={"title": "Evidence"}).json()["id"]
    source = client.post(f"/api/projects/{project}/sources", json={"title": "One paper"}).json()["id"]
    for stage in ("title_abstract", "full_text"):
        response = client.post(f"/api/projects/{project}/screening/decisions", json={
            "source_id": source, "stage": stage, "decision": "include",
        })
        assert response.status_code == 201, response.text
    return client, project, source


def _row(project, source, value, *, verified=False, hours=0, version="default@2"):
    when = datetime(2026, 10, 1, tzinfo=timezone.utc) + timedelta(hours=hours)
    row_id = uuid.uuid4()
    with SessionLocal() as db:
        db.add(Extraction(id=row_id, project_id=uuid.UUID(project), source_id=uuid.UUID(source),
                          schema_version=version, fields_json={"research_question": value},
                          evidence_spans={"research_question": {"quote": "We ask why", "page": 1}} if value else {},
                          verified_by_human=verified, verified_by="tester" if verified else None,
                          verified_at=when if verified else None, extracted_by="human", extractor="tester",
                          created_at=when, updated_at=when))
        db.commit()
    return str(row_id)


def test_matrix_shows_the_extraction_g4_waits_for_and_keeps_a_superseded_verified_one_as_history():
    client, project, source = _world()
    superseded = _row(project, source, "Verified", verified=True)
    paper = client.get(f"/api/projects/{project}/evidence-matrix").json()["papers"][0]
    assert paper["verified_by_human"] is True and paper["earlier_extractions"] == []
    assert paper["cells"]["research_question"]["status"] == "checked"

    newer = _row(project, source, "Newer", hours=1)
    data = client.get(f"/api/projects/{project}/evidence-matrix").json()
    assert data["schema_version"] == "default@2" and len(data["papers"]) == 1
    paper = data["papers"][0]
    assert (paper["extraction_id"], paper["included"], paper["verified_by_human"]) == (newer, True, False)
    cell = paper["cells"]["research_question"]
    assert (cell["value"], cell["status"], cell["quote"], cell["page"]) == ("Newer", "matched", "We ask why", 1)
    assert cell["source_text_url"].endswith(f"/{newer}/fields/research_question/source-text")
    assert [(old["extraction_id"], old["was_verified"]) for old in paper["earlier_extractions"]] == [(superseded, True)]
    assert client.get(f"/api/projects/{project}/extractions/{superseded}").json()["fields_json"] == {"research_question": "Verified"}
    queue = client.get(f"/api/projects/{project}/extractions/verification-queue").json()
    assert [item["extraction_id"] for item in queue] == [newer]
    with SessionLocal() as db:
        assert g4_problem(db, db.get(Project, uuid.UUID(project))) == f"G4 waits for human verification of source {source}"


def test_a_verified_extraction_of_a_paper_no_longer_included_is_history_in_the_matrix_and_exports():
    client, project, source = _world()
    row_id = _row(project, source, "Verified", verified=True)
    assert client.post(f"/api/projects/{project}/screening/decisions/undo",
                       json={"source_id": source, "stage": "full_text"}).status_code == 201
    paper = client.get(f"/api/projects/{project}/evidence-matrix").json()["papers"][0]
    assert (paper["extraction_id"], paper["included"], paper["verified_by_human"]) == (row_id, False, False)
    assert (paper["cells"]["research_question"]["value"], paper["cells"]["research_question"]["status"]) == ("Verified", "history")
    text = client.get(f"/api/projects/{project}/evidence-matrix/export.csv").content.decode("utf-8-sig")
    exported = next(csv.DictReader(io.StringIO(text)))
    assert (exported["verified_by_human"], exported["research_question_status"]) == ("false", "history")


def test_unextracted_sources_remain_visible_with_distinct_cell_status():
    client, project, source = _world()
    data = client.get(f"/api/projects/{project}/evidence-matrix").json()
    assert len(data["papers"]) == 1
    paper = data["papers"][0]
    assert paper["source_id"] == source and paper["extraction_id"] is None
    assert paper["cells"]["research_question"]["status"] == "not_extracted"
    assert paper["cells"]["research_question"]["source_text_url"] is None


def test_matrix_reports_failed_fulltext_task_for_an_unextracted_paper():
    client, project, source = _world()
    with SessionLocal() as db:
        db.add(Task(project_id=uuid.UUID(project), type="fulltext_fetch",
                    payload={"source_id": source}, status=TaskStatus.failed,
                    error="The OA provider returned no permitted PDF. Upload one manually."))
        db.commit()
    paper = client.get(f"/api/projects/{project}/evidence-matrix?schema_name=default").json()["papers"][0]
    assert paper["task_status"] == "failed"
    assert paper["task_type"] == "fulltext_fetch"
    assert "Upload one manually" in paper["task_error"]

def test_matrix_contains_only_final_full_text_inclusions():
    client, project, included = _world()
    title_only = client.post(f"/api/projects/{project}/sources", json={"title": "Title inclusion only"}).json()["id"]
    assert client.post(f"/api/projects/{project}/screening/decisions", json={
        "source_id": title_only, "stage": "title_abstract", "decision": "include",
    }).status_code == 201
    data = client.get(f"/api/projects/{project}/evidence-matrix").json()
    assert [paper["source_id"] for paper in data["papers"]] == [included]


def test_cell_opens_stored_source_text_and_refuses_missing_or_foreign_cells(monkeypatch):
    client, project, source = _world()
    row_id = _row(project, source, "Why?")
    from app.routers import evidence_matrix as routes
    monkeypatch.setattr(routes, "get_object_store", lambda settings: type("Store", (), {
        "get": lambda self, key: make_pdf([["Introduction", "We ask why and measure outcomes."]])
    })())
    with SessionLocal() as db:
        db.get(Source, uuid.UUID(source)).fulltext_path = "stored-pdf-key"
        db.commit()
    url = f"/api/projects/{project}/evidence-matrix/{row_id}/fields/research_question/source-text"
    result = client.get(url)
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["text"][data["highlight_start"]:data["highlight_end"]] == "We ask why"
    assert data["page"] == [1]
    assert client.get(url.replace("research_question", "unknown_field")).status_code == 404
    other = client.post("/api/projects", json={"title": "Other"}).json()["id"]
    assert client.get(url.replace(project, other)).status_code == 404


def test_exports_include_provenance_and_escape_spreadsheet_formulas():
    client, project, source = _world()
    _row(project, source, "=HYPERLINK(\"bad\")")
    base = f"/api/projects/{project}/evidence-matrix"
    csv_response = client.get(base + "/export.csv")
    assert csv_response.status_code == 200
    parsed = list(csv.reader(io.StringIO(csv_response.content.decode("utf-8-sig"))))
    key = parsed[0].index("research_question_value")
    assert parsed[1][key].startswith("'=HYPERLINK")
    assert "research_question_quote" in parsed[0] and "research_question_page" in parsed[0]
    excel_response = client.get(base + "/export.xlsx")
    assert excel_response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(excel_response.content)) as archive:
        tree = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        assert all(cell.attrib.get("t") == "inlineStr" for cell in tree.iter() if cell.tag.endswith("}c"))
        assert any("'=HYPERLINK" in node.text for node in tree.iter() if node.text)


def test_xlsx_removes_xml_forbidden_controls_from_valid_text():
    client, project, source = _world()
    _row(project, source, "A\x0bB\x0cC")
    response = client.get(f"/api/projects/{project}/evidence-matrix/export.xlsx")
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        tree = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        assert any(node.text == "ABC" for node in tree.iter() if node.text)


def _link_for(client, project, source, **fields):
    with SessionLocal() as db:
        row = db.get(Source, uuid.UUID(source))
        for name, value in fields.items():
            setattr(row, name, value)
        db.commit()
    cells = client.get(f"/api/projects/{project}/evidence-matrix").json()["papers"][0]["cells"]
    links = {cell["original_url"] for cell in cells.values()}
    assert len(links) == 1  # every cell of a paper points at the same original
    return links.pop()


def test_every_cell_links_to_the_original_paper_by_doi_then_page_and_never_a_script():
    client, project, source = _world()
    assert _link_for(client, project, source) is None  # no DOI or URL: no link, the UI says so
    assert _link_for(client, project, source, url="javascript:alert(1)") is None
    assert _link_for(client, project, source, url="https://publisher.example/paper/1") == "https://publisher.example/paper/1"
    assert _link_for(client, project, source, doi="https://doi.org/10.1234/ABC.5") == "https://doi.org/10.1234/abc.5"


def test_an_extraction_made_under_an_older_schema_version_stays_in_the_matrix_and_says_which_version():
    client, project, source = _world()
    old = _row(project, source, "Old schema answer", verified=True, version="default@1")
    data = client.get(f"/api/projects/{project}/evidence-matrix").json()
    paper = data["papers"][0]
    assert paper["extraction_id"] == old
    assert paper["extraction_schema_version"] == "default@1"
    assert paper["cells"]["research_question"]["value"] == "Old schema answer"


def test_a_verified_older_schema_finding_is_counted_unstructured_by_the_contradictions_endpoint():
    client, project, source = _world()
    when = datetime(2026, 10, 1, tzinfo=timezone.utc)
    with SessionLocal() as db:
        db.add(Extraction(
            project_id=uuid.UUID(project), source_id=uuid.UUID(source), schema_version="default@1",
            fields_json={"key_findings": [{"statement": "Training increases retention", "effect_size": None, "p_or_ci": None}]},
            evidence_spans={"key_findings": {"quote": "Retention rose", "page": 2}},
            verified_by_human=True, verified_by="tester", verified_at=when, extracted_by="human", extractor="tester",
            created_at=when, updated_at=when,
        ))
        db.commit()
    body = client.get(f"/api/projects/{project}/evidence-matrix/contradictions").json()
    assert body["unstructured_findings"] == 1
    assert body["conflicts"] == body["inconsistent"] == body["agreements"] == []


def _store_pdf(source: str) -> None:
    with SessionLocal() as db:
        db.get(Source, uuid.UUID(source)).fulltext_path = f"stored/{source}.pdf"
        db.commit()


def _task(project: str, source: str, task_type: str, status: TaskStatus, schema: str | None = None, error: str | None = None) -> None:
    payload = {"source_id": source, **({"schema_name": schema} if schema else {})}
    with SessionLocal() as db:
        db.add(Task(project_id=uuid.UUID(project), type=task_type, payload=payload, status=status, error=error))
        db.commit()


def _paper(client, project: str, schema: str = "default") -> dict:
    return client.get(f"/api/projects/{project}/evidence-matrix?schema_name={schema}").json()["papers"][0]


def test_a_failed_fetch_is_not_shown_as_an_extraction_failure_once_a_pdf_is_stored():
    client, project, source = _world()
    _task(project, source, "fulltext_fetch", TaskStatus.failed, error="OA provider returned nothing")
    _store_pdf(source)  # uploaded manually after the failed fetch
    paper = _paper(client, project)
    assert paper["task_status"] is None and paper["task_error"] is None


def test_an_active_fetch_is_still_reported_when_a_pdf_is_stored():
    client, project, source = _world()
    _store_pdf(source)
    _task(project, source, "fulltext_fetch", TaskStatus.running)
    assert _paper(client, project)["task_status"] == "running"


def test_the_matrix_shows_only_the_selected_schemas_extraction_task():
    client, project, source = _world()
    _store_pdf(source)
    _task(project, source, "ai_extraction", TaskStatus.failed, schema="other", error="other schema failed")
    _task(project, source, "ai_extraction", TaskStatus.running, schema="default")
    assert _paper(client, project)["task_status"] == "running"
    assert _paper(client, project)["task_error"] is None


def test_a_running_extraction_task_outranks_an_older_failed_one():
    client, project, source = _world()
    _store_pdf(source)
    _task(project, source, "ai_extraction", TaskStatus.failed, schema="default", error="first try failed")
    assert _paper(client, project)["task_status"] == "failed"
    _task(project, source, "ai_extraction", TaskStatus.queued, schema="default")
    assert _paper(client, project)["task_status"] == "queued"


def test_csv_export_carries_each_cells_value_status_quote_page_and_section_and_the_review_state():
    client, project, source = _world()
    with SessionLocal() as db:
        db.add(Extraction(project_id=uuid.UUID(project), source_id=uuid.UUID(source), schema_version="default@2",
                          fields_json={"research_question": "Why?"},
                          evidence_spans={"research_question": {"quote": "We ask why", "page": 3, "section": "Introduction"}},
                          verified_by_human=True, verified_by="tester", verified_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
                          extracted_by="human", extractor="tester"))
        db.commit()
    response = client.get(f"/api/projects/{project}/evidence-matrix/export.csv")
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 1
    row = rows[0]
    assert row["source_id"] == source and row["title"] == "One paper"
    assert row["schema_version"] == "default@2" and row["verified_by_human"] == "true"
    assert (row["research_question_value"], row["research_question_quote"], row["research_question_page"],
            row["research_question_section"]) == ("Why?", "We ask why", "3", "Introduction")
    assert row["research_question_status"] == "checked"


def test_csv_export_marks_an_unextracted_paper_and_keeps_its_cells_empty():
    client, project, source = _world()
    rows = list(csv.DictReader(io.StringIO(client.get(f"/api/projects/{project}/evidence-matrix/export.csv").content.decode("utf-8-sig"))))
    assert rows[0]["extraction_id"] == "" and rows[0]["verified_by_human"] == "false"
    assert rows[0]["research_question_status"] == "not_extracted" and rows[0]["research_question_quote"] == ""
