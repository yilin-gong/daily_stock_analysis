"""Persist bounded, coherent US daily editions for Home attention checks."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from numbers import Real
from threading import Lock

import httpx
from sqlalchemy import select

from src.core.trading_calendar import get_market_now, get_trading_dates, get_trading_session_close
from src.services.alpaca_volume_data import _credentials, alpaca_volume_symbol
from src.services.report_chart_price_cache import _write, claim_chart_prices, finish_chart_prices
from src.services.screening_scorecard_prices import _alpaca_day, _request_alpaca
from src.services.us_chart_archive import ArchivedUsBar, daily_chart_archive_bars, save_us_chart_bars
from src.storage import DatabaseManager, ReportChartPriceWindow

logger = logging.getLogger(__name__)
_SCOPE = "home-daily-v1"
_LEASE_KEY = f"{_SCOPE}:refresh"
_LEASE_SECONDS = 180
_RETRY_AFTER_SECONDS = (4 * 3600, 12 * 3600)
_MAX_SYMBOLS_PER_BATCH = 64
_SESSIONS = 21
_SETTLE = timedelta(minutes=15, seconds=30)
_YAHOO = "yfinance_adjusted"
_ALPACA = "alpaca_sip_all"
_BASIS = "split_dividend_adjusted"
_VOLUME_STATUSES = {"available", "missing_volume", "split_in_window", "split_history_unavailable"}
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="home-daily")
_LOCK = Lock()
_JOBS: dict[DatabaseManager, Future] = {}


@dataclass(frozen=True)
class HomeDailyBar:
    close: float
    volume: float | None


@dataclass(frozen=True)
class HomeDailyWindow:
    bars: dict[date, HomeDailyBar]
    source: str
    fetched_at: datetime
    volume_status: str
    price_basis: str = _BASIS
    archive_bars: tuple[ArchivedUsBar, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class HomeDailyWindows:
    by_symbol: dict[str, HomeDailyWindow] = field(default_factory=dict)
    refresh_pending: bool = False


@dataclass(frozen=True)
class _Edition:
    window: HomeDailyWindow | None
    attempts: int
    attempted_at: float
    retry_at: float | None
    archive_attempted: bool


def _now() -> datetime:
    return datetime.now(timezone.utc)


def home_daily_sessions(now: datetime) -> tuple[date, ...]:
    """The last 21 actual regular-session closes, including holiday/early-close rules."""
    if now.utcoffset() is None:
        return ()
    today = get_market_now("us", current_time=now).date()
    labels = get_trading_dates("us", today - timedelta(days=60), today)
    if labels is None or len(labels) < _SESSIONS:
        return ()
    latest_close = get_trading_session_close("us", labels[-1].date())
    if latest_close is None:
        return ()
    if latest_close > now:
        labels = labels[:-1]
    return tuple(label.date() for label in labels[-_SESSIONS:]) if len(labels) >= _SESSIONS else ()


def _codes(symbols: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(code for value in symbols if isinstance(value, str)
                               and (code := alpaca_volume_symbol(value))))


def _key(symbol: str, sessions: tuple[date, ...]) -> str:
    # Keep at most 14 rolling calendar-day slots per symbol. The payload checks
    # every session date, so an older edition in the same slot cannot be reused.
    return f"{_SCOPE}:{sessions[-1].toordinal() % 14}:{symbol}"


def _positive(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if isfinite(value) and value > 0 else None


def yahoo_volume_unverified_through(sessions: Sequence[date], splits: Mapping[date, float | None]) -> date | None:
    """Only share volume after the last split or unverified session is comparable."""
    return max((day for day in sessions if splits.get(day) not in (0, 1)), default=None)


def _complete(window: HomeDailyWindow | None) -> bool:
    return window is not None and len(window.bars) == _SESSIONS and all(
        bar.volume is not None for bar in window.bars.values()
    )


def _decode(row: ReportChartPriceWindow, sessions: tuple[date, ...]) -> _Edition | None:
    try:
        content = json.loads(row.payload or "{}")
        if content["sessions"] != [day.isoformat() for day in sessions]:
            return None
        attempts = content["attempts"]
        if type(attempts) is not int or not 1 <= attempts <= len(_RETRY_AFTER_SECONDS) + 1:
            return None
        archive_attempted = content.get("archive_attempted") is True
        if not content["bars"]:
            return _Edition(None, attempts, row.saved_at or 0, row.expires_at, archive_attempted)
        source, volume_status = content["source"], content["volume_status"]
        if source not in (_YAHOO, _ALPACA) or content["price_basis"] != _BASIS or volume_status not in _VOLUME_STATUSES:
            return None
        fetched = datetime.fromisoformat(content["fetched_at"])
        if fetched.utcoffset() is None:
            return None
        bars: dict[date, HomeDailyBar] = {}
        expected = set(sessions)
        for raw_date, raw_price, raw_volume in content["bars"]:
            day = date.fromisoformat(raw_date)
            price, volume = _positive(raw_price), _positive(raw_volume)
            if day not in expected or day in bars or price is None or (raw_volume is not None and volume is None):
                return None
            bars[day] = HomeDailyBar(price, volume)
        return _Edition(HomeDailyWindow(bars, source, fetched, volume_status), attempts, row.saved_at or 0,
                        row.expires_at, archive_attempted)
    except (KeyError, TypeError, ValueError):
        return None


def _read_cache(
    db: DatabaseManager, codes: tuple[str, ...], sessions: tuple[date, ...],
) -> tuple[dict[str, _Edition], bool]:
    keys = {_key(code, sessions): code for code in codes}
    editions: dict[str, _Edition] = {}
    pending = False
    try:
        with db.get_session() as session:
            lease = session.get(ReportChartPriceWindow, _LEASE_KEY)
            pending = bool(lease and lease.lease_until and lease.lease_until > _now().timestamp())
            key_list = list(keys)
            for offset in range(0, len(key_list), 400):
                rows = session.scalars(select(ReportChartPriceWindow).where(
                    ReportChartPriceWindow.cache_key.in_(key_list[offset:offset + 400]),
                ))
                for row in rows:
                    edition = _decode(row, sessions)
                    if edition is not None:
                        editions[keys[row.cache_key]] = edition
    except Exception as exc:
        logger.debug("Home daily cache read unavailable (%s)", type(exc).__name__)
    return editions, pending


def _fillable(edition: _Edition | None, now: datetime) -> bool:
    # The earlier Home cache stores close and volume only. Permit one archive
    # attempt after upgrade even when that summary still has complete coverage.
    if edition is None or not edition.archive_attempted:
        return True
    return (not _complete(edition.window) and edition.attempts <= len(_RETRY_AFTER_SECONDS)
            and edition.retry_at is not None and edition.retry_at <= now.timestamp())


def read_home_daily_windows(
    db_manager: DatabaseManager, symbols: Sequence[str], sessions: tuple[date, ...], *, now: datetime,
) -> HomeDailyWindows:
    """Return only durable cached observations. This path never contacts a provider."""
    codes = _codes(symbols)
    if len(sessions) != _SESSIONS or not codes:
        return HomeDailyWindows()
    with _LOCK:
        job = _JOBS.get(db_manager)
        local_pending = bool(job and not job.done())
    editions, pending = _read_cache(db_manager, codes, sessions)
    available = {
        code: edition.window for code, edition in editions.items()
        if edition.window is not None and edition.window.fetched_at <= now
    }
    return HomeDailyWindows(available, (local_pending or pending) and any(
        _fillable(editions.get(code), now) for code in codes
    ))


def _parse_window(
    items, sessions: tuple[date, ...], source: str, fetched_at: datetime, *, verify_yahoo_splits: bool,
    candles=(),
) -> HomeDailyWindow | None:
    expected = set(sessions)
    observed: dict[date, tuple[HomeDailyBar, float | None]] = {}
    for day, raw_price, raw_volume, raw_split in items:
        price = _positive(raw_price)
        if day not in expected or price is None:
            continue
        split = _positive(raw_split)
        if isinstance(raw_split, Real) and not isinstance(raw_split, bool) and raw_split == 0:
            split = 0.0
        row = (HomeDailyBar(price, _positive(raw_volume)), split)
        if observed.setdefault(day, row) != row:
            return None
    if not observed:
        return None
    status = "available"
    unverifiable_volume_through = None
    if verify_yahoo_splits:
        splits = {day: value for day, (_, value) in observed.items()}
        unverifiable_volume_through = yahoo_volume_unverified_through(sessions, splits)
        if any(value is not None and value not in (0, 1) for value in splits.values()):
            status = "split_in_window"
        elif unverifiable_volume_through is not None:
            status = "split_history_unavailable"
    bars = {
        day: bar if status == "available" else HomeDailyBar(bar.close, None)
        for day, (bar, _) in observed.items()
    }
    if status == "available" and (len(bars) != len(sessions) or any(bar.volume is None for bar in bars.values())):
        status = "missing_volume"
    verified_candles = (
        (day, {**row, "volume": observed[day][0].volume if unverifiable_volume_through is None
               or day > unverifiable_volume_through else None}) for day, row in candles if day in observed
    )
    archive_bars = daily_chart_archive_bars(verified_candles, source="Yahoo Finance" if source == _YAHOO else "Alpaca SIP",
                                          adjustment="split_dividend", fetched_at=fetched_at)
    return HomeDailyWindow(bars, source, fetched_at, status, archive_bars=archive_bars)


def _yahoo_windows(codes: tuple[str, ...], sessions: tuple[date, ...]) -> dict[str, HomeDailyWindow]:
    try:
        import pandas as pd
        import yfinance as yf

        tickers = {code: code.replace(".", "-") for code in codes}
        frame = yf.download(
            list(tickers.values()), start=sessions[0].isoformat(), end=(sessions[-1] + timedelta(days=1)).isoformat(),
            interval="1d", ignore_tz=True, group_by="ticker", auto_adjust=True, actions=True,
            progress=False, threads=6, timeout=4,
        )
        if frame is None or frame.empty:
            return {}
        multi = isinstance(frame.columns, pd.MultiIndex)
        names = set(frame.columns.get_level_values(0)) if multi else set()
        fetched = _now()
        windows = {}
        for code, ticker in tickers.items():
            if (multi and ticker not in names) or (not multi and len(tickers) != 1):
                continue
            data = frame[ticker] if multi else frame
            if "Close" not in data:
                continue
            readings = [((label.date() if isinstance(label, datetime) else label), row) for label, row in data.iterrows()]
            items = ((day, row.get("Close"), row.get("Volume"), row.get("Stock Splits")) for day, row in readings)
            candles = ((day, {field: row.get(field.capitalize()) for field in ("open", "high", "low", "close", "volume")})
                       for day, row in readings)
            window = _parse_window(items, sessions, _YAHOO, fetched, verify_yahoo_splits=True, candles=candles)
            if window is not None:
                windows[code] = window
        return windows
    except Exception as exc:
        logger.info("Yahoo Home daily bars unavailable (%s)", type(exc).__name__)
        return {}


def _alpaca_windows(
    codes: tuple[str, ...], sessions: tuple[date, ...], close: datetime,
) -> dict[str, HomeDailyWindow]:
    credentials = _credentials()
    if not codes or not all(credentials):
        return {}
    try:
        payload = asyncio.run(_request_alpaca(codes, sessions, close, credentials))
        rows = payload.get("bars")
        if payload.get("next_page_token") or not isinstance(rows, Mapping):
            return {}
        fetched = _now()
        windows = {}
        for code in codes:
            if not isinstance(rows.get(code), list):
                continue
            # Alpaca SIP adjustment=all normalizes both price and volume for splits.
            readings = [(_alpaca_day(row.get("t"), close), row) for row in rows[code] if isinstance(row, Mapping)]
            items = ((day, row.get("c"), row.get("v"), None) for day, row in readings)
            candles = ((day, dict(zip(("open", "high", "low", "close", "volume"),
                                      (row.get(key) for key in ("o", "h", "l", "c", "v")), strict=True)))
                       for day, row in readings)
            window = _parse_window(items, sessions, _ALPACA, fetched, verify_yahoo_splits=False, candles=candles)
            if window is not None:
                windows[code] = window
        return windows
    except (httpx.HTTPError, OSError, TypeError, ValueError, TimeoutError) as exc:
        logger.info("Alpaca Home daily bars unavailable (%s)", type(exc).__name__)
        return {}


def _quality(window: HomeDailyWindow | None) -> tuple[int, int]:
    return (len(window.bars), sum(bar.volume is not None for bar in window.bars.values())) if window else (0, 0)


def _extend_lease(db: DatabaseManager, token: str) -> bool:
    def extend(session):
        lease = session.get(ReportChartPriceWindow, _LEASE_KEY, with_for_update=True)
        if lease is None or lease.lease_token != token:
            return False
        lease.lease_until = _now().timestamp() + _LEASE_SECONDS
        return True

    return _write(db, extend)


def _publish(
    db: DatabaseManager, token: str, sessions: tuple[date, ...], requested: tuple[str, ...],
    previous: dict[str, _Edition], observed: dict[str, HomeDailyWindow],
) -> None:
    keys = {code: _key(code, sessions) for code in requested}
    labels = [day.isoformat() for day in sessions]

    def save(session):
        stamp = _now().timestamp()
        lease = session.get(ReportChartPriceWindow, _LEASE_KEY, with_for_update=True)
        if lease is None or lease.lease_token != token or (lease.lease_until or 0) <= stamp:
            return
        existing = {row.cache_key: row for row in session.scalars(select(ReportChartPriceWindow).where(
            ReportChartPriceWindow.cache_key.in_(keys.values()),
        ))}
        for code, key in keys.items():
            row = existing.get(key)
            if row is None:
                row = ReportChartPriceWindow(cache_key=key)
                session.add(row)
            old = previous.get(code)
            window = observed.get(code)
            if old is not None and _quality(old.window) >= _quality(window):
                window = old.window
            attempts = min((old.attempts if old else 0) + 1, len(_RETRY_AFTER_SECONDS) + 1)
            row.payload = json.dumps({
                "sessions": labels, "attempts": attempts, "archive_attempted": True,
                "source": window.source if window else None, "price_basis": _BASIS,
                "fetched_at": window.fetched_at.isoformat() if window else None,
                "volume_status": window.volume_status if window else None,
                "bars": [[day.isoformat(), bar.close, bar.volume] for day, bar in sorted(window.bars.items())]
                if window else [],
            }, separators=(",", ":"), allow_nan=False)
            row.saved_at = stamp
            row.expires_at = (
                stamp + _RETRY_AFTER_SECONDS[attempts - 1]
                if not _complete(window) and attempts <= len(_RETRY_AFTER_SECONDS) else None
            )
        session.delete(lease)

    _write(db, save)


def _fill(
    db: DatabaseManager, codes: tuple[str, ...], sessions: tuple[date, ...], close: datetime,
) -> None:
    claim = claim_chart_prices(db, _LEASE_KEY)
    if not claim.token:
        return
    try:
        if not _extend_lease(db, claim.token):
            return
        previous, _ = _read_cache(db, codes, sessions)
        now = _now()
        missing = (code for code in codes if _fillable(previous.get(code), now))
        ordered = sorted(missing, key=lambda code: previous[code].attempted_at if code in previous else 0)
        requested = tuple(ordered[:_MAX_SYMBOLS_PER_BATCH])
        if not requested:
            return
        observed = _yahoo_windows(requested, sessions)
        fallback = tuple(code for code in requested if not _complete(observed.get(code)))
        for code, window in _alpaca_windows(fallback, sessions, close).items():
            if _quality(window) > _quality(observed.get(code)):
                observed[code] = window
        save_us_chart_bars(db, "1d", {code: window.archive_bars for code, window in observed.items()})
        _publish(db, claim.token, sessions, requested, previous, observed)
    except Exception as exc:
        logger.info("Home daily backfill unavailable (%s)", type(exc).__name__)
    finally:
        finish_chart_prices(db, _LEASE_KEY, claim.token, payload=None, complete=False)


def schedule_home_daily_backfill(
    db_manager: DatabaseManager, symbols: Sequence[str], sessions: tuple[date, ...], *, now: datetime,
) -> bool:
    """Schedule at most one bounded fill; a true return means a worker is pending."""
    codes = _codes(symbols)
    if not codes or len(sessions) != _SESSIONS or sessions != home_daily_sessions(now):
        return False
    close = get_trading_session_close("us", sessions[-1])
    if close is None or now < close + _SETTLE:
        return False
    editions, pending = _read_cache(db_manager, codes, sessions)
    if not any(_fillable(editions.get(code), now) for code in codes):
        return False
    if pending:
        return True
    with _LOCK:
        for key in [key for key, job in _JOBS.items() if job.done()]:
            _JOBS.pop(key)
        if db_manager in _JOBS:
            return True
        if len(_JOBS) >= 2:
            return False
        _JOBS[db_manager] = _POOL.submit(_fill, db_manager, codes, sessions, close)
    return True
