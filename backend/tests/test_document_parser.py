"""Untrusted PDFs and DOCX files are parsed in a limited child process, and a parsed text is reused (X.300.2)."""

import io

import pytest
from pypdf import PdfWriter
from pypdf.generic import NameObject, StreamObject

from app import docx_text, document_parser, fulltext
from app.config import get_settings
from app.document_parser import ParseLimitExceeded, ParserUnavailable, read_docx, read_pdf
from app.docx_text import DocxTooLong, extract_docx_text
from app.fulltext import NoExtractableText, PdfTooManyPages, PdfUnreadable, extract_pdf_text
from app.object_storage import get_object_store
from tests.api_helpers import create_project, create_source, sign_in
from tests.test_docx_text import _docx
from tests.test_fulltext import PAPER, make_pdf


@pytest.fixture(autouse=True)
def _fresh_parser(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "object_storage_root", str(tmp_path / "objects"))
    document_parser._reuse.clear()
    document_parser._slots.cache_clear()
    yield
    document_parser._reuse.clear()
    document_parser._slots.cache_clear()


def _limit(monkeypatch, **limits):
    for name, value in limits.items():
        monkeypatch.setattr(get_settings(), f"document_parse_{name}", value)


def _count_runs(monkeypatch):
    runs = []
    real = document_parser._run
    monkeypatch.setattr(document_parser, "_run", lambda *args: runs.append(args[0]) or real(*args))
    return runs


def _memory_hungry_pdf():
    """A 40 kB PDF whose one page expands to four million text operators."""
    writer = PdfWriter(clone_from=io.BytesIO(make_pdf([["x"]])))
    stream = StreamObject()
    stream.set_data(b"BT /F1 11 Tf " + b"(x) Tj " * 4_000_000 + b"ET")
    writer.pages[0][NameObject("/Contents")] = writer._add_object(stream.flate_encode())
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _upload(client, project_id, source_id, data):
    return client.post(
        f"/api/projects/{project_id}/sources/{source_id}/fulltext/upload",
        content=data, headers={"content-type": "application/pdf"},
    )


def test_the_child_process_returns_exactly_what_the_parsers_extract():
    pdf = make_pdf(PAPER + [[]])
    docx = _docx(lambda d: (d.add_heading("Étude “A”", level=1), d.add_paragraph("Zwölf Kliniken, 日本語.")))

    assert read_pdf(pdf, max_pages=10) == extract_pdf_text(pdf, max_pages=10)
    assert read_docx(docx, max_paragraphs=10) == extract_docx_text(docx, max_paragraphs=10)


