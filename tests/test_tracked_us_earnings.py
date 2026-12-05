"""Shared market calendar fallbacks, uncertainty, and persisted photo-free observations."""

from datetime import date, datetime, timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from src.services import us_earnings_calendar as cal
from src.services import us_public_earnings as yahoo


NOW = datetime(2026, 12, 7, 12, tzinfo=ZoneInfo("America/New_York"))
TODAY = NOW.date()
END = TODAY + timedelta(days=2)


@pytest.fixture
def config(tmp_path):
    return SimpleNamespace(database_path=str(tmp_path / "case.db"), alphavantage_api_key=None, finnhub_api_key=None)


def _fake_event(symbol, day=END, source="nasdaq", certainty="estimated", **details):
    return dict(symbol=symbol, report_date=day.isoformat(), report_date_end=None, source=source, date_certainty=certainty,
                time_of_day="after_close", **details)


def test_nasdaq_requires_actual_calendar_day_and_never_calls_an_estimate_confirmed(monkeypatch):
    fetch = Mock(return_value={"status": {"rCode": 200}, "data": {
        "asOf": "Wed, Dec 9, 2026", "rows": [{"symbol": "AAPL", "epsForecast": "$4.20", "time": "time-after-hours"}],
    }})
    monkeypatch.setattr(cal, "_fetch_calendar_json", fetch)
    [event] = cal._fetch_nasdaq(END)
    assert event == dict(_fake_event("AAPL"), name=None, estimate=4.20, source_url=f"{cal._NASDAQ_PAGE}?date={END}")
    assert fetch.call_args.args[1] == {"date": END.isoformat()}
    with pytest.raises(cal._CalendarFetchError, match="invalid_response"):
        cal._fetch_nasdaq(END - timedelta(days=1))


def test_finnhub_scope_and_negative_result_do_not_confirm_a_calendar_empty(monkeypatch):
    fetch = Mock(return_value={"earningsCalendar": [
        {"date": END.isoformat(), "symbol": "BRK-B", "hour": "amc", "epsEstimate": 3.4},
        {"date": (TODAY - timedelta(days=1)).isoformat(), "symbol": "OTHER"},
        {"date": "not-a-date", "symbol": "FAKE"},
    ]})
    monkeypatch.setattr(cal, "_fetch_calendar_json", fetch)
    [event] = cal._fetch_finnhub("synthetic-credential", TODAY)
    assert event["symbol"] == "BRK.B" and event["date_certainty"] == "estimated"
    assert "source_url" not in event
    url, params, headers = fetch.call_args.args
    assert url == cal._FINNHUB_API and "symbol" not in params
    assert params == {"from": TODAY.isoformat(), "to": (TODAY + timedelta(days=14)).isoformat(), "international": "false"}
    assert headers["X-Finnhub-Token"] == "synthetic-credential"
    _, counts = cal.summarize_tracked_earnings(cal.TrackedEarnings(events=[event]), {"AAPL", "BRK.B"}, start=TODAY, end=END)
    assert counts == {"estimated_date": 1, "unverified": 1}


def test_free_sources_and_negative_observations_are_persisted_and_reused(config, monkeypatch):
    config.finnhub_api_key = "configured-in-test"
    config.alphavantage_api_key = "configured-in-test"
    public = Mock(return_value={
        "SPY": yahoo._QuoteDates(None, None, None, None, None, non_earnings_instrument=True),
        "AVGO": yahoo._QuoteDates(END + timedelta(days=7), None, None, None, None, date_estimate=False),
    })
    nasdaq = Mock(side_effect=lambda day: [_fake_event("AAPL")] if day == END else [])
    finn = Mock(side_effect=AssertionError("An available public date must avoid a key-backed lookup"))
    monkeypatch.setattr(yahoo, "_fetch_quotes", public)
    monkeypatch.setattr(cal, "_fetch_nasdaq", nasdaq)
    monkeypatch.setattr(cal, "_fetch_finnhub", finn)
    first = cal.get_tracked_us_earnings(["AAPL", "SPY", "AVGO"], config=config, now=NOW, end=END, wait_seconds=2)
    seen, counts = cal.summarize_tracked_earnings(first, {"AAPL", "SPY", "AVGO"}, start=TODAY, end=END)
    assert [row["symbol"] for row in seen] == ["AAPL"]
    assert counts == {"estimated_date": 1, "not_applicable": 1, "confirmed_no_event": 1}
    assert public.call_count == 1 and nasdaq.call_count == 3 and not finn.called

    # New scheduler context uses the saved rows even if the providers are offline.
    monkeypatch.setattr(cal, "_JOBS", {})
    second_config = SimpleNamespace(**vars(config))
    second = cal.get_tracked_us_earnings(["AAPL", "SPY", "AVGO"], config=second_config, now=NOW, end=END)
    assert cal.summarize_tracked_earnings(second, {"AAPL", "SPY", "AVGO"}, start=TODAY, end=END) == (seen, counts)
    assert public.call_count == 1 and nasdaq.call_count == 3


