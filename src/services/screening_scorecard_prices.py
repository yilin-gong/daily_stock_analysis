"""Bounded, reusable adjusted U.S. session prices for screening scorecards."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, field
from datetime import date, datetime, time as day_time, timedelta, timezone
from hashlib import sha256
from math import isfinite
from numbers import Real
from threading import Lock
from time import time
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from src.core.trading_calendar import get_trading_dates, get_trading_session_close
from src.services.alpaca_volume_data import _credentials, _read_page, alpaca_volume_symbol
from src.services.report_chart_price_cache import _write, claim_chart_prices, finish_chart_prices
from src.storage import DatabaseManager, ReportChartPriceWindow

logger = logging.getLogger(__name__)
_NY = ZoneInfo("America/New_York")
_BENCHMARK = "SPY"
_BASIS = "split_dividend_adjusted"
_ALPACA = "alpaca_sip_all"
_YAHOO = "yfinance_adjusted"
SCORECARD_DAILY_BAR_DELAY = timedelta(minutes=15, seconds=30)
_PRIOR_WINDOW_LENGTHS = (1, 5)
_MAX_SYMBOLS = 201  # At most 200 saved picks and one benchmark.
_MAX_SESSIONS = 12
_MAX_YAHOO_SYMBOLS = 12
_PARTIAL_COOLDOWN_SECONDS = 90
_RESPONSE_WAIT_SECONDS = 0.6
_MAX_ACTIVE_WINDOWS = 2
_POOL = ThreadPoolExecutor(max_workers=_MAX_ACTIVE_WINDOWS, thread_name_prefix="scorecard-prices")
_LOCK = Lock()
_JOBS: dict[tuple[DatabaseManager, str], Future] = {}


@dataclass(frozen=True)
class ScorecardDailyBar:
    open: float
    close: float
    source: str | None = None


@dataclass(frozen=True)
class ScorecardPriceResult:
    bars: dict[str, dict[date, ScorecardDailyBar]] = field(default_factory=dict)
    refresh_pending: bool = False
    price_basis: str = _BASIS
    prior_bars: dict[date, dict[str, dict[date, ScorecardDailyBar]]] = field(default_factory=dict)


PriceSeries = dict[date, ScorecardDailyBar]


@dataclass
class _PriceCache:
    prices: dict[str, PriceSeries] = field(default_factory=dict)
    fresh: set[str] = field(default_factory=set)
    attempted: dict[str, float] = field(default_factory=dict)
    prior: dict[date, dict[str, PriceSeries]] = field(default_factory=dict)
    pending: bool = False

    def result(self, *, pending: bool = False) -> ScorecardPriceResult:
        return ScorecardPriceResult(self.prices, pending or self.pending, prior_bars=self.prior)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _price(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) and result > 0 else None


def _day(value: object) -> date | None:
    if isinstance(value, datetime):
        try:
            return (value.astimezone(_NY) if value.utcoffset() is not None else value).date()
        except (ValueError, OverflowError):
            return None
    return value if isinstance(value, date) else None


def _bars(rows: Iterable[tuple[date | None, object, object]], expected: set[date], source: str) -> PriceSeries:
    output: PriceSeries = {}
    for day, raw_open, raw_close in rows:
        if day is None or day not in expected:
            continue
        open_price, close_price = _price(raw_open), _price(raw_close)
        if open_price is None or close_price is None:
            continue
        bar = ScorecardDailyBar(open_price, close_price, source)
        if output.setdefault(day, bar) != bar:
            return {}  # Conflicting observations cannot identify the session price.
    return output


def _alpaca_day(value: object, through: datetime) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return _day(stamp) if stamp.utcoffset() is not None and stamp <= through else None


async def _request_alpaca(symbols: tuple[str, ...], sessions: tuple[date, ...], close: datetime,
                          credentials: tuple[str, str]) -> dict:
    key, secret = credentials
    params = {
        "symbols": ",".join(symbols), "timeframe": "1Day", "feed": "sip", "adjustment": "all", "currency": "USD",
        "asof": sessions[0].isoformat(), "sort": "asc", "limit": "10000",
        "start": datetime.combine(sessions[0], day_time.min, tzinfo=_NY).astimezone(timezone.utc).isoformat(),
        "end": close.astimezone(timezone.utc).isoformat(),
    }
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret, "Accept-Encoding": "identity"}
    async with asyncio.timeout(5), httpx.AsyncClient(headers=headers, timeout=3, follow_redirects=False) as client:
        return await _read_page(client, "https://data.alpaca.markets/v2/stocks/bars", params)


def _alpaca_prices(symbols: tuple[str, ...], sessions: tuple[date, ...], close: datetime) -> dict[str, PriceSeries]:
    credentials = _credentials()
    if not all(credentials):
        return {}
    try:
        payload = asyncio.run(_request_alpaca(symbols, sessions, close, credentials))
        raw = payload.get("bars")
        if payload.get("next_page_token") or not isinstance(raw, Mapping):
            return {}
        expected = set(sessions)
        return {
            symbol: _bars(((_alpaca_day(row.get("t"), close), row.get("o"), row.get("c")) for row in raw[symbol]
                           if isinstance(row, Mapping)), expected, _ALPACA)
            for symbol in symbols if isinstance(raw.get(symbol), list)
        }
    except (httpx.HTTPError, OSError, TypeError, ValueError, TimeoutError) as exc:
        logger.info("Alpaca screening prices unavailable (%s)", type(exc).__name__)
        return {}


def _yahoo_prices(symbols: tuple[str, ...], sessions: tuple[date, ...]) -> dict[str, PriceSeries]:
    if not symbols:
        return {}
    try:
        import pandas as pd
        import yfinance as yf

        tickers = {symbol: symbol.replace(".", "-") for symbol in symbols}
        frame = yf.download(
            list(tickers.values()), start=sessions[0].isoformat(), end=(sessions[-1] + timedelta(days=1)).isoformat(),
            interval="1d", auto_adjust=True, actions=False, progress=False, group_by="ticker", threads=4, timeout=3,
        )
        result: dict[str, PriceSeries] = {}
        expected = set(sessions)
        for symbol, ticker in tickers.items():
            data = frame
            if isinstance(frame.columns, pd.MultiIndex):
                if ticker not in frame.columns.get_level_values(0):
                    continue
                data = frame[ticker]
            elif len(tickers) != 1:
                break
            if {"Open", "Close"} <= set(data.columns):
                result[symbol] = _bars(((_day(day), opened, closed) for day, opened, closed in
                                        data[["Open", "Close"]].itertuples(name=None)), expected, _YAHOO)
        return result
    except Exception as exc:
        logger.info("Yahoo screening prices unavailable (%s)", type(exc).__name__)
        return {}


def _scope_key(sessions: tuple[date, ...], symbol: str = "") -> str:
    parts = ("screening-scorecard-v1", _BASIS, symbol, *(session.isoformat() for session in sessions))
    return sha256("\0".join(parts).encode()).hexdigest()


def _decode(payload: str, key: str, sessions: tuple[date, ...]) -> PriceSeries | None:
    try:
        data = json.loads(payload)
        if not isinstance(data, dict) or data.get("key") != key:
            return None
        rows = data.get("rows")
        source = data.get("source")
        if rows == [] and source is None:
            return {}
        if source not in (_ALPACA, _YAHOO) or not isinstance(rows, list) or not 0 < len(rows) <= len(sessions):
            return None
        series = _bars(((date.fromisoformat(day), opened, closed) for day, opened, closed in rows), set(sessions), source)
        return series if len(series) == len(rows) else None
    except (TypeError, ValueError):
        return None


def _required_dates(sessions: tuple[date, ...]) -> set[date]:
    return {sessions[0], sessions[-1], *(sessions[size - 1] for size in _PRIOR_WINDOW_LENGTHS if size < len(sessions))}


def _read(db: DatabaseManager, symbols: tuple[str, ...], sessions: tuple[date, ...],
          lease_key: str) -> _PriceCache:
    prefixes = [sessions[:size] for size in _PRIOR_WINDOW_LENGTHS if size < len(sessions)]
    keys = {_scope_key(window, symbol): (symbol, window) for window in (sessions, *prefixes) for symbol in symbols}
    cache = _PriceCache()
    required = _required_dates(sessions)
    now = time()
    try:
        with db.get_session() as session:
            rows = session.execute(select(ReportChartPriceWindow).where(ReportChartPriceWindow.cache_key.in_(
                [lease_key, *keys],
            ))).scalars()
            for row in rows:
                if row.cache_key == lease_key:
                    cache.pending = row.lease_until is not None and row.lease_until > now
                    continue
                symbol, window = keys[row.cache_key]
                series = _decode(row.payload, row.cache_key, window) if row.payload else None
                if series is None:
                    continue
                if window != sessions:
                    if window[0] in series and window[-1] in series:
                        cache.prior.setdefault(window[-1], {})[symbol] = series
                    continue
                if series:
                    cache.prices[symbol] = series
                cache.attempted[symbol] = row.saved_at or 0
                if required <= series.keys() or (row.expires_at is not None and row.expires_at > now):
                    cache.fresh.add(symbol)
    except Exception as exc:
        logger.debug("Screening prices cache unavailable (%s)", type(exc).__name__)
    for symbol, series in cache.prices.items():
        if sessions[0] in series and sessions[-1] in series and all(
            day in series or symbol in cache.prior.get(day, {}) for day in required
        ):
            cache.fresh.add(symbol)
    for through, earlier in cache.prior.items():
        # Prefer the preserved earlier window for its own grade. A later window is
        # a fallback only when it contains the pair from a single acquisition.
        for symbol, series in cache.prices.items():
            if symbol not in earlier and sessions[0] in series and through in series:
                earlier[symbol] = {day: bar for day, bar in series.items() if day <= through}
    return cache


def _coverage(series: PriceSeries, sessions: tuple[date, ...], required: set[date]) -> tuple[bool, bool, int, int]:
    return sessions[0] in series, sessions[-1] in series, len(required & series.keys()), len(series)


def _publish(db: DatabaseManager, lease_key: str, token: str, prices: dict[str, PriceSeries],
             sessions: tuple[date, ...]) -> None:
    """Atomically publish a group only while its persisted lease still belongs to this worker."""
    keyed = {_scope_key(sessions, symbol): series for symbol, series in prices.items()}
    required = _required_dates(sessions)

    def save(session):
        now = time()
        lease = session.get(ReportChartPriceWindow, lease_key, with_for_update=True)
        if lease is None or lease.lease_token != token or (lease.lease_until or 0) <= now:
            return
        previous = {row.cache_key: row for row in session.execute(select(ReportChartPriceWindow).where(
            ReportChartPriceWindow.cache_key.in_(list(keyed)),
        )).scalars()}
        for key, candidate in keyed.items():
            row = previous.get(key)
            old = _decode(row.payload, key, sessions) if row and row.payload else None
            if old and _coverage(old, sessions, required) > _coverage(candidate, sessions, required):
                candidate = old
            if row is None:
                row = ReportChartPriceWindow(cache_key=key)
                session.add(row)
            row.payload = json.dumps({
                "key": key, "source": next(iter(candidate.values())).source if candidate else None,
                "rows": [[day.isoformat(), bar.open, bar.close] for day, bar in sorted(candidate.items())],
            }, separators=(",", ":"), allow_nan=False)
            row.saved_at = now
            row.expires_at = None if required <= candidate.keys() else now + _PARTIAL_COOLDOWN_SECONDS
        session.delete(lease)

    _write(db, save)


def _refresh(db: DatabaseManager, symbols: tuple[str, ...], sessions: tuple[date, ...], close: datetime,
             lease_key: str) -> None:
    claim = claim_chart_prices(db, lease_key)
    if not claim.token:
        return
    try:
        cache = _read(db, symbols, sessions, lease_key)
        requested = tuple(symbol for symbol in symbols if symbol not in cache.fresh)
        if not requested:
            return
        alpaca = _alpaca_prices(requested, sessions, close)
        required = _required_dates(sessions)
        missing = (symbol for symbol in requested if not required <= alpaca.get(symbol, {}).keys())
        fallback = tuple(sorted(missing, key=lambda symbol: (
            symbol != _BENCHMARK, cache.attempted.get(symbol, 0),
        ))[:_MAX_YAHOO_SYMBOLS])
        yahoo = _yahoo_prices(fallback, sessions)
        observed: dict[str, PriceSeries] = {symbol: series for symbol, series in alpaca.items() if series}
        for symbol in fallback:
            first, second = observed.get(symbol, {}), yahoo.get(symbol, {})
            observed[symbol] = (
                second if _coverage(second, sessions, required) > _coverage(first, sessions, required) else first
            )
        _publish(db, lease_key, claim.token, observed, sessions)
    except Exception as exc:
        logger.info("Screening price refill unavailable (%s)", type(exc).__name__)
    finally:
        finish_chart_prices(db, lease_key, claim.token, payload=None, complete=False)


def get_scorecard_prices(db: DatabaseManager, symbols: Sequence[str], *, sessions: tuple[date, ...]) -> ScorecardPriceResult:
    """Read exact closed session prices and coalesce a bounded background fill if needed."""
    if not 0 < len(sessions) <= _MAX_SESSIONS or any(type(session) is not date for session in sessions):
        return ScorecardPriceResult()
    close = get_trading_session_close("us", sessions[-1])
    now = _utc_now()
    if close is None or now < close:
        return ScorecardPriceResult()
    known = get_trading_dates("us", sessions[0], sessions[-1])
    if known is None or tuple(day.date() for day in known) != sessions:
        return ScorecardPriceResult()
    if now < close + SCORECARD_DAILY_BAR_DELAY:
        return ScorecardPriceResult(refresh_pending=True)
    requested = tuple(dict.fromkeys([_BENCHMARK, *(code for symbol in symbols if isinstance(symbol, str)
                                                   and (code := alpaca_volume_symbol(symbol)))]))[:_MAX_SYMBOLS]
    lease_key = _scope_key(sessions)
    cache = _read(db, requested, sessions, lease_key)
    if cache.pending or len(cache.fresh) == len(requested):
        return cache.result()

    job_key = (db, lease_key)
    with _LOCK:
        finished = [key for key, task in _JOBS.items() if task.done()]
        for key in finished:
            _JOBS.pop(key, None)
        future = _JOBS.get(job_key)
        if future is None and len(_JOBS) < _MAX_ACTIVE_WINDOWS:
            future = _POOL.submit(_refresh, db, requested, sessions, close, lease_key)
            _JOBS[job_key] = future

    if future is not None:
        try:
            future.result(timeout=_RESPONSE_WAIT_SECONDS)
        except TimeoutError:
            return cache.result(pending=True)
        cache = _read(db, requested, sessions, lease_key)
    return cache.result()
