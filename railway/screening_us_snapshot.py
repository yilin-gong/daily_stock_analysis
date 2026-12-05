"""Bounded, completed-session U.S. screening data from the existing Yahoo provider."""

from __future__ import annotations

import hashlib
import logging
import math
import threading
import time
from collections.abc import Iterable
from copy import copy
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from data_provider.us_index_mapping import is_us_stock_code
from src.core import trading_calendar
from src.services.screening.snapshot_us import fetch_us_universe


logger = logging.getLogger(__name__)
_MAX_TICKERS = 60
_MAX_WORKERS = 4
_REQUEST_TIMEOUT_SECONDS = 8
_CACHE_TTL_SECONDS = 600
_SNAPSHOT_SOURCE = "yfinance_us_daily"
_SNAPSHOT_LOCK = threading.Lock()
_LAST_SNAPSHOT: tuple[tuple[date, tuple[str, ...]], float, pd.DataFrame] | None = None


def _completed_sessions(now: datetime) -> tuple[date, date]:
    if not trading_calendar._XCALS_AVAILABLE:
        raise RuntimeError("The NYSE calendar is unavailable for U.S. screening.")
    try:
        calendar = trading_calendar.xcals.get_calendar(trading_calendar.MARKET_EXCHANGE["us"])
        local_date = trading_calendar.get_market_now("us", current_time=now).date()
        latest = calendar.date_to_session(local_date, direction="previous")
        if now < calendar.session_close(latest):
            latest = calendar.previous_session(latest)
        return latest.date(), calendar.previous_session(latest).date()
    except (AttributeError, TypeError, ValueError) as exc:
        raise RuntimeError("Could not verify the latest completed NYSE session.") from exc


def _candidate_tickers(watchlist: list[str]) -> tuple[str, ...]:
    candidates: dict[str, None] = {}
    for item in [*watchlist, *fetch_us_universe("default")]:
        ticker = item.strip().upper().removesuffix(".US").replace("-", ".")
        if is_us_stock_code(ticker):
            candidates[ticker.replace(".", "-")] = None
        if len(candidates) == _MAX_TICKERS:
            break
    return tuple(candidates)


def _quoted_row(
    day_bars: pd.DataFrame, ticker: str, as_of: date, previous_session: date
) -> dict | None:
    if day_bars.empty or not {"Close", "Volume"} <= set(day_bars.columns):
        return None
    frame = day_bars.copy()
    frame.index = pd.DatetimeIndex(frame.index).date
    frame = frame.loc[~frame.index.duplicated(keep="last")].sort_index()
    if as_of not in frame.index or previous_session not in frame.index:
        return None

    try:
        close = float(frame.at[as_of, "Close"])
        previous_close = float(frame.at[previous_session, "Close"])
        volume = float(frame.at[as_of, "Volume"])
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(value) or value <= 0 for value in (close, previous_close, volume)):
        return None
    amount = close * volume
    change_pct = (close / previous_close - 1) * 100
    if not (math.isfinite(amount) and math.isfinite(change_pct)):
        return None
    prior_volume = pd.to_numeric(frame.loc[frame.index < as_of, "Volume"], errors="coerce")
    prior_volume = prior_volume.loc[(prior_volume > 0) & (prior_volume < float("inf"))].tail(20)
    volume_ratio = volume / float(prior_volume.mean()) if len(prior_volume) >= 5 else None

    return {
        "code": ticker.replace("-", "."),
        "name": ticker.replace("-", "."),
        "price": close,
        "change_pct": change_pct,
        "amount": amount,
        "volume_ratio": volume_ratio if volume_ratio is None or math.isfinite(volume_ratio) else None,
        "daily_observation": {
            "source": _SNAPSHOT_SOURCE,
            "session_date": as_of.isoformat(),
            "adjusted_close": close,
            "change_pct": change_pct,
            "estimated_dollar_volume": amount,
        },
    }


