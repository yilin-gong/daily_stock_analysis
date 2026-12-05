"""Free Yahoo batch calendar date, symbol, cache, and fallback regressions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from itertools import product
from string import ascii_uppercase
from threading import Event
from unittest.mock import Mock

import pytest

from src.services import us_public_earnings as earnings


def _timestamp(year, month, day, hour=18):
    return int(datetime(year, month, day, hour, tzinfo=timezone.utc).timestamp())


def _response(*rows):
    return {"quoteResponse": {"result": list(rows), "error": None}}


@pytest.fixture(autouse=True)
def isolate_cache(monkeypatch):
    monkeypatch.setattr(earnings, "_CACHE", {})
    monkeypatch.setattr(earnings, "_JOB", None)
    monkeypatch.setattr(earnings, "_NEXT_BATCH_AT", 0.0)


def test_public_calendar_uses_one_quote_request_and_filters_date_range(monkeypatch):
    transport = Mock(return_value=_response(
        {
            "symbol": "IBM",
            "earningsTimestamp": _timestamp(2026, 10, 9),
            "earningsTimestampStart": _timestamp(2026, 12, 10, 1),
            "earningsTimestampEnd": _timestamp(2026, 12, 11),
            "shortName": "International Business Machines",
            "currency": "USD",
            "epsForward": 99.99,
        },
        {"symbol": "BRK-B", "earningsTimestamp": _timestamp(2026, 12, 12)},
        {"symbol": "CAT", "earningsTimestamp": _timestamp(2026, 10, 30)},
        {"symbol": "ABC", "earningsTimestamp": _timestamp(2026, 12, 9)},
    ))
    monkeypatch.setattr("yfinance.data.YfData.get_raw_json", transport)

    result = earnings.get_public_us_earnings(
        ["ibm", "BRK_B", "BRK-B", "600519", "CAT.US", "^GSPC"],
        now=datetime(2026, 12, 8, 20, tzinfo=timezone.utc),
    )

    assert [event["symbol"] for event in result["events"]] == ["IBM", "BRK.B"]
    assert result["events"][0] == {
        "symbol": "IBM", "report_date": "2026-12-09", "report_date_end": "2026-12-11",
        "estimate": None, "name": "International Business Machines", "currency": "USD",
        "source": "yfinance", "time_of_day": "unknown", "date_certainty": "estimated",
    }
    assert result["events"][1]["report_date_end"] is None
    assert result["unresolved_codes"] == ["CAT"]
    assert result["pending_codes"] == []
    assert datetime.fromisoformat(result["checked_at"]).tzinfo is not None
    transport.assert_called_once()
    assert transport.call_args.kwargs["params"]["symbols"] == "IBM,BRK-B,CAT"


def test_caches_results_and_missing_symbols_without_second_provider_call(monkeypatch):
    fetch = Mock(return_value={"IBM": earnings._QuoteDates(date(2027, 1, 25), None, None, None, None)})
    monkeypatch.setattr(earnings, "_fetch_quotes", fetch)
    now = datetime(2026, 12, 4, tzinfo=timezone.utc)

    result = earnings.get_public_us_earnings(["IBM", "CAT"], now=now)
    assert result == earnings.get_public_us_earnings(["IBM", "CAT"], now=now)
    assert result["unresolved_codes"] == ["CAT"]
    fetch.assert_called_once_with(("IBM", "CAT"))


def test_confirmed_funds_do_not_need_an_earnings_fallback(monkeypatch):
    transport = Mock(return_value=_response(
        {"symbol": "SOXX", "quoteType": "ETF"},
        {"symbol": "VFINX", "quoteType": "MUTUALFUND"},
        {"symbol": "IBM", "quoteType": "EQUITY"},
        {"symbol": "CAT"},
    ))
    monkeypatch.setattr("yfinance.data.YfData.get_raw_json", transport)
    result = earnings.get_public_us_earnings(["SOXX", "VFINX", "IBM", "CAT"])

    assert result["events"] == []
    assert result["unresolved_codes"] == ["IBM", "CAT"]
    assert result["non_earnings_codes"] == ["SOXX", "VFINX"]
    assert result["pending_codes"] == []
    assert "quoteType" in transport.call_args.kwargs["params"]["fields"].split(",")


def test_provider_failure_reports_unresolved_without_fake_freshness(monkeypatch):
    fetch = Mock(side_effect=RuntimeError("temporarily blocked"))
    monkeypatch.setattr(earnings, "_fetch_quotes", fetch)

    for _ in range(2):
        result = earnings.get_public_us_earnings(["IBM", "CAT"])
        assert result == {
            "events": [], "unresolved_codes": ["IBM", "CAT"], "pending_codes": [], "checked_at": None,
            "non_earnings_codes": [], "failed_codes": ["IBM", "CAT"],
        }
    fetch.assert_called_once()


def test_watchlist_sized_request_is_one_batch(monkeypatch):
    symbols = ["".join(pair) for pair in product("QZ", ascii_uppercase)][:43]
    fetch = Mock(return_value={})
    monkeypatch.setattr(earnings, "_fetch_quotes", fetch)

    result = earnings.get_public_us_earnings(symbols)
    assert result["unresolved_codes"] == symbols
    fetch.assert_called_once_with(tuple(symbols))


def test_simultaneous_lookup_reuses_in_flight_request(monkeypatch):
    started = Event()
    unblock = Event()

    def hold(_):
        started.set()
        assert unblock.wait(2)
        return {"IBM": earnings._QuoteDates(date(2027, 1, 25), None, None, None, None)}

    fetch = Mock(side_effect=hold)
    monkeypatch.setattr(earnings, "_fetch_quotes", fetch)
    when = datetime(2026, 12, 4, tzinfo=timezone.utc)
    with ThreadPoolExecutor(max_workers=2) as callers:
        first = callers.submit(earnings.get_public_us_earnings, ["IBM"], now=when)
        assert started.wait(1)
        second = callers.submit(earnings.get_public_us_earnings, ["IBM"], now=when)
        unblock.set()
        assert first.result(timeout=3) == second.result(timeout=3)
    fetch.assert_called_once_with(("IBM",))


def test_unfinished_and_unattempted_codes_are_public_pending(monkeypatch):
    entered = Event()
    unblock = Event()

    def hold(_):
        entered.set()
        assert unblock.wait(2)
        return {}

    monkeypatch.setattr(earnings, "_MAX_WAIT_SECONDS", 0.05)
    fetch = Mock(side_effect=hold)
    monkeypatch.setattr(earnings, "_fetch_quotes", fetch)

    try:
        first = earnings.get_public_us_earnings(["IBM"])
        assert entered.is_set()
        assert first["pending_codes"] == ["IBM"]
        second = earnings.get_public_us_earnings(["IBM", "CAT"])
        assert second["pending_codes"] == ["IBM", "CAT"]
        assert second["unresolved_codes"] == ["IBM", "CAT"]
    finally:
        unblock.set()
        earnings._JOB.result(timeout=2)

    result = earnings.get_public_us_earnings(["IBM"])
    assert result["pending_codes"] == []
    assert result["unresolved_codes"] == ["IBM"]
    fetch.assert_called_once_with(("IBM",))


def test_fallback_on_invalid_quote_rows_and_dates(monkeypatch):
    transport = Mock(return_value=_response(
        None,
        {"symbol": "IBM", "earningsTimestamp": float("inf"), "earningsTimestampStart": True},
        {"symbol": "CAT.DE", "earningsTimestamp": _timestamp(2026, 12, 14)},
        {"symbol": "ORCL", "earningsTimestamp": _timestamp(2027, 8, 1), "earningsTimestampEnd": _timestamp(2026, 12, 14)},
    ))
    monkeypatch.setattr("yfinance.data.YfData.get_raw_json", transport)
    result = earnings.get_public_us_earnings(["IBM", "CAT", "ORCL"], now=datetime(2026, 12, 4))
    assert not result["events"]
    assert result["unresolved_codes"] == ["IBM", "CAT", "ORCL"]
