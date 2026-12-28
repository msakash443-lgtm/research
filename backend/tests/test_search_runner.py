import uuid

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.connectors.base import ConnectorBase, ConnectorError, PaperRecord, SearchPage, SearchRequest
from app.database import SessionLocal
from app.models import AuditEvent, Project, SearchQuery, Source, User
from app.search_query import BooleanQuery, ConceptBlock
from app.search_runner import SearchError, SearchFailed, diff_runs, rerun_search, run_search

QUERY = BooleanQuery(blocks=(ConceptBlock(label="a", terms=("remote work", "telework")), ConceptBlock(label="b", terms=("productivity",))))


def rec(i, title=None, doi=None, year=2020, authors=("Ada Lovelace",)):
    return PaperRecord(
        connector="openalex",
        external_id=f"W{i}",
        title=title or f"A sufficiently long distinct title number {i} about work",
        doi=doi,
        year=year,
        authors=authors,
    )


class FakeConnector(ConnectorBase):
    name = "openalex"

    def __init__(self, records, page=2, total=None, fail_on_page=None):
        self.records, self.page, self.total, self.fail_on_page = list(records), page, total, fail_on_page
        self.requests: list[SearchRequest] = []

    def search(self, request: SearchRequest) -> SearchPage:
        self.requests.append(request)
        n = len(self.requests)
        if self.fail_on_page == n:
            raise ConnectorError("boom with secret-ish detail")
        start = int(request.cursor or 0)
        chunk = self.records[start : start + min(self.page, request.limit)]
        nxt = start + len(chunk)
        return SearchPage(records=tuple(chunk), total=self.total, next_cursor=str(nxt) if nxt < len(self.records) else None)


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "connectors_enabled", ["openalex"])


def setup():
    db = SessionLocal()
    user = User(email=f"{uuid.uuid4()}@example.org", display_name="O")
    db.add(user)
    db.flush()
    project = Project(owner_id=user.id, title="P")
    db.add(project)
    db.flush()
    return db, project


def test_run_records_query_filters_counts_and_results():
    db, project = setup()
    with db:
        conn = FakeConnector([rec(i) for i in range(5)], total=1234)
        row = run_search(db, project=project, actor="u1", connector=conn, query=QUERY, filters={"year_from": 2015})
        db.commit()
        assert row.version == 1 and row.database == "openalex"
        assert row.query_string == '(remote work OR telework) AND (productivity)'
        assert row.filters == {"year_from": 2015}
        assert row.run_at is not None and row.created_by == "u1"
        assert row.n_results == 5
        assert row.counts == {
            "retrieved": 5, "repeated_ids": 0, "unique": 5, "duplicates_removed": 0,
            "reported_total": 1234, "truncated": False, "max_results": 500, "skipped_records": 0, "cache_bypassed": True,
        }
        assert [r["id"] for r in row.results] == [f"openalex:W{i}" for i in range(5)]
        assert row.results[0]["title"].startswith("A sufficiently long")
        assert row.results[0]["year"] == 2020
        sources = db.scalars(select(Source).where(Source.project_id == project.id)).all()
        assert len(sources) == 5
        assert all(source.metadata_verified is False and source.origin == "retrieved" for source in sources)
        assert all(source.ingest_key and source.found_via["method"] == "database_search" for source in sources)
        assert row.exact is False and any("OpenAlex" in caveat for caveat in row.caveats)
        assert len(conn.requests) == 3  # paged 2 + 2 + 1
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "search.run"))
        assert event.actor == "u1" and event.payload_json["counts"]["unique"] == 5
        assert "remote work" not in str(event.payload_json)


def test_duplicates_are_counted_and_removed():
    db, project = setup()
    with db:
        records = [
            rec(1, doi="10.1234/x"),
            rec(2, doi="10.1234/X"),  # same DOI as 1
            rec(3, title="Shared title long enough to be identifying", year=2019),
            rec(4, title="Shared Title long enough to be identifying", year=2019),  # same work key
            rec(5),
            rec(5),  # same id repeated across pages
        ]
        row = run_search(db, project=project, actor="u", connector=FakeConnector(records), query=QUERY)
        assert row.counts["retrieved"] == 6
        assert row.counts["repeated_ids"] == 1
        assert row.counts["unique"] == 3
        assert row.counts["duplicates_removed"] == 3
        assert row.n_results == 3
        assert row.results[0]["doi"] == "10.1234/x"


