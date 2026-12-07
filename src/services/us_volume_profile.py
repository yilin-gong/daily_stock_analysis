"""Estimate U.S. minute volume by closing-price band from public market data."""

from __future__ import annotations

import logging
from bisect import bisect_right
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from math import fsum, isfinite
from threading import Lock
from time import monotonic
from typing import Literal, TypedDict
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

from data_provider.akshare_fetcher import _akshare_call_with_timeout
from data_provider.us_index_mapping import is_us_stock_code
from src.core import trading_calendar
from src.services.alpaca_volume_data import (
    alpaca_volume_configured,
    alpaca_volume_symbol,
    fetch_alpaca_minutes,
)


logger = logging.getLogger(__name__)
_EASTMONEY_SEARCH = "https://searchapi.eastmoney.com/api/suggest/get"
_EASTMONEY_MARKETS = {"NASDAQ": "105", "NYSE": "106", "AMEX": "107"}
_PRICE_BINS = 16
_MAX_RAW_ROWS = 3000
_SAMPLE_SESSIONS = 5
_MARKET_TZ = ZoneInfo("America/New_York")
_PROVIDER_TZ = ZoneInfo("Asia/Shanghai")
_FRESH_SECONDS = 90
_RETRY_SECONDS = 30
_MAX_WAIT_SECONDS = 8
_ALPACA_WAIT_SECONDS = 5
_MAX_CONCURRENT_REQUESTS = 2
_MAX_CACHED_SYMBOLS = 48
_WORKERS = ThreadPoolExecutor(max_workers=_MAX_CONCURRENT_REQUESTS, thread_name_prefix="us-volume-profile")
_LOCK = Lock()

UnavailableReason = Literal[
    "unsupported_symbol", "provider_unavailable", "no_regular_session_data", "temporarily_busy",
]
VolumeSource = Literal["alpaca_sip", "akshare_eastmoney"]


class VolumeBin(TypedDict):
    price_low: float
    price_high: float
    volume: float
    volume_percent: float


class UsVolumeProfile(TypedDict):
    stock_code: str
    status: Literal["available", "unavailable"]
    reason: UnavailableReason | None
    source: VolumeSource
    method: Literal["minute_close"]
    bar_interval_minutes: Literal[1]
    session_timezone: Literal["America/New_York"]
    provider_symbol: str | None
    window_start: str | None
    window_end: str | None
    retrieved_at: str | None
    session_count: int
    includes_current_partial_session: bool
    bar_count: int
    total_volume: float
    bins: list[VolumeBin]


@dataclass(frozen=True)
class _MinuteSample:
    provider_symbol: str | None = None
    bars: pd.DataFrame | None = None
    reason: UnavailableReason | None = None
    alpaca_bars: list[tuple[datetime, float, float]] | None = None
    retrieved_at: datetime | None = None


_CACHE: dict[str, tuple[float, _MinuteSample]] = {}
_JOBS: dict[str, Future[_MinuteSample]] = {}


def _resolve_eastmoney_symbol(stock_code: str) -> str | None:
    query = stock_code.replace(".", "_")
    response = requests.get(
        _EASTMONEY_SEARCH,
        params={"input": query, "type": "14", "count": "12"},
        timeout=(2, 3),
        allow_redirects=False,
    )
    response.raise_for_status()
    result = response.json()
    table = result.get("QuotationCodeTable") if isinstance(result, dict) else None
    if not isinstance(table, dict) or table.get("Status") != 0:
        raise ValueError("Eastmoney symbol catalog returned an invalid response")
    rows = table.get("Data")
    if rows is None and table.get("TotalCount") == 0:
        return None
    if not isinstance(rows, list):
        raise ValueError("Eastmoney symbol catalog returned invalid rows")

    ids = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("Code") != query or row.get("Classify") != "UsStock":
            continue
        prefix = _EASTMONEY_MARKETS.get(str(row.get("JYS") or "").upper())
        provider_id = row.get("QuoteID")
        if prefix and provider_id == f"{prefix}.{query}":
            ids.add(provider_id)
    return next(iter(ids)) if len(ids) == 1 else None


def _fetch_minutes(provider_symbol: str) -> pd.DataFrame:
    import akshare as ak

    return _akshare_call_with_timeout(
        ak.stock_us_hist_min_em,
        symbol=provider_symbol,
        timeout=6,
        call_name="stock_us_hist_min_em",
    )


