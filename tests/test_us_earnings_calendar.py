from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import pytest

from src.services import us_earnings_calendar as calendar


_NOW = datetime(2026, 12, 5, 3, tzinfo=timezone.utc)  # December 4 in New York
_CSV = b"""symbol,name,reportDate,fiscalDateEnding,estimate,currency,timeOfTheDay
MSFT,Microsoft,2026-12-08,2026-11-30,2.34,USD,post-market
BRK.B,Berkshire Hathaway,2026-12-08,2026-11-30,,USD,bmo
AAPL,Apple,2026-12-04,2026-11-30,-.71,USD,dmh
MSFT,Duplicate,2026-12-08,2026-11-30,0,USD,
SBUX,Starbucks,2026-12-29,not-date,nan,USD,unknown value
DOGE/USD,Wrong symbol,2026-12-08,,1,USD,
OLD,Out of range,2025-12-08,,1,USD,
BAD,Bad date,2026-2-3,,1,USD,
"""


@pytest.fixture
def config(tmp_path):
    return SimpleNamespace(alphavantage_api_key="secret-test-key", database_path=str(tmp_path / "configured.db"))


def test_csv_uses_strict_fields_and_market_day():
    invalid_rows = "ß,Non-ASCII symbol,2026-12-08,2026-11-30,2.34,USD,post-market\nPART,Short row,2026-12-08\n"
    parsed = calendar._parse_csv(_CSV + invalid_rows.encode(), date(2026, 12, 4))

    assert [row.symbol for row in parsed] == ["AAPL", "BRK.B", "MSFT", "SBUX"]
    assert parsed[0].report_date == date(2026, 12, 4)
    assert parsed[0].estimate == -0.71
    assert [row.time_of_day for row in parsed] == ["during_session", "before_open", "after_close", "unknown"]
    assert parsed[1].estimate is None
    assert parsed[2].estimate == 2.34
    assert parsed[2].name == "Microsoft"
    assert parsed[3].fiscal_date_ending is None
    assert parsed[3].estimate is None


def test_daily_snapshot_survives_calls_and_quota_error(config, monkeypatch, tmp_path):
    calls = []

    def fetch(key):
        calls.append(key)
        if len(calls) == 1:
            return _CSV
        return b'{"Information":"You have reached the rate limit. 25 requests per day."}'

    monkeypatch.setattr(calendar, "_fetch_csv", fetch)
    first = calendar.get_us_earnings_calendar(config=config, now=_NOW)
    assert first.status == "ready"
    assert first.fetched_at == _NOW
    assert calendar.get_us_earnings_calendar(config=config, now=_NOW + timedelta(hours=1)) == first
    assert len(calls) == 1

    new_day = _NOW + timedelta(hours=2)
    stale = calendar.get_us_earnings_calendar(config=config, now=new_day)
    assert stale.status == "stale"
    assert stale.reason == "quota"
    assert stale.events == first.events
    assert stale.fetched_at == first.fetched_at
    assert calendar.get_us_earnings_calendar(config=config, now=new_day) == stale
    assert len(calls) == 2
    assert b"secret-test-key" not in next(tmp_path.glob("*.sqlite3")).read_bytes()