def test_result_cap_is_reported_as_truncated():
    db, project = setup()
    with db:
        conn = FakeConnector([rec(i) for i in range(10)], page=3)
        row = run_search(db, project=project, actor="u", connector=conn, query=QUERY, max_results=4)
        assert row.counts["retrieved"] == 4 and row.counts["truncated"] is True
        assert [r.limit for r in conn.requests] == [4, 1]


def test_no_truncation_flag_when_everything_fits():
    db, project = setup()
    with db:
        row = run_search(db, project=project, actor="u", connector=FakeConnector([rec(i) for i in range(4)], page=2), query=QUERY, max_results=4)
        assert row.counts["truncated"] is False and row.counts["retrieved"] == 4


def test_connector_provider_cap_is_recorded_as_truncated():
    db, project = setup()
    with db:
        conn = FakeConnector([rec(i) for i in range(5)])
        conn.last_search_capped = True
        row = run_search(db, project=project, actor="u", connector=conn, query=QUERY, max_results=10)

        assert row.counts["truncated"] is True


class PagesConnector(ConnectorBase):
    """Replies with the given (records, next_cursor) pages in turn, then repeats the last one."""

    name = "openalex"

    def __init__(self, *pages):
        self.pages, self.cursors = pages, []

    def search(self, request: SearchRequest) -> SearchPage:
        self.cursors.append(request.cursor)
        records, cursor = self.pages[min(len(self.cursors), len(self.pages)) - 1]
        return SearchPage(records=tuple(records), next_cursor=cursor(len(self.cursors)) if callable(cursor) else cursor)


def test_an_empty_page_with_a_continuation_does_not_end_the_search():
    db, project = setup()
    with db:
        conn = PagesConnector(([], "b"), ([rec(1)], "c"), ([], "d"), ([rec(2)], None))
        row = run_search(db, project=project, actor="u", connector=conn, query=QUERY)
        assert conn.cursors == [None, "b", "c", "d"]
        assert row.n_results == 2 and row.counts["truncated"] is False


@pytest.mark.parametrize(
    "last_page,requests",
    [
        pytest.param(([], lambda n: f"cursor-{n}"), 1 + 10, id="endless-empty-pages"),
        pytest.param(([rec(1)], "same"), 3, id="a-cursor-that-repeats"),
    ],
)
def test_a_service_that_never_finishes_is_stopped_and_reported_as_incomplete(last_page, requests):
    db, project = setup()
    with db:
        conn = PagesConnector(([rec(1)], "first"), last_page)
        row = run_search(db, project=project, actor="u", connector=conn, query=QUERY)
        assert len(conn.cursors) == requests
        assert row.n_results == 1 and row.counts["truncated"] is True
        assert any("no further usable records" in caveat for caveat in row.caveats)


def test_a_first_page_failure_saves_nothing_but_logs_and_raises():
    db, project = setup()
    with db:
        with pytest.raises(SearchFailed):
            run_search(db, project=project, actor="u", connector=FakeConnector([rec(i) for i in range(5)], fail_on_page=1), query=QUERY)
        db.commit()
        assert db.scalar(select(SearchQuery).where(SearchQuery.project_id == project.id)) is None
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "search.failed"))
        assert event.payload_json["error"] == "ConnectorError"
        assert "secret" not in str(event.payload_json)


def test_a_later_page_failure_keeps_what_was_collected_and_notes_a_caveat():
    db, project = setup()
    with db:
        conn = FakeConnector([rec(i) for i in range(5)], page=2, fail_on_page=2)
        row = run_search(db, project=project, actor="u", connector=conn, query=QUERY)
        db.commit()
        assert row.counts["retrieved"] == 2 and row.counts["truncated"] is True
        assert row.n_results == 2
        assert any("stopped paging after page 1" in c for c in row.caveats)
        assert "FakeConnector" not in str(row.caveats)  # exception text, not the Python repr, is kept
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "search.run")) is not None
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "search.failed")) is None