def test_configured_providers_run_once_for_missing_rows_after_public_and_reuse_their_empty_results(config, monkeypatch):
    config.finnhub_api_key = "configured-finn"
    config.alphavantage_api_key = "configured-alpha"
    monkeypatch.setattr(yahoo, "_fetch_quotes", lambda _symbols: {})
    monkeypatch.setattr(cal, "_fetch_nasdaq", lambda _day: [])
    finn = Mock(return_value=[_fake_event("AAPL", source="finnhub")])
    alpha = Mock(return_value=b"symbol,name,reportDate,fiscalDateEnding,estimate,currency\nMSFT,Microsoft,2026-12-09,,1.25,USD\n")
    monkeypatch.setattr(cal, "_fetch_finnhub", finn)
    monkeypatch.setattr(cal, "_fetch_csv", alpha)

    for _ in range(2):
        result = cal.get_tracked_us_earnings(["AAPL", "MSFT", "META"], config=config, now=NOW, end=END, wait_seconds=2)
        rows, counts = cal.summarize_tracked_earnings(result, {"AAPL", "MSFT", "META"}, start=TODAY, end=END)
        assert [row["source"] for row in rows] == ["finnhub", "alpha_vantage"]
        assert counts == {"estimated_date": 2, "unverified": 1}
    finn.assert_called_once_with("configured-finn", TODAY)
    alpha.assert_called_once_with("configured-alpha")


def test_home_cold_request_returns_pending_before_provider_and_background_fills(config, monkeypatch):
    blocked, release = Event(), Event()

    def yahoo_response(symbols):
        blocked.set()
        assert release.wait(2)
        return {code: yahoo._QuoteDates(END, None, None, None, None) for code in symbols}

    monkeypatch.setattr(yahoo, "_fetch_quotes", yahoo_response)
    monkeypatch.setattr(cal, "_fetch_nasdaq", Mock(side_effect=AssertionError("Covered by Yahoo")))
    try:
        result = cal.get_tracked_us_earnings(["AAPL"], config=config, now=NOW, end=END, wait_seconds=0.01)
        assert not result.events and result.pending == {"AAPL"}
        assert blocked.wait(1)
        path = cal._cache_path(config)
        assert cal.claim_earnings_refresh(path, "lease:tracked-refresh", 60) is None
    finally:
        release.set()
    result = cal.get_tracked_us_earnings(["AAPL"], config=config, now=NOW, end=END, wait_seconds=2)
    assert result.events[0]["source"] == "yfinance" and not result.pending


def test_offline_refresh_does_not_erase_a_persisted_yahoo_date(config, monkeypatch):
    path = cal._cache_path(config)
    monkeypatch.setattr(yahoo, "_fetch_quotes", lambda _: {"AAPL": yahoo._QuoteDates(END, None, None, None, None)})
    result = yahoo.get_public_us_earnings(["AAPL"], now=NOW, cache_path=path)
    assert result["events"][0]["date_certainty"] == "estimated"
    with yahoo._write_earnings_cache(path) as connection:
        connection.execute("UPDATE earnings_observation SET expires = 1 + ? WHERE key = 'yahoo:AAPL'", (yahoo.time() - 60,))
    monkeypatch.setattr(yahoo, "_fetch_quotes", Mock(side_effect=RuntimeError("offline")))
    restored = yahoo.get_public_us_earnings(["AAPL"], now=NOW, cache_path=path)
    assert restored["events"][0]["report_date"] == END.isoformat()
    assert restored["events"][0]["stale"] is True
    assert restored["checked_at"] == result["checked_at"]
