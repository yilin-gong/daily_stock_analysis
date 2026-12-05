"""Read bounded, completed-session U.S. daily windows for signal reviews."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite
from threading import BoundedSemaphore

from data_provider.us_index_mapping import is_us_stock_code
from src.core.trading_calendar import MarketPhase, build_market_phase_context, get_trading_dates


logger = logging.getLogger(__name__)
_RECENT_DAYS = 60
_MAX_REQUESTS_PER_RUN = 3
_YAHOO_TIMEOUT_SECONDS = 5
_FETCH_CAPACITY = BoundedSemaphore(2)


@dataclass(frozen=True)
class DailyCloseBar:
    close: float
    high: float
    low: float


class UsSignalOutcomePrices:
    """One review run's calendar and limited, same-provider Yahoo fallback."""

    def __init__(self, *, allow_refill: bool = True) -> None:
        context = build_market_phase_context(market="us")
        self._through = (
            context.effective_daily_bar_date
            if context.phase is not MarketPhase.UNKNOWN and not context.warnings
            else None
        )
        self._allow_refill = allow_refill
        self._daily: dict[tuple[str, date, date], dict[date, DailyCloseBar]] = {}

    @property
    def calendar_available(self) -> bool:
        return self._through is not None

    def expected_dates(self, anchor: date, days: int) -> tuple[tuple[date, ...], str | None]:
        if self._through is None:
            return (), "trading_calendar_unavailable"
        if anchor > self._through:
            return (), "window_not_due"
        sessions = get_trading_dates("us", anchor, min(self._through, anchor + timedelta(days=days * 3 + 7)))
        if sessions is None:
            return (), "trading_calendar_unavailable"
        if len(sessions) == 0 or sessions[0].date() != anchor:
            return (), "anchor_not_trading_session"
        if len(sessions) <= days:
            return (), "window_not_due"
        return tuple(session.date() for session in sessions[:days + 1]), None

    def missing_window(self, code: str, expected_dates: tuple[date, ...]) -> tuple[DailyCloseBar, ...]:
        through = self._through
        ticker = code.strip().upper().removesuffix(".US").replace("-", ".")
        if not self._allow_refill or through is None or not expected_dates or not is_us_stock_code(ticker):
            return ()
        ticker = ticker.replace(".", "-")
        start = through - timedelta(days=_RECENT_DAYS)
        if expected_dates[0] < start:
            # Historical recovery remains bounded. Nearby old windows share a
            # fetch so the review gets coherent prices without a full download.
            anchor = expected_dates[0]
            start = anchor - timedelta(days=anchor.toordinal() % 30)
            through = min(through, start + timedelta(days=_RECENT_DAYS))

        key = (ticker, start, through)
        if key not in self._daily:
            if len(self._daily) >= _MAX_REQUESTS_PER_RUN:
                return ()
            self._daily[key] = self._fetch_daily(ticker, start=start, through=through)

        daily = self._daily[key]
        if not all(session in daily for session in expected_dates):
            return ()
        return tuple(daily[session] for session in expected_dates)

    @staticmethod
    def _fetch_daily(ticker: str, *, start: date, through: date) -> dict[date, DailyCloseBar]:
        if not _FETCH_CAPACITY.acquire(blocking=False):
            return {}
        try:
            import yfinance as yf

            frame = yf.Ticker(ticker).history(
                start=start.isoformat(),
                end=(through + timedelta(days=1)).isoformat(),
                auto_adjust=True,
                actions=False,
                timeout=_YAHOO_TIMEOUT_SECONDS,
            )
            daily: dict[date, DailyCloseBar] = {}
            if not {"Close", "High", "Low"} <= set(frame.columns):
                return daily
            for timestamp, raw_close, raw_high, raw_low in frame[["Close", "High", "Low"]].itertuples(name=None):
                session = timestamp.date()
                close, high, low = float(raw_close), float(raw_high), float(raw_low)
                if start <= session <= through and 0 < low <= close <= high and isfinite(high):
                    daily[session] = DailyCloseBar(close=close, high=high, low=low)
            return daily
        except Exception as exc:
            logger.warning("Could not fetch U.S. review prices for %s (%s)", ticker, type(exc).__name__)
            return {}
        finally:
            _FETCH_CAPACITY.release()
