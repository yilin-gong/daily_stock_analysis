"""Calendar and local prices for after-publication U.S. forecast evaluation."""

from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone
from math import isfinite

from src.core.trading_calendar import (
    get_market_now,
    get_trading_dates,
    get_trading_session_close,
    get_trading_session_open,
)
from src.repositories.stock_repo import StockRepository
from src.services.stock_daily_window_resolver import us_daily_price_window_reason


def forecast_window(archived_at: datetime, horizon: int) -> tuple[date, ...] | None:
    """Return the first `horizon` regular sessions whose opens follow the archive time.

    Session one can be the same day for a premarket archive. Availability of
    prices, and whether the last session is complete, are checked separately.
    An unknown calendar, missing offset or unsupported horizon yields no window.
    """
    if not isinstance(archived_at, datetime) or archived_at.utcoffset() is None:
        return None
    if type(horizon) is not int or not 1 <= horizon <= 120:
        return None
    market_date = get_market_now("us", current_time=archived_at).date()
    calendar = get_trading_dates("us", market_date, market_date + timedelta(days=3 * horizon + 7))
    if calendar is None:
        return None
    sessions = tuple(day.date() for day in calendar)
    for index, day in enumerate(sessions):
        opens_at = get_trading_session_open("us", day)
        if opens_at is None:
            return None
        if opens_at > archived_at:
            window = sessions[index:index + horizon]
            return window if len(window) == horizon else None
    return None


def forecast_window_return(
    stock_repo: StockRepository, code_candidates: Sequence[str], sessions: Sequence[date], as_of: datetime,
) -> float | None:
    """Return percent change from first regular open to last close from local bars.

    All exact sessions must belong to one verified adjusted provider edition,
    saved after the final regular close and available as of the review time.
    Incomplete, inconsistent and unavailable data yield None. This does not refill.
    """
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None or not sessions:
        return None
    last_close = get_trading_session_close("us", sessions[-1])
    if last_close is None or as_of < last_close:
        return None
    calendar = get_trading_dates("us", sessions[0], sessions[-1])
    if calendar is None or tuple(day.date() for day in calendar) != tuple(sessions):
        return None

    for code in dict.fromkeys(code_candidates):
        daily = stock_repo.get_daily_on_dates(code=code, dates=sessions)
        bars = [daily.get(day) for day in sessions]
        if any(bar is None or bar.date != day or not _positive_price(bar.close) for bar, day in zip(bars, sessions)):
            continue
        if us_daily_price_window_reason(bars, sources={"YfinanceFetcher", "LongbridgeFetcher"}):
            continue
        if bars[0].updated_at.astimezone(timezone.utc) > as_of.astimezone(timezone.utc) or not _positive_price(bars[0].open):
            continue
        return_pct = (bars[-1].close / bars[0].open - 1) * 100
        if isfinite(return_pct):
            return return_pct
    return None


def _positive_price(value: float | None) -> bool:
    return value is not None and not isinstance(value, bool) and isfinite(value) and value > 0