def _fetch_sample(stock_code: str) -> _MinuteSample:
    if alpaca_volume_configured():
        try:
            minutes = fetch_alpaca_minutes(stock_code, datetime.now(_MARKET_TZ))
            if any(volume > 0 for _, _, volume in minutes):
                return _MinuteSample(provider_symbol=alpaca_volume_symbol(stock_code), alpaca_bars=minutes)
        except Exception as error:
            logger.info("Alpaca U.S. volume profile source unavailable (%s)", type(error).__name__)

    provider_symbol = None
    try:
        provider_symbol = _resolve_eastmoney_symbol(stock_code)
        if provider_symbol is None:
            return _MinuteSample(reason="unsupported_symbol")
        bars = _fetch_minutes(provider_symbol)
        if not isinstance(bars, pd.DataFrame):
            raise ValueError("AKShare minute data returned an invalid response")
        if bars.empty:
            return _MinuteSample(provider_symbol, reason="no_regular_session_data")
        required = ["时间", "收盘", "成交量"]
        if not set(required).issubset(bars.columns):
            raise ValueError("AKShare minute data omitted required fields")
        return _MinuteSample(provider_symbol, bars.loc[:, required].tail(_MAX_RAW_ROWS).copy())
    except Exception as error:
        logger.info("U.S. volume profile source unavailable (%s)", type(error).__name__)
        return _MinuteSample(provider_symbol, reason="provider_unavailable")


def _fetch_and_cache(stock_code: str) -> _MinuteSample:
    sample = _fetch_sample(stock_code)
    if sample.reason is None:
        sample = replace(sample, retrieved_at=datetime.now(timezone.utc))
    lifetime = _FRESH_SECONDS if sample.reason is None else _RETRY_SECONDS
    with _LOCK:
        if len(_CACHE) >= _MAX_CACHED_SYMBOLS:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[stock_code] = (monotonic() + lifetime, sample)
        _JOBS.pop(stock_code, None)
    return sample


def _cached_sample(stock_code: str) -> _MinuteSample:
    with _LOCK:
        cached = _CACHE.get(stock_code)
        if cached is not None and monotonic() < cached[0]:
            return cached[1]
        _CACHE.pop(stock_code, None)
        future = _JOBS.get(stock_code)
        if future is None:
            if len(_JOBS) >= _MAX_CONCURRENT_REQUESTS:
                return _MinuteSample(reason="temporarily_busy")
            future = _WORKERS.submit(_fetch_and_cache, stock_code)
            _JOBS[stock_code] = future
    try:
        timeout = _MAX_WAIT_SECONDS + (_ALPACA_WAIT_SECONDS if alpaca_volume_configured() else 0)
        return future.result(timeout=timeout)
    except TimeoutError:
        return _MinuteSample(reason="temporarily_busy")


def _unavailable(
    stock_code: str, reason: UnavailableReason, provider_symbol: str | None = None,
    *, source: VolumeSource = "akshare_eastmoney",
) -> UsVolumeProfile:
    return {
        "stock_code": stock_code,
        "status": "unavailable",
        "reason": reason,
        "source": source,
        "method": "minute_close",
        "bar_interval_minutes": 1,
        "session_timezone": "America/New_York",
        "provider_symbol": provider_symbol,
        "window_start": None,
        "window_end": None,
        "retrieved_at": None,
        "session_count": 0,
        "includes_current_partial_session": False,
        "bar_count": 0,
        "total_volume": 0.0,
        "bins": [],
    }


def _regular_session_bars(
    bars: pd.DataFrame, cutoff: datetime,
) -> tuple[dict[datetime, tuple[float, float]], bool]:
    if not trading_calendar._XCALS_AVAILABLE:
        return {}, False
    calendar = trading_calendar.xcals.get_calendar(trading_calendar.MARKET_EXCHANGE["us"])
    sessions = calendar.sessions_in_range(cutoff.date() - timedelta(days=16), cutoff.date())
    session_bounds: dict[date, tuple[datetime, datetime]] = {
        session.date(): (
            calendar.session_open(session).to_pydatetime().astimezone(_MARKET_TZ),
            calendar.session_close(session).to_pydatetime().astimezone(_MARKET_TZ),
        )
        for session in sessions[-_SAMPLE_SESSIONS:]
    }
    deduped = {}
    for raw_time, raw_close, raw_volume in bars.itertuples(index=False, name=None):
        try:
            timestamp = pd.Timestamp(raw_time)
            if pd.isna(timestamp):
                continue
            if timestamp.tzinfo is None:
                timestamp = timestamp.tz_localize(_PROVIDER_TZ)
            minute = timestamp.tz_convert(_MARKET_TZ).to_pydatetime().replace(second=0, microsecond=0)
            close, volume = float(raw_close), float(raw_volume)
        except (TypeError, ValueError, OverflowError):
            continue
        bounds = session_bounds.get(minute.date())
        if bounds is None or not bounds[0] <= minute <= bounds[1]:
            continue
        # Eastmoney includes a print stamped at the regular-session close.
        if min(minute + timedelta(minutes=1), bounds[1]) > cutoff:
            continue
        if 0 < close < float("inf") and 0 < volume < float("inf"):
            deduped[minute] = (close, volume)

    current_bounds = session_bounds.get(cutoff.date())
    last_current_minute = max((stamp for stamp in deduped if stamp.date() == cutoff.date()), default=None)
    current_partial = bool(
        current_bounds and last_current_minute is not None
        and (cutoff < current_bounds[1] or last_current_minute < current_bounds[1] - timedelta(minutes=1))
    )
    return deduped, current_partial