def test_only_one_concurrent_request_claims_the_shared_daily_fetch(config, monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def fetch(_key):
        started.set()
        assert release.wait(5)
        return _CSV

    monkeypatch.setattr(calendar, "_fetch_csv", fetch)
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(calendar.get_us_earnings_calendar, config=config, now=_NOW)
        try:
            assert started.wait(5)
            parallel = calendar.get_us_earnings_calendar(config=config, now=_NOW)
            assert parallel == calendar.EarningsCalendarSnapshot(
                "unavailable", "refresh_incomplete", attempted_on=date(2026, 12, 4),
            )
        finally:
            release.set()
        assert first.result(timeout=5).status == "ready"


def test_missing_key_does_not_create_cache_or_fetch(config, monkeypatch, tmp_path):
    config.alphavantage_api_key = " "
    monkeypatch.setattr(calendar, "_fetch_csv", lambda _: pytest.fail("Unexpected Alpha Vantage request"))

    assert calendar.get_us_earnings_calendar(config=config, now=_NOW) == calendar.EarningsCalendarSnapshot(
        "unconfigured", "missing_key",
    )
    assert list(tmp_path.iterdir()) == []


def test_removed_key_still_returns_previously_cached_events(config, monkeypatch):
    monkeypatch.setattr(calendar, "_fetch_csv", lambda _: _CSV)
    ready = calendar.get_us_earnings_calendar(config=config, now=_NOW)
    config.alphavantage_api_key = None
    monkeypatch.setattr(calendar, "_fetch_csv", lambda _: pytest.fail("Unexpected Alpha Vantage request"))

    past = calendar.get_us_earnings_calendar(config=config, now=_NOW + timedelta(days=1))
    assert past == calendar.EarningsCalendarSnapshot("stale", "missing_key", ready.fetched_at, ready.events, ready.attempted_on)


def test_cache_only_does_not_create_cache_or_claim_a_new_day(config, monkeypatch, tmp_path):
    monkeypatch.setattr(calendar, "_fetch_csv", lambda _: pytest.fail("Unexpected Alpha Vantage request"))
    missing = calendar.get_us_earnings_calendar(config=config, now=_NOW, cache_only=True)
    assert (missing.status, missing.reason) == ("unavailable", "cache_missing")
    assert not list(tmp_path.iterdir())

    monkeypatch.setattr(calendar, "_fetch_csv", lambda _: _CSV)
    ready = calendar.get_us_earnings_calendar(config=config, now=_NOW)
    monkeypatch.setattr(calendar, "_fetch_csv", lambda _: pytest.fail("Unexpected Alpha Vantage request"))
    assert calendar.get_us_earnings_calendar(config=config, now=_NOW, cache_only=True) == ready

    tomorrow = _NOW + timedelta(days=1)
    cached = calendar.get_us_earnings_calendar(config=config, now=tomorrow, cache_only=True)
    assert (cached.status, cached.events) == ("stale", ready.events)

    monkeypatch.setattr(calendar, "_fetch_csv", lambda _: _CSV)
    assert calendar.get_us_earnings_calendar(config=config, now=tomorrow).fetched_at == tomorrow


@pytest.mark.parametrize("payload,reason", [
    (b"symbol,reportDate\n", "invalid_response"),
    (b'{"Information":"Invalid API key: secret-test-key"}', "authorization"),
    (b"symbol,reportDate\n'AAPL,not-a-date\n", "invalid_response"),
    (b"<html>unexpected</html>", "invalid_response"),
])
def test_bad_payload_does_not_replace_or_retry(config, monkeypatch, payload, reason):
    responses = iter([_CSV, payload])
    monkeypatch.setattr(calendar, "_fetch_csv", lambda _: next(responses))

    ready = calendar.get_us_earnings_calendar(config=config, now=_NOW)
    stale = calendar.get_us_earnings_calendar(config=config, now=_NOW + timedelta(days=1))
    assert stale.status == "stale" and stale.reason == reason
    assert stale.events == ready.events
    assert calendar.get_us_earnings_calendar(config=config, now=_NOW + timedelta(days=1)) == stale


@pytest.mark.parametrize("declared_size,chunks,reason", [
    (None, [b"xxxx", b"xxxx"], "invalid_response"),
    ("10", [], "invalid_response"),
    ("5", [b"3"], "transport"),
])
def test_http_request_and_body_limits(monkeypatch, declared_size, chunks, reason):
    stream = iter(chunks)

    class Response:
        headers = {"Content-Length": declared_size}
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def read1(self, _size):
            return next(stream, b"")

    class Opener:
        def open(self, request, timeout):
            url = urlparse(request.full_url)
            assert url.scheme == "https" and url.hostname == "www.alphavantage.co"
            assert parse_qs(url.query) == {"function": ["EARNINGS_CALENDAR"], "horizon": ["3month"], "apikey": ["key"]}
            assert timeout == calendar._SOCKET_TIMEOUT
            return Response()

    monkeypatch.setattr(calendar, "build_opener", lambda redirect: Opener())
    monkeypatch.setattr(calendar, "_BODY_LIMIT", 6)
    with pytest.raises(calendar._CalendarFetchError, match=reason):
        calendar._fetch_csv("key")


def test_http_quota_has_sanitized_reason(monkeypatch):
    class Opener:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 429, "quota key", {}, None)

    monkeypatch.setattr(calendar, "build_opener", lambda redirect: Opener())
    with pytest.raises(calendar._CalendarFetchError, match="^quota$"):
        calendar._fetch_csv("key")
