"""Plan M1.4.7: Web of Science Starter API connector. Offline only."""

import httpx
import pytest
from pydantic import SecretStr

from app.connectors import ConnectorError, NotSupportedError, SearchRequest
from app.connectors.http import ConnectorHttpClient, HttpPolicy
from app.connectors.web_of_science import BASE_URL, MAX_PAGES, WebOfScienceConnector, to_record
from app.search_runner import _collect


def hit(uid="WOS:000123456700001", **overrides):
    value = {
        "uid": uid,
        "title": "Research paper",
        "identifiers": {"doi": "10.1000/TEST"},
        "source": {"sourceTitle": "Journal of Tests", "publishYear": "2021"},
        "names": {"authors": [{"displayName": "Ada Lovelace"}]},
        "abstract": "An abstract.",
    }
    value.update(overrides)
    return value


def make(handler):
    seen = []

    def inner(request):
        seen.append(request)
        response = handler(request)
        return response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)

    http = ConnectorHttpClient(
        "web_of_science", BASE_URL, HttpPolicy(max_retries=0), transport=httpx.MockTransport(inner)
    )
    return WebOfScienceConnector(http=http), seen


def test_the_api_key_travels_as_a_header():
    connector = WebOfScienceConnector(api_key=SecretStr("key"))
    assert connector._http._client.headers["X-ApiKey"] == "key"


def test_normalizes_hit_and_rejects_missing_required_fields():
    record = to_record(hit())
    assert record is not None
    assert record.external_id == "WOS:000123456700001" and record.title == "Research paper"
    assert record.doi == "10.1000/test" and record.year == 2021
    assert record.authors == ("Ada Lovelace",) and record.venue == "Journal of Tests"
    assert to_record(hit(uid="bad")) is None
    degraded = to_record(hit(identifiers={"doi": "bad"}, abstract=""))
    assert degraded.quality_flags == ("invalid_doi", "no_abstract")


def test_search_uses_topic_syntax_filters_page_number_and_total():
    connector, seen = make(
        lambda request: {
            "hits": [hit(), hit(uid="WOS:000123456700002")],
            "metadata": {"total": 60},
        }
    )
    page = connector.search(
        SearchRequest(query='TS=("remote work")', limit=1, cursor="3:2", filters={"year_from": "2018", "year_to": "2022"})
    )
    assert len(page.records) == 2 and page.total == 60 and page.next_cursor == "4:2"
    params = seen[0].url.params
    assert params["db"] == "WOS" and params["q"] == '(TS=("remote work")) AND PY>=2018 AND PY<=2022'
    assert params["limit"] == "2" and params["page"] == "3"


@pytest.mark.parametrize("cap, unusable, stored, truncated", [
    (75, (), 120, True),  # the cap is not a multiple of the page size
    (75, (), 75, False),  # the cap is exactly what there is
    (100, (3,), 120, True),  # a full page with an unusable record leaves an uneven remainder
    (10, (3,), 120, True),  # the same when the first page is already smaller than 50
])
def test_a_capped_search_returns_the_first_distinct_records(cap, unusable, stored, truncated):
    uids = [f"WOS:{n:015d}" for n in range(stored)]

    def service(request):
        page, size = int(request.url.params["page"]), int(request.url.params["limit"])
        start = (page - 1) * size
        hits = [hit(uid=uids[n], **({"title": None} if n in unusable else {})) for n in range(start, min(start + size, stored))]
        return {"hits": hits, "metadata": {"total": stored}}

    records, total, was_truncated, stopped_early = _collect(make(service)[0], "TS=(x)", {}, cap)
    usable = [uid for n, uid in enumerate(uids) if n not in unusable]
    assert [r.external_id for r in records] == usable[:cap]
    assert (total, was_truncated, stopped_early) == (stored, truncated, None)


@pytest.mark.parametrize("cursor", ["2", "2:0", "2:51", "x:50"])
def test_a_cursor_without_a_valid_page_size_is_refused(cursor):
    connector, seen = make(lambda request: {"hits": []})
    with pytest.raises(ConnectorError, match="Invalid cursor"):
        connector.search(SearchRequest(query="x", cursor=cursor))
    assert seen == []


def test_lookup_filters_to_exact_wos_uid_and_rejects_invalid_requests():
    connector, seen = make(lambda request: hit())
    assert connector.get_by_id("WOS:000123456700001").title == "Research paper"
    assert seen[0].url.path.endswith("/documents/WOS:000123456700001")
    missing, _ = make(lambda request: httpx.Response(404, json={}))
    assert missing.get_by_id("WOS:000123456700001") is None
    with pytest.raises(ConnectorError, match="WOS:"):
        connector.get_by_id("10.1000/test")
    with pytest.raises(ConnectorError, match="Unsupported"):
        connector.search(SearchRequest(query="x", filters={"language": "English"}))
    with pytest.raises(ConnectorError, match="unexpected"):
        make(lambda request: {"metadata": {}})[0].search(SearchRequest(query="x"))


def test_page_window_and_unsupported_capabilities_are_explicit():
    connector, _ = make(lambda request: {"hits": []})
    with pytest.raises(ConnectorError, match="5,000"):
        connector.search(SearchRequest(query="x", cursor=f"{MAX_PAGES + 1}:50"))
    with pytest.raises(NotSupportedError):
        connector.get_references("WOS:000123456700001")


