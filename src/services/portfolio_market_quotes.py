"""Coalesced U.S. portfolio valuations using known quote and session dates."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, field
from datetime import date, datetime, time as local_time, timedelta, timezone
from threading import Lock
from zoneinfo import ZoneInfo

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
_RAW_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="portfolio-us-raw-batch")
_CACHE_LOCK = Lock()
_US_MARKET_TZ = ZoneInfo("America/New_York")
_ALPACA_DAILY_URL = "https://data.alpaca.markets/v2/stocks/bars"


@dataclass(frozen=True)
class UsPortfolioPrice:
    price: float
    price_date: date
    source: str
    provider: str
    is_stale: bool


_History = dict[str, dict[date, float]]


@dataclass(frozen=True)
class UsPortfolioHistory:
    closes: _History
    splits: dict[str, frozenset[date]]
    pending: bool = False
    split_checked_dates: dict[str, frozenset[date]] = field(default_factory=dict)


_CachedBatch = tuple[float, Future[dict[str, UsPortfolioPrice]]]
_CACHE: dict[tuple[date, tuple[str, ...]], _CachedBatch] = {}
_HISTORY_CACHE: dict[tuple[date, date, tuple[str, ...]], tuple[float, Future[UsPortfolioHistory]]] = {}
_RAW_HISTORY_CACHE: dict[tuple[date, date, tuple[str, ...]], tuple[float, Future[UsPortfolioHistory]]] = {}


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
    return _download_us_history(symbols, start, completed).closes


def _download_us_history(symbols: tuple[str, ...], start: date, completed: date) -> UsPortfolioHistory:
    import pandas as pd
    import yfinance as yf

    tickers = [code.replace(".", "-") for code in symbols]
    session_index = trading_calendar.get_trading_dates("us", start, completed)
    if session_index is None or session_index.empty:
        return UsPortfolioHistory({}, {})
    sessions = {session.date() for session in session_index}
    data = yf.download(
        tickers,
        start=start.isoformat(),
        end=(completed + timedelta(days=1)).isoformat(),
        interval="1d", group_by="ticker", auto_adjust=False, actions=True, progress=False, threads=4, timeout=5,
    )
    if data is None or data.empty:
        return UsPortfolioHistory({}, {})
    prices: _History = {}
    splits: dict[str, frozenset[date]] = {}
    split_checked: dict[str, frozenset[date]] = {}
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
        if "Stock Splits" in frame:
            observed = {
                timestamp.date(): ratio
                for timestamp, ratio in pd.to_numeric(frame["Stock Splits"], errors="coerce").items()
                if timestamp.date() in sessions and math.isfinite(ratio) and ratio >= 0
            }
            # Multi-symbol downloads can pad days absent for a symbol. Zero
            # split metadata is evidence only on a bar returned for that day.
            split_checked[symbol] = frozenset(observed.keys() & values.keys())
            detected = frozenset(day for day, ratio in observed.items() if ratio > 0 and ratio != 1)
            if detected:
                splits[symbol] = detected
    logger.info("U.S. portfolio close batch session=%s requested=%d available=%d", completed, len(symbols), len(prices))
    return UsPortfolioHistory(prices, splits, split_checked_dates=split_checked)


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
    return get_us_portfolio_history_with_splits(symbols, start, completed).closes


def get_us_portfolio_history_with_splits(
    symbols: list[str], start: date, completed: date, *, wait_seconds: float = _MAX_HISTORY_WAIT_SECONDS,
) -> UsPortfolioHistory:
    """Share the close batch with drawdown and retain reported split dates for P&L."""
    return _get_us_portfolio_history_batch(symbols, start, completed, wait_seconds=wait_seconds, raw=False)


def get_us_portfolio_raw_history(
    symbols: list[str], start: date, completed: date, *, wait_seconds: float,
) -> UsPortfolioHistory:
    """Read as-traded Alpaca closes for historical ledger comparisons."""
    from src.services.alpaca_volume_data import _credentials

    if not all(_credentials()):
        return UsPortfolioHistory({}, {})
    return _get_us_portfolio_history_batch(symbols, start, completed, wait_seconds=wait_seconds, raw=True)


def _get_us_portfolio_history_batch(
    symbols: list[str], start: date, completed: date, *, wait_seconds: float, raw: bool,
) -> UsPortfolioHistory:
    canonical = {symbol: _canonical(symbol) for symbol in symbols}
    codes = tuple(sorted({code for code in canonical.values() if is_us_stock_code(code)}))[:_MAX_TICKERS]
    start = max(start, completed - timedelta(days=_MAX_HISTORY_DAYS))
    if not codes or start > completed:
        return UsPortfolioHistory({}, {})

    cache = _RAW_HISTORY_CACHE if raw else _HISTORY_CACHE
    executor = _RAW_EXECUTOR if raw else _EXECUTOR
    download = _download_us_raw_history if raw else _download_us_history
    now = time.monotonic()
    key = (start, completed, codes)
    with _CACHE_LOCK:
        for old_key, (deadline, old_future) in list(cache.items()):
            if old_future.done() and deadline <= now:
                del cache[old_key]
        cached = cache.get(key)
        if cached is None:
            cached = next((
                batch for (old_start, old_end, old_codes), batch in cache.items()
                if old_start <= start and old_end >= completed and set(codes).issubset(old_codes)
            ), None)
        if cached is None:
            if any(not future.done() for _, future in cache.values()):
                return UsPortfolioHistory({}, {}, pending=True)
            if len(cache) >= 4:
                cache.pop(next(iter(cache)))
            future = executor.submit(download, codes, start, completed)
            cache[key] = (now + _HISTORY_CACHE_SECONDS, future)
        else:
            _, future = cached
    try:
        history = future.result(timeout=wait_seconds)
    except TimeoutError:
        return UsPortfolioHistory({}, {}, pending=not future.done())
    except Exception:
        logger.warning("U.S. portfolio %s close batch unavailable through %s", "raw" if raw else "Yahoo", completed)
        return UsPortfolioHistory({}, {})
    return UsPortfolioHistory(
        {symbol: history.closes[code] for symbol, code in canonical.items() if code in history.closes},
        {symbol: history.splits[code] for symbol, code in canonical.items() if code in history.splits},
        split_checked_dates={
            symbol: history.split_checked_dates[code]
            for symbol, code in canonical.items() if code in history.split_checked_dates
        },
    )


async def _request_alpaca_raw_history(
    symbols: tuple[str, ...], start: date, completed: date, credentials: tuple[str, str],
) -> dict:
    import httpx

    from src.services.alpaca_volume_data import _read_page

    key_id, secret = credentials
    params = {
        "symbols": ",".join(symbols),
        "timeframe": "1Day",
        "feed": "sip",
        "adjustment": "raw",
        "currency": "USD",
        "asof": completed.isoformat(),
        "sort": "asc",
        "limit": "1000",
        "start": datetime.combine(start, local_time.min, tzinfo=_US_MARKET_TZ).astimezone(timezone.utc).isoformat(),
        "end": datetime.combine(
            completed + timedelta(days=1), local_time.min, tzinfo=_US_MARKET_TZ,
        ).astimezone(timezone.utc).isoformat(),
    }
    headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret, "Accept-Encoding": "identity"}
    async with asyncio.timeout(4), httpx.AsyncClient(headers=headers, timeout=2.5, follow_redirects=False) as client:
        return await _read_page(client, _ALPACA_DAILY_URL, params)


def _download_us_raw_history(symbols: tuple[str, ...], start: date, completed: date) -> UsPortfolioHistory:
    from src.services.alpaca_volume_data import _credentials

    credentials = _credentials()
    if not all(credentials):
        return UsPortfolioHistory({}, {})
    payload = asyncio.run(_request_alpaca_raw_history(symbols, start, completed, credentials))
    bars = payload.get("bars")
    if not isinstance(bars, dict) or payload.get("next_page_token"):
        return UsPortfolioHistory({}, {})
    session_index = trading_calendar.get_trading_dates("us", start, completed)
    if session_index is None:
        return UsPortfolioHistory({}, {})
    sessions = {session.date() for session in session_index}
    prices: _History = {}
    for symbol in symbols:
        rows = bars.get(symbol)
        if not isinstance(rows, list):
            continue
        closes: dict[date, float] = {}
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("t"), str):
                continue
            try:
                stamp = datetime.fromisoformat(row["t"].replace("Z", "+00:00"))
            except ValueError:
                continue
            price = row.get("c")
            if stamp.utcoffset() is None or not isinstance(price, (int, float)) or isinstance(price, bool):
                continue
            day = stamp.astimezone(_US_MARKET_TZ).date()
            if day not in sessions or not math.isfinite(price) or price <= 0:
                continue
            if day in closes and closes[day] != price:
                closes = {}
                break
            closes[day] = float(price)
        if closes:
            prices[symbol] = closes
    return UsPortfolioHistory(prices, {})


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
