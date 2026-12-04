"""Coalesced U.S. portfolio valuations using known quote and session dates."""

from __future__ import annotations

import logging
import math
import time
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from threading import Lock

from data_provider.us_index_mapping import is_us_stock_code
from src.core import trading_calendar
from src.services.watchlist_quotes import read_watchlist_quotes

logger = logging.getLogger(__name__)
_MAX_TICKERS = 60
_CACHE_SECONDS = 120
_MAX_SNAPSHOT_WAIT_SECONDS = 8
_HISTORY_CACHE_SECONDS = 900
_MAX_HISTORY_WAIT_SECONDS = 4
_MAX_HISTORY_DAYS = 366
_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="portfolio-us-batch")
_CACHE_LOCK = Lock()


@dataclass(frozen=True)
class UsPortfolioPrice:
    price: float
    price_date: date
    source: str
    provider: str
    is_stale: bool


_CachedBatch = tuple[float, Future[dict[str, UsPortfolioPrice]]]
_CACHE: dict[tuple[date, tuple[str, ...]], _CachedBatch] = {}
_History = dict[str, dict[date, float]]
_HISTORY_CACHE: dict[tuple[date, date, tuple[str, ...]], tuple[float, Future[_History]]] = {}


def completed_us_session(as_of: date, *, now: datetime | None = None) -> date | None:
    """Get the as-of NYSE close; a historic date is evaluated after that day ended."""
    if not trading_calendar._XCALS_AVAILABLE:
        return None
    current = trading_calendar.get_market_now("us", current_time=now)
    cutoff = min(as_of, current.date())
    try:
        calendar = trading_calendar.xcals.get_calendar(trading_calendar.MARKET_EXCHANGE["us"])
        session = calendar.date_to_session(cutoff, direction="previous")
        if session.date() == current.date() and current < calendar.session_close(session):
            session = calendar.previous_session(session)
        return session.date()
    except (AttributeError, TypeError, ValueError):
        return None


def _canonical(symbol: str) -> str:
    return symbol.strip().upper().removesuffix(".US").replace("-", ".")


def _download_us_close_history(symbols: tuple[str, ...], start: date, completed: date) -> _History:
    import pandas as pd
    import yfinance as yf

    tickers = [code.replace(".", "-") for code in symbols]
    session_index = trading_calendar.get_trading_dates("us", start, completed)
    if session_index is None or session_index.empty:
        return {}
    sessions = {session.date() for session in session_index}
    data = yf.download(
        tickers,
        start=start.isoformat(),
        end=(completed + timedelta(days=1)).isoformat(),
        interval="1d", group_by="ticker", auto_adjust=False, progress=False, threads=4, timeout=5,
    )
    if data is None or data.empty:
        return {}
    prices: _History = {}
    for symbol, ticker in zip(symbols, tickers):
        if isinstance(data.columns, pd.MultiIndex):
            if ticker not in data.columns.get_level_values(0):
                continue
            frame = data[ticker]
        elif len(tickers) == 1:
            frame = data
        else:
            continue
        if "Close" not in frame:
            continue
        values = {
            timestamp.date(): float(close)
            for timestamp, close in pd.to_numeric(frame["Close"], errors="coerce").items()
            if timestamp.date() in sessions and math.isfinite(close) and close > 0
        }
        if values:
            prices[symbol] = values
    logger.info("U.S. portfolio close batch session=%s requested=%d available=%d", completed, len(symbols), len(prices))
    return prices


def _download_us_closes(symbols: tuple[str, ...], completed: date) -> dict[str, UsPortfolioPrice]:
    history = _download_us_close_history(symbols, completed - timedelta(days=8), completed)
    prices = {}
    for symbol, sessions in history.items():
        price_date = max(sessions)
        prices[symbol] = UsPortfolioPrice(
            sessions[price_date], price_date, "history_close", "yfinance", price_date < completed,
        )
    return prices