def test_rerun_repeats_same_string_and_filters_as_next_version_and_diffs():
    db, project = setup()
    with db:
        first = run_search(db, project=project, actor="u", connector=FakeConnector([rec(1), rec(2)]), query=QUERY, filters={"year_from": 2010})
        again = FakeConnector([rec(2), rec(3)])
        second = rerun_search(db, project=project, actor="u2", connector=again, search_id=first.search_id)
        assert second.version == 2 and second.search_id == first.search_id
        assert again.requests[0].query == first.query_string
        assert again.requests[0].filters == {"year_from": 2010}
        assert second.created_by == "u2"
        assert diff_runs(first, second) == {"added": ["openalex:W3"], "removed": ["openalex:W1"]}
        third = rerun_search(db, project=project, actor="u", connector=FakeConnector([]), search_id=first.search_id)
        assert third.version == 3 and third.n_results == 0 and third.results == []


def test_every_rerun_keeps_the_original_result_cap():
    db, project = setup()
    with db:
        many = [rec(i) for i in range(10)]
        first = run_search(db, project=project, actor="u", connector=FakeConnector(many), query=QUERY, max_results=3)
        for version in (2, 3):
            again = rerun_search(db, project=project, actor="u", connector=FakeConnector(many), search_id=first.search_id)
            assert (again.version, again.counts["retrieved"], again.counts["max_results"]) == (version, 3, 3)


def test_rerun_refuses_unknown_search_other_project_or_other_database():
    db, project = setup()
    with db:
        first = run_search(db, project=project, actor="u", connector=FakeConnector([rec(1)]), query=QUERY)
        with pytest.raises(SearchError):
            rerun_search(db, project=project, actor="u", connector=FakeConnector([]), search_id=uuid.uuid4())
        other = Project(owner_id=project.owner_id, title="Other")
        db.add(other)
        db.flush()
        with pytest.raises(SearchError):  # another project's search is invisible
            rerun_search(db, project=other, actor="u", connector=FakeConnector([]), search_id=first.search_id)
        wrong = FakeConnector([])
        wrong.name = "crossref"
        with pytest.raises(SearchError):
            rerun_search(db, project=project, actor="u", connector=wrong, search_id=first.search_id)


def test_disabled_connector_and_bad_cap_are_refused_before_any_call(monkeypatch):
    db, project = setup()
    with db:
        conn = FakeConnector([rec(1)])
        monkeypatch.setattr(get_settings(), "connectors_enabled", [])
        with pytest.raises(SearchError):
            run_search(db, project=project, actor="u", connector=conn, query=QUERY)
        monkeypatch.setattr(get_settings(), "connectors_enabled", ["openalex"])
        for bad in (0, 2001):
            with pytest.raises(SearchError):
                run_search(db, project=project, actor="u", connector=conn, query=QUERY, max_results=bad)
        assert conn.requests == []


def test_inexact_adaptation_is_kept_with_the_record():
    db, project = setup()
    with db:
        wild = BooleanQuery(blocks=(ConceptBlock(label="a", terms=("employ*",)),))
        row = run_search(db, project=project, actor="u", connector=FakeConnector([rec(1)]), query=wild)
        assert row.exact is False and row.caveats
        again = rerun_search(db, project=project, actor="u", connector=FakeConnector([rec(1)]), search_id=row.search_id)
        assert again.exact is False and again.caveats == row.caveats


class BulkConnector(FakeConnector):
    """Relevance `search` plus a Boolean `boolean_search` whose pages ignore `limit` (like S2 bulk, M1.5.5)."""

    name = "openalex"

    def search(self, request: SearchRequest) -> SearchPage:
        raise AssertionError("a search run must use boolean_search when the connector has it")

    def boolean_search(self, request: SearchRequest) -> SearchPage:
        self.requests.append(request)
        start = int(request.cursor or 0)
        chunk = self.records[start : start + self.page]  # the whole page, whatever the limit
        nxt = start + len(chunk)
        return SearchPage(records=tuple(chunk), total=len(self.records), next_cursor=str(nxt) if nxt < len(self.records) else None)


def test_boolean_search_is_preferred_when_a_connector_offers_it():
    db, project = setup()
    with db:
        conn = BulkConnector([rec(i) for i in range(5)], page=1000)
        row = run_search(db, project=project, actor="u", connector=conn, query=QUERY, max_results=10)
        assert row.counts["retrieved"] == 5 and row.counts["truncated"] is False and len(conn.requests) == 1


