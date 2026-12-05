"""Regression coverage for the shared public-first earnings calendar route."""

from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from api.v1.endpoints.stocks import lookup_earnings_calendar
from api.v1.schemas.stocks import EarningsCalendarLookup
from src.services.us_earnings_calendar import TrackedEarnings


NOW = datetime(2026, 12, 4, 10, tzinfo=ZoneInfo("America/New_York"))
PUBLIC_BERKSHIRE = {
    "symbol": "BRK.B", "report_date": "2026-12-10", "report_date_end": "2026-12-13",
    "source": "yfinance", "date_certainty": "estimated",
}


def _lookup(codes, evidence):
    with (
        patch("api.v1.endpoints.stocks.get_market_now", return_value=NOW),
        patch("api.v1.endpoints.stocks.get_tracked_us_earnings", return_value=evidence) as tracked,
    ):
        result = lookup_earnings_calendar(EarningsCalendarLookup(stock_codes=codes), config=None)
    return result, tracked


def test_public_earnings_range_and_actual_sources_remain_visible() -> None:
    finn = dict(
        symbol="IBM", report_date="2026-12-15", report_date_end=None, time_of_day="after_close",
        source="finnhub", date_certainty="estimated",
    )
    evidence = TrackedEarnings(events=[PUBLIC_BERKSHIRE, finn], fetched_at=NOW)
    result, call = _lookup(["brk-b.us", "BRK.B", "IBM", "SPX", "600519"], evidence)

    call.assert_called_once_with(["BRK.B", "IBM"], config=None, now=NOW, end=date(2027, 3, 9))
    assert result.source == "mixed"
    assert result.status == "partial" and result.reason_counts == {"estimated_date": 2}
    assert result.requested_symbol_count == result.matched_symbol_count == 2
    assert result.events[0].report_date_end == date(2026, 12, 13)
    assert result.events[0].date_certainty == "estimated"
    assert result.events[1].source == "finnhub"


def test_unobserved_equity_does_not_turn_into_confirmed_empty_calendar() -> None:
    result, _ = _lookup(["IBM", "SPY"], TrackedEarnings(non_earnings={"SPY"}))
    assert result.status == "partial"
    assert result.reason == "earnings_unverified"
    assert result.reason_counts == {"not_applicable": 1, "unverified": 1}
    assert not result.events and not result.refresh_pending


def test_pending_and_saved_calendar_dates_remain_distinct() -> None:
    stale = dict(PUBLIC_BERKSHIRE, stale=True)
    result, _ = _lookup(["BRK.B", "IBM"], TrackedEarnings(events=[stale], pending={"IBM"}, fetched_at=NOW))
    assert result.status == "stale" and result.refresh_pending
    assert result.reason_counts == {"pending": 1, "stale": 1}
    assert result.events[0].stale and result.matched_symbol_count == 1