def get_us_portfolio_history(symbols: list[str], start: date, completed: date) -> _History:
    """Fetch actual closes in one bounded job, reusing the result across requests."""
    canonical = {symbol: _canonical(symbol) for symbol in symbols}
    codes = tuple(sorted({code for code in canonical.values() if is_us_stock_code(code)}))[:_MAX_TICKERS]
    start = max(start, completed - timedelta(days=_MAX_HISTORY_DAYS))
    if not codes or start > completed:
        return {}

    now = time.monotonic()
    key = (start, completed, codes)
    with _CACHE_LOCK:
        for old_key, (deadline, old_future) in list(_HISTORY_CACHE.items()):
            if old_future.done() and deadline <= now:
                del _HISTORY_CACHE[old_key]
        cached = _HISTORY_CACHE.get(key)
        if cached is None:
            cached = next((
                batch for (old_start, old_end, old_codes), batch in _HISTORY_CACHE.items()
                if old_start <= start and old_end >= completed and set(codes).issubset(old_codes)
            ), None)
        if cached is None:
            if any(not future.done() for _, future in _HISTORY_CACHE.values()):
                return {}
            if len(_HISTORY_CACHE) >= 4:
                _HISTORY_CACHE.pop(next(iter(_HISTORY_CACHE)))
            future = _EXECUTOR.submit(_download_us_close_history, codes, start, completed)
            _HISTORY_CACHE[key] = (now + _HISTORY_CACHE_SECONDS, future)
        else:
            _, future = cached
    try:
        history = future.result(timeout=_MAX_HISTORY_WAIT_SECONDS)
    except TimeoutError:
        return {}
    except Exception:
        logger.warning("U.S. portfolio historical close batch unavailable through %s", completed)
        return {}
    return {symbol: history[code] for symbol, code in canonical.items() if code in history}


def _cached_us_closes(symbols: tuple[str, ...], completed: date) -> dict[str, UsPortfolioPrice]:
    if not symbols:
        return {}
    key = (completed, symbols)
    now = time.monotonic()
    with _CACHE_LOCK:
        for old_key, (deadline, old_future) in list(_CACHE.items()):
            if old_future.done() and deadline <= now:
                del _CACHE[old_key]
        existing = _CACHE.get(key)
        if existing is None:
            if any(not future.done() for _, future in _CACHE.values()):
                return {}
            if len(_CACHE) >= 8:
                _CACHE.pop(next(iter(_CACHE)))
            future = _EXECUTOR.submit(_download_us_closes, symbols, completed)
            _CACHE[key] = (now + _CACHE_SECONDS, future)
        else:
            _, future = existing
    try:
        return future.result(timeout=_MAX_SNAPSHOT_WAIT_SECONDS)
    except TimeoutError:
        # A later refresh can reuse the result; don't block initial valuation.
        return {}
    except Exception:
        logger.warning("U.S. portfolio close batch unavailable for session %s", completed)
        return {}


def get_us_portfolio_prices(symbols: list[str], completed: date) -> dict[str, UsPortfolioPrice]:
    """Prefer fresh watchlist quotes, then reuse one bounded close batch per scope."""
    if not symbols:
        return {}
    now = trading_calendar.get_market_now("us")
    canonical = {symbol: _canonical(symbol) for symbol in symbols}
    codes = list(dict.fromkeys(canonical.values()))
    prices = {}
    watchlist = read_watchlist_quotes(codes)
    if watchlist.market_state == "open":
        for quote in watchlist.quotes:
            timestamp = quote.provider_timestamp
            if quote.stale or timestamp is None:
                continue
            local_timestamp = trading_calendar.get_market_now("us", current_time=timestamp)
            if local_timestamp.date() == now.date() and timedelta(0) <= now - local_timestamp <= timedelta(minutes=15):
                prices[quote.stock_code] = UsPortfolioPrice(
                    quote.current_price, local_timestamp.date(), "realtime_quote", "watchlist", False,
                )

    needed = tuple(sorted(code for code in codes if code not in prices and is_us_stock_code(code)))[:_MAX_TICKERS]
    prices.update(_cached_us_closes(needed, completed))
    return {symbol: prices[code] for symbol, code in canonical.items() if code in prices}