def test_a_last_page_bigger_than_the_cap_is_cut_and_reported():
    db, project = setup()
    with db:
        conn = BulkConnector([rec(i) for i in range(12)], page=1000)
        row = run_search(db, project=project, actor="u", connector=conn, query=QUERY, max_results=4)
        assert row.counts["retrieved"] == 4 and row.counts["truncated"] is True


def _stored_s2(db, project, caveats, exact=False, text="remote work telework productivity"):
    row = SearchQuery(project_id=project.id, search_id=uuid.uuid4(), database="semantic_scholar", query_string=text,
                      filters={}, version=1, exact=exact, caveats=caveats, counts={"retrieved": 0}, results=[])
    db.add(row)
    db.flush()
    return row


def test_a_semantic_scholar_search_saved_before_bulk_search_is_not_rerun(monkeypatch):
    from app.search_rerun import LEGACY_S2_CAVEAT, rerun_refusal

    monkeypatch.setattr(get_settings(), "connectors_enabled", ["semantic_scholar"])
    db, project = setup()
    with db:
        legacy = _stored_s2(db, project, [LEGACY_S2_CAVEAT + ": the terms are searched together and ranked by similarity."])
        conn = BulkConnector([rec(1)])
        conn.name = "semantic_scholar"
        with pytest.raises(SearchError, match="Start a new search"):
            rerun_search(db, project=project, actor="u", connector=conn, search_id=legacy.search_id)
        assert conn.requests == []  # refused before any call

        current = _stored_s2(db, project, [], exact=True, text='("remote work" | "telework") + ("productivity")')
        assert rerun_refusal(current) is None
        again = rerun_search(db, project=project, actor="u", connector=conn, search_id=current.search_id)
        assert again.version == 2 and again.query_string == current.query_string


def test_the_same_doi_found_by_two_saved_searches_is_stored_as_one_source_in_the_project():
    db, project = setup()
    with db:
        run_search(db, project=project, actor="u", connector=FakeConnector([rec(1, doi="10.1000/shared"), rec(2)]), query=QUERY)
        db.commit()
        run_search(db, project=project, actor="u", connector=FakeConnector([rec(3, doi="10.1000/shared")]), query=QUERY)
        db.commit()
        sources = db.scalars(select(Source).where(Source.project_id == project.id)).all()
        assert len(sources) == 2

def test_doi_result_deduplicates_an_earlier_doi_less_copy():
    db, project = setup()
    record = rec(1, title="A sufficiently long shared title about work", authors=("Ada Lovelace",))
    with db:
        run_search(db, project=project, actor="u", connector=FakeConnector([record]), query=QUERY)
        db.commit()
        run_search(
            db,
            project=project,
            actor="u",
            connector=FakeConnector([
                rec(2, title=record.title, doi="10.1000/shared", authors=record.authors)
            ]),
            query=QUERY,
        )
        db.commit()
        sources = db.scalars(select(Source).where(Source.project_id == project.id)).all()
        assert len(sources) == 1
        assert sources[0].doi is None


def test_doi_less_work_is_deduplicated_across_searches_and_legacy_keys():
    db, project = setup()
    same_work = rec(1, title="A sufficiently long shared title about work", authors=("Ada Lovelace",))
    with db:
        first = run_search(db, project=project, actor="u", connector=FakeConnector([same_work]), query=QUERY)
        db.commit()
        legacy = Source(
            project_id=project.id,
            title="A sufficiently long legacy title about work",
            year=2020,
            authors=["Ada Lovelace"],
            origin="retrieved",
            ingest_key=f"search:{first.search_id}:legacy",
        )
        db.add(legacy)
        db.commit()
        run_search(
            db,
            project=project,
            actor="u",
            connector=FakeConnector([rec(2, title=same_work.title, authors=same_work.authors)]),
            query=QUERY,
        )
        db.commit()
        run_search(
            db,
            project=project,
            actor="u",
            connector=FakeConnector([rec(3, title=legacy.title, authors=legacy.authors)]),
            query=QUERY,
        )
        db.commit()
        sources = db.scalars(select(Source).where(Source.project_id == project.id)).all()
        assert len(sources) == 2
