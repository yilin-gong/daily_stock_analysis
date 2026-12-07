"""SEC issuer identity, document validation, historical acceptance and durable cache."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from time import monotonic
from types import SimpleNamespace

import httpx
import pytest

from src.services import us_filing_source as source

_CIK = "0001045810"
_BRK = "0001067983"
_SPCX = "0001181412"
_NOW = datetime(2026, 12, 6, 14, tzinfo=timezone.utc)


def _columns(*filings):
    return dict(zip(source._COLUMNS, map(list, zip(*filings, strict=True)), strict=True))


def _submissions(cik, tickers, *, recent=None, files=None):
    return {"cik": cik, "tickers": tickers, "filings": {"recent": recent or {}, "files": files or []}}


def _fact_data(cik):
    return {"cik": int(cik), "facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": []}}}}}


@pytest.fixture
def db(tmp_path):
    return SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'analysis.db'}")


def _mock_fetch(monkeypatch, replies):
    calls = []

    def request(url, _, *, max_bytes, params=None):
        calls.append((url, params))
        item = replies[url]
        return item if isinstance(item, source._Observation) else source._Observation(item)

    monkeypatch.setattr(source, "_request", request)
    return calls


def test_exact_issuer_valid_documents_bounded_archives_and_cache(db, monkeypatch):
    newest_archive = f"CIK{_CIK}-submissions-003.json"
    older_archive = f"CIK{_CIK}-submissions-002.json"
    omitted_archive = f"CIK{_CIK}-submissions-001.json"
    recent = _columns(
        ("0001045810-26-000004", "10-Q", "2026-08-26", "2026-08-26T16:36:00-04:00", "2026-07-26", "nvda-20260726.htm", ""),
        ("0001045810-26-000006", "8-K", "2026-11-25", "2026-11-25T21:36:00Z", "2026-11-25", "nvda-20261125.htm", "2.02,9.01"),
        ("0001045810-26-000008", "10-Q", "2026-11-30", "2026-12-07T21:36:00Z", "2026-11-25", "future.htm", ""),
        ("0001045810-26-000009", "10-K", "2026-09-01", "2026-09-01T20:36:00Z", "2026-08-12", "../bad.htm", ""),
        ("0001045810-26-000010", "4", "2026-09-01", "2026-09-01T20:36:00Z", "2026-08-12", "form4.htm", ""),
    )
    files = [
        {"name": omitted_archive, "filingTo": "1998-11-01"},
        {"name": "CIK0001234567-submissions-007.json", "filingTo": "2025-11-01"},
        {"name": newest_archive, "filingTo": "2020-11-01"},
        {"name": older_archive, "filingTo": "2009-11-01"},
    ]
    replies = {
        source._TICKERS: {"0": {"cik_str": int(_CIK), "ticker": "NVDA"}},
        source._SUBMISSIONS + f"CIK{_CIK}.json": _submissions(_CIK, ["NVDA"], recent=recent, files=files),
        source._FACTS + f"CIK{_CIK}.json": _fact_data(_CIK),
        source._SUBMISSIONS + newest_archive: _columns(
            ("0001045810-20-000001", "10-K/A", "2020-03-20", "2020-03-20T12:30:00Z", "2020-01-31", "archive.htm", ""),
        ),
        source._SUBMISSIONS + older_archive: _columns(
            ("0001045810-08-000001", "10-K", "2008-03-20", "2008-03-20T12:30:00", "2008-01-31", "older.htm", ""),
        ),
    }
    calls = _mock_fetch(monkeypatch, replies)
    result = source.get_filing_source("nvda.us", db_manager=db, now=_NOW)
    assert (result["symbol"], result["cik"], result["status"], result["reason"]) == ("NVDA", _CIK, "available", None)
    assert result["facts"] == _fact_data(_CIK) and result["archive_limited"]
    assert [row["form"] for row in result["filings"]] == ["8-K", "10-Q", "10-K/A", "10-K"]
    assert [row["accepted_at"] for row in result["filings"]] == [
        "2026-11-25T21:36:00+00:00", "2026-08-26T20:36:00+00:00", "2020-03-20T12:30:00+00:00", None,
    ]
    assert result["filings"][0]["items"] == "2.02,9.01"
    assert result["filings"][1]["url"] == "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000004/nvda-20260726.htm"
    assert len(calls) == 5
    assert source._cache_path(db).is_file()
    assert source.get_filing_source("NVDA", db_manager=SimpleNamespace(_db_url=db._db_url), now=_NOW) == result
    assert len(calls) == 5


def test_public_autocomplete_fallback_uses_exact_share_class_and_caches_issuer(db, monkeypatch):
    # The SEC website directory can be denied even when the SEC search and data hosts are reachable.
    brk_rows = _columns(
        ("0001193125-26-452412", "10-Q", "2026-11-09", "2026-11-09T11:01:15Z", "2026-09-30", "brka-20260930.htm", ""),
    )
    calls = _mock_fetch(monkeypatch, {
        source._TICKERS: source._Observation(reason="provider_unavailable"),
        source._TICKER_SEARCH: {"hits": {"hits": [
            {"_id": "1109354", "_source": {"tickers": "BRKR,BRKRP"}},
            {"_id": _BRK, "_source": {"tickers": "BRK-A, BRK-B"}},
        ]}},
        source._SUBMISSIONS + f"CIK{_BRK}.json": _submissions(_BRK, ["BRK-A", "BRK-B"], recent=brk_rows),
        source._FACTS + f"CIK{_BRK}.json": _fact_data(_BRK),
    })
    one = source.get_filing_source("BRK-B.US", db_manager=db, now=_NOW)
    assert one["status"] == "available" and one["symbol"] == "BRK.B" and one["cik"] == _BRK
    assert calls[1] == (source._TICKER_SEARCH, {"keysTyped": "BRK-B"})
    assert source.get_filing_source("BRK.B", db_manager=db, now=_NOW) == one
    two = source.get_filing_source("BRK.A", db_manager=db, now=_NOW)
    assert two["status"] == "available" and two["cik"] == one["cik"]
    assert calls[4:] == [(source._TICKER_SEARCH, {"keysTyped": "BRK-A"})]
    unknown = source.get_filing_source("BRK", db_manager=db, now=_NOW)
    assert unknown["reason"] == "symbol_not_found" and unknown["cik"] is None


def test_wrong_cik_cannot_yield_any_financial_evidence(db, monkeypatch):
    calls = _mock_fetch(monkeypatch, {
        source._TICKERS: {"0": {"cik_str": int(_CIK), "ticker": "NVDA"}},
        source._SUBMISSIONS + f"CIK{_CIK}.json": _submissions(_BRK, ["BRK-B"]),
    })
    result = source.get_filing_source("NVDA", db_manager=db, now=_NOW)
    assert result["status"] == "unavailable" and result["reason"] == "issuer_mismatch"
    assert result["filings"] == [] and result["facts"] == {}
    assert len(calls) == 2
    assert source.get_filing_source("^GSPC", db_manager=db, now=_NOW)["reason"] == "unsupported_asset"
    assert len(calls) == 2


def test_blocked_directories_resolve_bundled_ticker_using_official_submissions(db, monkeypatch):
    bundled = source._bundled_ticker_map()
    assert bundled["SPCX"] == _SPCX and bundled["NVDA"] == _CIK
    filing = _columns(
        ("0001181412-26-000006", "10-Q", "2026-11-06", "2026-11-06T21:30:00Z", "2026-09-30", "space-20260930.htm", ""),
    )
    calls = _mock_fetch(monkeypatch, {
        source._TICKERS: source._Observation(reason="provider_unavailable"),
        source._TICKER_SEARCH: source._Observation(reason="provider_unavailable"),
        source._SUBMISSIONS + f"CIK{_SPCX}.json": _submissions(_SPCX, ["SPCX"], recent=filing),
        source._FACTS + f"CIK{_SPCX}.json": _fact_data(_SPCX),
    })
    view = source.get_filing_source("SPCX", db_manager=db, now=_NOW)
    assert view["status"] == "available" and view["cik"] == _SPCX
    assert view["filings"][0]["accession"] == "0001181412-26-000006"
    assert len(calls) == 4
    assert source.get_filing_source("SPCX.US", db_manager=db, now=_NOW) == view
    assert len(calls) == 4
    assert source.get_filing_source("ZZZQZ", db_manager=db, now=_NOW)["reason"] == "ticker_unavailable"


@pytest.mark.parametrize("tickers, reason", [(["OTHER"], "issuer_mismatch"), ([], "filings_unavailable")])
def test_bundled_ticker_requires_exact_live_corroboration_before_reading_facts(db, monkeypatch, tickers, reason):
    calls = _mock_fetch(monkeypatch, {
        source._TICKERS: source._Observation(reason="provider_unavailable"),
        source._TICKER_SEARCH: source._Observation(reason="provider_unavailable"),
        source._SUBMISSIONS + f"CIK{_SPCX}.json": _submissions(_SPCX, tickers),
    })
    result = source.get_filing_source("SPCX", db_manager=db, now=_NOW)
    assert result["status"] == "unavailable" and result["reason"] == reason
    assert result["facts"] == {} and result["filings"] == []
    assert len(calls) == 3


def test_bundled_ticker_keeps_malformed_provider_response_temporary(db, monkeypatch):
    calls = _mock_fetch(monkeypatch, {
        source._TICKERS: source._Observation(reason="provider_unavailable"),
        source._TICKER_SEARCH: source._Observation(reason="provider_unavailable"),
        source._SUBMISSIONS + f"CIK{_SPCX}.json": {"error": "not currently available"},
    })
    result = source.get_filing_source("SPCX", db_manager=db, now=_NOW)
    assert result["reason"] == "filings_unavailable"
    assert result["facts"] == {} and result["filings"] == []
    assert len(calls) == 3


def test_sec_effective_filing_date_is_not_the_observation_time(db, monkeypatch):
    actual = _NOW - timedelta(minutes=30)
    recent = _columns(
        ("0001045810-26-000004", "10-Q", "2026-12-07", actual.isoformat(), "2026-09-30", "report.htm", ""),
    )
    _mock_fetch(monkeypatch, {
        source._TICKERS: {"0": {"cik_str": int(_CIK), "ticker": "NVDA"}},
        source._SUBMISSIONS + f"CIK{_CIK}.json": _submissions(_CIK, ["NVDA"], recent=recent),
        source._FACTS + f"CIK{_CIK}.json": source._Observation(reason="not_found"),
    })
    result = source.get_filing_source("NVDA", db_manager=db, now=_NOW)
    assert result["status"] == "partial" and result["reason"] == "facts_unavailable"
    assert result["filings"][0]["filed"] == "2026-12-07"
    assert result["filings"][0]["accepted_at"] == actual.isoformat()
    assert source.get_filing_source("NVDA", db_manager=db, now=actual - timedelta(seconds=1))["filings"] == []


def test_parallel_sec_arrays_never_forge_accepted_time():
    rows = _columns(
        ("0001045810-26-000004", "10-Q", "2026-11-09", "2026-11-09T11:01:15Z", "2026-09-30", "report.htm", ""),
        ("0001045810-26-000008", "10-K", "2026-12-01", "2026-11-09T11:01:15Z", "2026-12-01", "annual.htm", ""),
    )
    rows["acceptanceDateTime"].pop(0)
    assert [row["accepted_at"] for row in source._filings(rows, _CIK)] == [None, None]
    rows["filingDate"].pop(0)
    assert source._filings(rows, _CIK) == []


def test_failed_refresh_keeps_expired_verified_history_through_bounded_stale_window(db, monkeypatch):
    clock = [_NOW.timestamp()]
    monkeypatch.setattr(source, "time", SimpleNamespace(time=lambda: clock[0], monotonic=monotonic))
    recent = _columns(
        ("0001045810-26-000004", "10-Q", "2026-11-09", "2026-11-09T11:01:15Z", "2026-09-30", "report.htm", ""),
    )
    replies = {
        source._TICKERS: {"0": {"cik_str": int(_CIK), "ticker": "NVDA"}},
        source._SUBMISSIONS + f"CIK{_CIK}.json": _submissions(_CIK, ["NVDA"], recent=recent),
        source._FACTS + f"CIK{_CIK}.json": _fact_data(_CIK),
    }
    calls = _mock_fetch(monkeypatch, replies)
    original = source.get_filing_source("NVDA", db_manager=db, now=_NOW)
    assert original["status"] == "available" and original["source_quality"] == "fresh"
    for url in replies:
        replies[url] = source._Observation(reason="provider_unavailable")
    replies[source._TICKER_SEARCH] = source._Observation(reason="provider_unavailable")

    clock[0] += source._TTL_ISSUER + 1
    stale = source.get_filing_source("NVDA", db_manager=db, now=_NOW)
    assert stale["status"] == "partial" and stale["reason"] == "stale_source" and stale["source_quality"] == "stale"
    assert stale["filings"] == original["filings"] and stale["facts"] == original["facts"]
    assert stale["source_fetched_at"] == original["source_fetched_at"] == _NOW.isoformat()
    assert len(calls) == 5
    assert source.get_filing_source("NVDA", db_manager=db, now=_NOW) == stale
    assert len(calls) == 5

    clock[0] = _NOW.timestamp() + source._MAX_STALE_AGE + 1
    expired = source.get_filing_source("NVDA", db_manager=db, now=_NOW)
    assert expired["status"] == "unavailable" and expired["source_quality"] == "unavailable"
    assert expired["facts"] == {} and expired["filings"] == []


def test_sec_transport_does_not_redirect_or_read_oversized_body(monkeypatch):
    requests = []

    def handle(request):
        requests.append((str(request.url), request.headers["User-Agent"]))
        if request.url.path.endswith("/redirect"):
            return httpx.Response(302, headers={"Location": "https://unrelated.test/leak"})
        return httpx.Response(200, content=b"x" * 200)

    @contextmanager
    def stream(*args, **kwargs):
        with httpx.Client(transport=httpx.MockTransport(handle)) as client, client.stream(*args, **kwargs) as response:
            yield response

    monkeypatch.setattr(source.httpx, "stream", stream)
    monkeypatch.setattr(source, "_RATE_SPACING", 0)
    monkeypatch.setattr(source, "_NEXT_REQUEST_AT", 0)
    monkeypatch.delenv("DSA_SEC_USER_AGENT", raising=False)
    assert source._request("https://data.sec.gov/redirect", monotonic() + 2, max_bytes=100).reason == "provider_unavailable"
    assert source._request("https://data.sec.gov/excess", monotonic() + 2, max_bytes=100).reason == "provider_payload_invalid"
    assert len(requests) == 2 and all("DailyStockAnalysis" in entry[1] for entry in requests)
    monkeypatch.setenv("DSA_SEC_USER_AGENT", "Example application contact@example.test")
    source._request("https://data.sec.gov/excess", monotonic() + 2, max_bytes=100)
    assert requests[-1][1] == "Example application contact@example.test"