def test_neither_format_is_parsed_in_the_calling_process(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("parsed in the calling process")

    docx = _docx(lambda d: d.add_paragraph("Body text."))
    monkeypatch.setattr(fulltext, "PdfReader", refuse)
    monkeypatch.setattr(docx_text, "Document", refuse)

    assert read_pdf(make_pdf(PAPER), max_pages=10).find_quote("412 nurses")
    assert read_docx(docx, max_paragraphs=10).text == "Body text."


@pytest.mark.parametrize(
    ("read", "error"),
    [
        (lambda: read_pdf(b"%PDF-1.4 nothing", max_pages=10), PdfUnreadable),
        (lambda: read_pdf(make_pdf(PAPER), max_pages=1), PdfTooManyPages),
        (lambda: read_pdf(make_pdf([[]]), max_pages=10), NoExtractableText),
        (lambda: read_docx(_docx(lambda d: [d.add_paragraph(line) for line in "ab"]), max_paragraphs=1), DocxTooLong),
    ],
)
def test_the_reason_a_document_is_refused_survives_the_process_boundary(read, error):
    with pytest.raises(error):
        read()


def test_a_parse_over_the_time_limit_is_killed_and_refused(monkeypatch):
    _limit(monkeypatch, timeout_seconds=0.05)

    with pytest.raises(ParseLimitExceeded, match="DOCUMENT_PARSE_TIMEOUT_SECONDS"):
        read_pdf(make_pdf(PAPER), max_pages=10)


def test_a_parse_over_the_memory_limit_is_refused_as_that_and_not_as_unreadable(monkeypatch):
    _limit(monkeypatch, memory_mb=256)

    with pytest.raises(ParseLimitExceeded, match="DOCUMENT_PARSE_MEMORY_MB"):
        read_pdf(_memory_hungry_pdf(), max_pages=10)


def test_a_text_over_the_output_limit_is_refused(monkeypatch):
    _limit(monkeypatch, max_output_bytes=100)

    with pytest.raises(ParseLimitExceeded, match="DOCUMENT_PARSE_MAX_OUTPUT_BYTES"):
        read_pdf(make_pdf(PAPER), max_pages=10)


def test_the_child_process_does_not_inherit_the_applications_environment(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "must-not-leak")
    seen = {}
    real = document_parser.subprocess.Popen
    monkeypatch.setattr(document_parser.subprocess, "Popen", lambda argv, **kwargs: seen.update(kwargs) or real(argv, **kwargs))

    read_pdf(make_pdf(PAPER), max_pages=10)

    assert set(seen["env"]) <= {"SYSTEMROOT", "PATH", "LD_LIBRARY_PATH"}


def test_a_text_is_reused_only_for_the_same_bytes_and_the_same_cap(monkeypatch):
    runs = _count_runs(monkeypatch)
    pdf = make_pdf(PAPER)

    first = read_pdf(pdf, max_pages=10)
    assert read_pdf(pdf, max_pages=10) == first
    assert len(runs) == 1

    read_pdf(make_pdf(PAPER[:1]), max_pages=10)
    assert len(runs) == 2
    with pytest.raises(PdfTooManyPages):
        read_pdf(pdf, max_pages=1)


def test_reused_texts_stay_within_their_size_and_the_oldest_goes_first():
    reuse = document_parser._Reuse(10)
    a, b, c, d = (("pdf", 1, name) for name in "abcd")
    reuse.put(a, b"1234")
    reuse.put(b, b"1234")
    reuse.get(a)
    reuse.put(c, b"1234")
    reuse.put(d, b"larger than all")

    assert [reuse.get(key) for key in (a, b, c, d)] == [b"1234", None, b"1234", None]


def test_reading_a_stored_pdf_reuses_the_text_checked_at_upload_but_not_after_the_file_is_gone(monkeypatch):
    runs = _count_runs(monkeypatch)
    client = sign_in("parser-reuse@example.com")
    project_id = create_project(client, "Parser")
    source_id = create_source(client, project_id, "Paper", evidence_excerpt="x")
    uploaded = _upload(client, project_id, source_id, make_pdf(PAPER))
    url = f"/api/projects/{project_id}/sources/{source_id}/fulltext"

    assert uploaded.status_code == 201, uploaded.text
    assert "412 nurses" in client.get(url).json()["text"]
    assert len(runs) == 1

    get_object_store(get_settings()).delete(uploaded.json()["fulltext_path"])
    assert client.get(url).status_code == 404


def test_an_upload_over_a_limit_is_refused_and_not_stored(monkeypatch):
    client = sign_in("parser-limit@example.com")
    project_id = create_project(client, "Parser")
    source_id = create_source(client, project_id, "Paper", evidence_excerpt="x")
    _limit(monkeypatch, max_output_bytes=100)

    response = _upload(client, project_id, source_id, make_pdf(PAPER))

    assert response.status_code == 422
    assert "DOCUMENT_PARSE_MAX_OUTPUT_BYTES" in response.json()["detail"]
    assert client.get(f"/api/projects/{project_id}/sources").json()[0]["fulltext_path"] is None


def test_a_parser_that_fails_or_is_busy_is_a_503_and_not_blamed_on_the_document(monkeypatch, tmp_path):
    client = sign_in("parser-down@example.com")
    project_id = create_project(client, "Parser")
    source_id = create_source(client, project_id, "Paper", evidence_excerpt="x")
    crashing = tmp_path / "crash.py"
    crashing.write_text("raise SystemExit(7)", encoding="utf-8")

    with monkeypatch.context() as patch:
        patch.setattr(document_parser, "CHILD", crashing)
        crashed = _upload(client, project_id, source_id, make_pdf(PAPER))
    with monkeypatch.context() as patch:
        patch.setattr(document_parser.sys, "executable", str(tmp_path / "no-python"))
        missing = _upload(client, project_id, source_id, make_pdf(PAPER))
    assert (crashed.status_code, missing.status_code) == (503, 503)

    _limit(monkeypatch, max_concurrent=1, timeout_seconds=0.05)
    document_parser._slots.cache_clear()
    with document_parser._slots():
        with pytest.raises(ParserUnavailable, match="Too many documents"):
            read_pdf(make_pdf(PAPER), max_pages=10)

    assert client.get(f"/api/projects/{project_id}/sources").json()[0]["fulltext_path"] is None