def completed_us_daily_observation(value: object) -> dict | None:
    """Validate evidence after it has crossed the screening pipeline boundary."""
    if not isinstance(value, dict) or value.get("source") != _SNAPSHOT_SOURCE:
        return None
    session = value.get("session_date")
    if not isinstance(session, str):
        return None
    try:
        if date.fromisoformat(session).isoformat() != session:
            return None
    except ValueError:
        return None
    fields = ("adjusted_close", "change_pct", "estimated_dollar_volume")
    metrics = {key: value.get(key) for key in fields}
    if any(type(number) not in (int, float) or not math.isfinite(number) for number in metrics.values()):
        return None
    if metrics["adjusted_close"] <= 0 or metrics["estimated_dollar_volume"] <= 0:
        return None
    return {"source": _SNAPSHOT_SOURCE, "session_date": session, **metrics}


def _membership_fingerprint(symbols: Iterable[str]) -> str:
    canonical = sorted({symbol.upper().replace("-", ".") for symbol in symbols})
    return hashlib.sha256("\n".join(canonical).encode("ascii")).hexdigest()


def _download(tickers: tuple[str, ...], as_of: date, previous_session: date) -> pd.DataFrame:
    import yfinance as yf

    try:
        history = yf.download(
            list(tickers),
            start=(as_of - timedelta(days=45)).isoformat(),
            end=(as_of + timedelta(days=1)).isoformat(),
            interval="1d",
            group_by="ticker",
            auto_adjust=True,
            progress=False,
            threads=_MAX_WORKERS,
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        raise RuntimeError("Yahoo Finance could not load U.S. daily bars.") from exc
    if history is None or history.empty:
        raise RuntimeError(f"Yahoo Finance has no U.S. daily bars for completed session {as_of.isoformat()}.")

    columns = history.columns
    rows = []
    for ticker in tickers:
        if isinstance(columns, pd.MultiIndex):
            if ticker not in columns.get_level_values(0):
                continue
            bars = history[ticker]
        elif len(tickers) == 1:
            bars = history
        else:
            continue
        row = _quoted_row(bars, ticker, as_of, previous_session)
        if row is not None:
            rows.append(row)

    if not rows:
        raise RuntimeError(f"No U.S. candidates had both required daily bars through {as_of.isoformat()}.")
    snapshot = pd.DataFrame(rows)
    snapshot.attrs.update({
        "snapshot_source": _SNAPSHOT_SOURCE,
        "snapshot_as_of": as_of.isoformat(),
        "snapshot_universe_count": len(tickers),
        "snapshot_universe_fingerprint": _membership_fingerprint(tickers),
        "snapshot_coverage_fingerprint": _membership_fingerprint(row["code"] for row in rows),
    })
    logger.info("U.S. screening daily snapshot session=%s requested=%d available=%d", as_of, len(tickers), len(rows))
    return snapshot


def fetch_us_watchlist_snapshot() -> pd.DataFrame:
    """Read the current watchlist and screen the last completed NYSE session."""
    from src.config import get_config

    global _LAST_SNAPSHOT
    config = copy(get_config())
    config.refresh_stock_list()
    tickers = _candidate_tickers(config.stock_list)
    as_of, previous_session = _completed_sessions(datetime.now(timezone.utc))
    key = (as_of, tickers)
    if not _SNAPSHOT_LOCK.acquire(timeout=5):
        raise RuntimeError("A U.S. screening snapshot is already being refreshed. Please try again shortly.")
    try:
        cached = _LAST_SNAPSHOT
        if cached is not None and cached[0] == key and time.monotonic() - cached[1] < _CACHE_TTL_SECONDS:
            return cached[2].copy(deep=True)
        snapshot = _download(tickers, as_of, previous_session)
        _LAST_SNAPSHOT = (key, time.monotonic(), snapshot)
        return snapshot.copy(deep=True)
    finally:
        _SNAPSHOT_LOCK.release()