def _alpaca_bars_as_of(
    rows: list[tuple[datetime, float, float]], cutoff: datetime,
) -> tuple[dict[datetime, tuple[float, float]], bool]:
    # The Alpaca client already selects the five available regular sessions.
    # Also enforce this report's cutoff, which may precede the cached fetch.
    minute = timedelta(minutes=1)
    bars = {stamp: (close, volume) for stamp, close, volume in rows if stamp + minute <= cutoff}
    last_bar = max(bars, default=None)
    if last_bar is None or last_bar.date() != cutoff.date():
        return bars, False
    calendar = trading_calendar.xcals.get_calendar(trading_calendar.MARKET_EXCHANGE["us"])
    close_time = calendar.session_close(last_bar.date().isoformat()).to_pydatetime()
    return bars, last_bar + minute < close_time


def _price_bins(bars: list[tuple[float, float]], total: float) -> list[VolumeBin]:
    prices = {price for price, _ in bars}
    low, high = min(prices), max(prices)
    if low == high:
        return [{"price_low": low, "price_high": high, "volume": total, "volume_percent": 100.0}]

    edges = np.unique(np.linspace(low, high, min(_PRICE_BINS, len(prices)) + 1)).tolist()
    levels: list[list[float]] = [[] for _ in range(len(edges) - 1)]
    for price, volume in bars:
        index = min(bisect_right(edges, price) - 1, len(levels) - 1)
        levels[index].append(volume)
    return [
        {
            "price_low": edges[index],
            "price_high": edges[index + 1],
            "volume": volume,
            "volume_percent": volume / total * 100.0,
        }
        for index, level in enumerate(levels)
        if (volume := fsum(level)) > 0
    ]


def get_us_volume_profile(stock_code: str, *, as_of: datetime | None = None) -> UsVolumeProfile:
    """Attribute each available regular-session minute's volume to its close."""
    code = (stock_code or "").strip().upper().removesuffix(".US").replace("-", ".").replace("_", ".")[:32]
    if not is_us_stock_code(code):
        return _unavailable(code, "unsupported_symbol")
    try:
        now = datetime.now(_MARKET_TZ)
        cutoff = min(now, trading_calendar.get_market_now("us", current_time=as_of)) if as_of is not None else now
        sample = _cached_sample(code)
        if sample.reason is not None:
            return _unavailable(code, sample.reason, sample.provider_symbol)
        source: VolumeSource = "akshare_eastmoney"
        if sample.alpaca_bars is not None:
            source = "alpaca_sip"
            bars, current_partial = _alpaca_bars_as_of(sample.alpaca_bars, cutoff)
        elif sample.bars is not None:
            bars, current_partial = _regular_session_bars(sample.bars, cutoff)
        else:
            return _unavailable(code, "provider_unavailable", sample.provider_symbol)
        total = fsum(volume for _, volume in bars.values())
        if not bars or total <= 0 or not isfinite(total):
            return _unavailable(code, "no_regular_session_data", sample.provider_symbol, source=source)
        return {
            "stock_code": code,
            "status": "available",
            "reason": None,
            "source": source,
            "method": "minute_close",
            "bar_interval_minutes": 1,
            "session_timezone": "America/New_York",
            "provider_symbol": sample.provider_symbol,
            "window_start": min(bars).isoformat(),
            "window_end": max(bars).isoformat(),
            "retrieved_at": sample.retrieved_at.isoformat() if sample.retrieved_at else None,
            "session_count": len({stamp.date() for stamp in bars}),
            "includes_current_partial_session": current_partial,
            "bar_count": len(bars),
            "total_volume": total,
            "bins": _price_bins(list(bars.values()), total),
        }
    except Exception as error:
        logger.info("U.S. volume profile unavailable (%s)", type(error).__name__)
        return _unavailable(code, "provider_unavailable")
