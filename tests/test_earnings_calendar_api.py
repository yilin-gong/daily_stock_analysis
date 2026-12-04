"""Regression coverage for the public-first earnings calendar route."""

from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from api.v1.endpoints.stocks import lookup_earnings_calendar
from api.v1.schemas.stocks import EarningsCalendarLookup
from src.services.us_earnings_calendar import EarningsCalendarEvent


NOW = datetime(2026, 12, 4, 10, tzinfo=ZoneInfo("America/New_York"))
PUBLIC_BERKSHIRE = {
    "symbol": "BRK.B",
    "report_date": "2026-12-10",
    "report_date_end": "2026-12-13",
    "source": "yfinance",
}


def test_public_earnings_range_never_triggers_alpha_vantage() -> None:
    with (
        patch("api.v1.endpoints.stocks.get_market_now", return_value=NOW),
        patch("api.v1.endpoints.stocks.get_public_us_earnings", return_value={
            "events": [PUBLIC_BERKSHIRE], "unresolved_codes": [], "checked_at": NOW.isoformat(),
        }) as public,
        patch("api.v1.endpoints.stocks.get_us_earnings_calendar") as alpha,
    ):
        result = lookup_earnings_calendar(
            EarningsCalendarLookup(stock_codes=["brk-b.us", "BRK.B", "SPX", "600519"]), config=None,
        )

    public.assert_called_once_with(["BRK.B"], now=NOW)
    alpha.assert_not_called()
    assert result.source == "yfinance"
    assert result.requested_symbol_count == result.matched_symbol_count == 1
    assert result.events[0].report_date_end == date(2026, 12, 13)


def test_alpha_vantage_fills_missing_symbols_only_and_preserves_source_dates() -> None:
    older = datetime(2026, 12, 3, 17, tzinfo=timezone.utc)
    fallback = SimpleNamespace(
        status="stale", reason="quota", fetched_at=older, events=(
            EarningsCalendarEvent("BRK-B", None, date(2026, 12, 11), None, None, "USD", "unknown"),
            EarningsCalendarEvent("IBM", "IBM", date(2026, 12, 19), None, 1.75, "USD", "after_close"),
            EarningsCalendarEvent("IBM", "IBM", date(2026, 12, 1), None, 1.25, "USD", "before_open"),
            EarningsCalendarEvent("MSFT", None, date(2026, 12, 21), None, None, "USD", "unknown"),
        ),
    )
    with (
        patch("api.v1.endpoints.stocks.get_market_now", return_value=NOW),
        patch("api.v1.endpoints.stocks.get_public_us_earnings", return_value={
            "events": [PUBLIC_BERKSHIRE], "unresolved_codes": ["IBM"], "checked_at": NOW,
        }),
        patch("api.v1.endpoints.stocks.get_us_earnings_calendar", return_value=fallback) as alpha,
    ):
        result = lookup_earnings_calendar(EarningsCalendarLookup(stock_codes=["BRK.B", "IBM"]), config=None)

    alpha.assert_called_once_with(config=None, now=NOW)
    assert result.status == "stale"
    assert result.source == "mixed"
    assert result.fetched_at == older
    assert [(event.symbol, event.source) for event in result.events] == [
        ("BRK.B", "yfinance"), ("IBM", "alpha_vantage"),
    ]


def test_public_dates_remain_visible_when_fallback_is_unavailable() -> None:
    with (
        patch("api.v1.endpoints.stocks.get_market_now", return_value=NOW),
        patch("api.v1.endpoints.stocks.get_public_us_earnings", return_value={
            "events": [PUBLIC_BERKSHIRE], "unresolved_codes": ["IBM"], "checked_at": NOW,
        }),
        patch("api.v1.endpoints.stocks.get_us_earnings_calendar", return_value=SimpleNamespace(
            status="unconfigured", reason="missing_key", fetched_at=None, events=(),
        )),
    ):
        result = lookup_earnings_calendar(EarningsCalendarLookup(stock_codes=["BRK.B", "IBM"]), config=None)

    assert result.status == "partial"
    assert result.matched_symbol_count == 1
    assert result.requested_symbol_count == 2
    assert result.events[0].symbol == "BRK.B"


def test_in_flight_public_request_does_not_spend_alpha_vantage_quota() -> None:
    with (
        patch("api.v1.endpoints.stocks.get_market_now", return_value=NOW),
        patch("api.v1.endpoints.stocks.get_public_us_earnings", return_value={
            "events": [PUBLIC_BERKSHIRE], "unresolved_codes": ["IBM"],
            "pending_codes": ["IBM"], "checked_at": NOW,
        }),
        patch("api.v1.endpoints.stocks.get_us_earnings_calendar") as alpha,
    ):
        result = lookup_earnings_calendar(EarningsCalendarLookup(stock_codes=["BRK.B", "IBM"]), config=None)

    alpha.assert_not_called()
    assert result.status == "partial"
    assert result.reason == "public_pending"
    assert result.matched_symbol_count == 1
