"""Select complete US regular-session evidence for the homepage's price checks."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from math import isclose, isfinite
from typing import TYPE_CHECKING

from sqlalchemy import select

from src.core.trading_calendar import get_trading_session_close
from src.storage import DatabaseManager, StockDaily

if TYPE_CHECKING:
    from src.services.home_daily_backfill import HomeDailyWindow

logger = logging.getLogger(__name__)
_YAHOO_LOCAL = frozenset({"YfinanceFetcher", "yfinance", "Yahoo Finance"})
_PROVIDER_BASES = {
    "yfinance_adjusted": "split_dividend_adjusted",
    "alpaca_sip_all": "split_dividend_adjusted",
}


@dataclass(frozen=True)
class HomeDailySeries:
    values: tuple[float, ...]
    source: str


@dataclass(frozen=True)
class HomeDailySymbolEvidence:
    latest_close: bool
    prices: HomeDailySeries | None
    volumes: HomeDailySeries | None
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class HomeDailyEvidence:
    sessions: tuple[date, ...] = ()
    closed_at: datetime | None = None
    by_symbol: dict[str, HomeDailySymbolEvidence] = field(default_factory=dict)
    refresh_pending: bool = False


@dataclass(frozen=True)
class _CompletedBar:
    raw_code: str
    date: date
    source: str
    observed: datetime
    close: float | None
    volume: float | None


@dataclass(frozen=True)
class _CachedEvidence:
    prices: dict[date, float] = field(default_factory=dict)
    volumes: dict[date, float] = field(default_factory=dict)
    source: str | None = None
    volume_reason: str | None = None


def _positive(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value) and value > 0:
        return float(value)
    return None


def _aliases(codes: Sequence[str]) -> dict[str, str]:
    aliases = {}
    for code in codes:
        for raw in (code, code.replace(".", "-"), code.replace(".", "_")):
            aliases[raw] = code
            aliases[f"{raw}.US"] = code
    return aliases


def _read_local(
    db: DatabaseManager, codes: Sequence[str], closes: dict[date, datetime], now: datetime,
) -> tuple[dict[str, list[_CompletedBar]], set[str]]:
    aliases = _aliases(codes)
    raw_codes = sorted(aliases)
    latest = next(reversed(closes))
    by_symbol = defaultdict(list)
    seen_preclose = set()
    with db.get_session() as session:
        for index in range(0, len(raw_codes), 400):
            rows = session.execute(select(
                StockDaily.code, StockDaily.date, StockDaily.close, StockDaily.volume,
                StockDaily.data_source, StockDaily.updated_at,
            ).where(StockDaily.code.in_(raw_codes[index:index + 400]), StockDaily.date.in_(closes)))
            for raw, day, close, volume, source, revision in rows:
                source = (source or "").strip()
                if not source or source.lower() == "unknown" or revision is None:
                    continue
                code = aliases[raw]
                price = _positive(close)
                observed = revision.astimezone(timezone.utc)
                if observed < closes[day]:
                    if day == latest and price is not None:
                        seen_preclose.add(code)
                    continue
                if observed <= now:
                    by_symbol[code].append(_CompletedBar(raw, day, source, observed, price, _positive(volume)))
    return by_symbol, seen_preclose


def _local_series(
    bars: Sequence[_CompletedBar], sessions: tuple[date, ...],
) -> tuple[HomeDailySeries | None, HomeDailySeries | None]:
    # StockDaily does not store a vendor's adjustment factors. A timestamp
    # identifies one local fetch edition but need only follow each bar's own close.
    batches = defaultdict(dict)
    for bar in bars:
        batches[bar.observed, bar.source, bar.raw_code][bar.date] = bar
    prices = volumes = None
    for (_, source, _), dated in sorted(batches.items(), reverse=True):
        if len(dated) != len(sessions):
            continue
        if prices is None and all(bar.close is not None for bar in dated.values()):
            prices = HomeDailySeries(tuple(dated[day].close for day in sessions), source)
        if volumes is None and all(bar.volume is not None for bar in dated.values()):
            volumes = HomeDailySeries(tuple(dated[day].volume for day in sessions), source)
        if prices is not None and volumes is not None:
            break
    return prices, volumes


def _reference(
    window: HomeDailyWindow | None, sessions: tuple[date, ...], close_at: datetime, now: datetime,
    local_bars: Sequence[_CompletedBar],
) -> _CachedEvidence:
    if (
        window is None or window.source not in _PROVIDER_BASES
        or window.price_basis != _PROVIDER_BASES[window.source]
        or window.fetched_at.utcoffset() is None or not close_at <= window.fetched_at <= now
    ):
        return _CachedEvidence()
    expected = set(sessions)
    prices = {
        day: price for day, bar in window.bars.items()
        if day in expected and (price := _positive(bar.close)) is not None
    }
    comparable = window.volume_status in {"available", "missing_volume"}
    volumes = {
        day: volume for day, bar in window.bars.items()
        if comparable and day in expected and (volume := _positive(bar.volume)) is not None
    }
    if comparable and window.source == "yfinance_adjusted" and len(volumes) < len(sessions):
        # The Yahoo cache has verified that this whole window is split-free.
        # Reuse a completed local Yahoo share volume only when that same day's
        # adjusted close agrees with the trusted edition. Never merge vendors.
        for point in sorted(local_bars, key=lambda item: item.observed, reverse=True):
            if (
                point.source in _YAHOO_LOCAL and point.volume is not None and point.close is not None
                and point.date in prices and isclose(point.close, prices[point.date], rel_tol=1e-9)
            ):
                volumes.setdefault(point.date, point.volume)
    reason = window.volume_status if not comparable else None
    return _CachedEvidence(prices, volumes, window.source, reason)


def _assess(
    local: Sequence[_CompletedBar], trusted: _CachedEvidence,
    sessions: tuple[date, ...], *, latest_preclose: bool,
) -> HomeDailySymbolEvidence:
    prices, volumes = _local_series(local, sessions)
    if trusted.source and len(trusted.prices) == len(sessions):
        prices = HomeDailySeries(tuple(trusted.prices[day] for day in sessions), trusted.source)
    if trusted.source and len(trusted.volumes) == len(sessions):
        volumes = HomeDailySeries(tuple(trusted.volumes[day] for day in sessions), trusted.source)
    if trusted.volume_reason == "split_in_window":
        # Adjusted closes may still be valid across a split. Legacy local
        # volume has no split-normalization metadata.
        volumes = None

    price_dates = {point.date for point in local if point.close is not None} | trusted.prices.keys()
    volume_dates = {point.date for point in local if point.volume is not None} | trusted.volumes.keys()
    latest_close = sessions[-1] in price_dates
    reasons = []
    if not latest_close:
        reasons.append("incomplete_latest_close" if latest_preclose else "missing_latest_close")
    elif prices is None:
        reasons.append("insufficient_history" if len(price_dates) < len(sessions) else "incompatible_price_basis")
    if volumes is None:
        if trusted.volume_reason in {"split_in_window", "split_history_unavailable"}:
            reasons.append(trusted.volume_reason)
        else:
            reasons.append("missing_volume" if len(volume_dates) < len(sessions) else "incompatible_volume_basis")
    return HomeDailySymbolEvidence(latest_close, prices, volumes, tuple(reasons))


def read_home_daily_evidence(
    db_manager: DatabaseManager, codes: Sequence[str], *, now: datetime, allow_backfill: bool = False,
) -> HomeDailyEvidence:
    """Read the current completed session and optionally queue a bounded gap refill."""
    from src.services.home_daily_backfill import (
        home_daily_sessions,
        read_home_daily_windows,
        schedule_home_daily_backfill,
    )

    sessions = home_daily_sessions(now)
    if not sessions:
        return HomeDailyEvidence()
    closes = {day: get_trading_session_close("us", day) for day in sessions}
    if any(closed is None or closed > now for closed in closes.values()):
        return HomeDailyEvidence()
    close_at = closes[sessions[-1]]

    local, seen_preclose = _read_local(db_manager, codes, closes, now)
    pending = False
    windows = {}
    try:
        cached = read_home_daily_windows(db_manager, codes, sessions, now=now)
        windows, pending = cached.by_symbol, cached.refresh_pending
    except Exception as exc:
        logger.warning("Home daily window cache unavailable (%s)", type(exc).__name__)

    by_symbol = {}
    missing = []
    for code in codes:
        points = local.get(code, ())
        reference = _reference(windows.get(code), sessions, close_at, now, points)
        evidence = _assess(points, reference, sessions, latest_preclose=code in seen_preclose)
        by_symbol[code] = evidence
        if evidence.prices is None or evidence.volumes is None:
            missing.append(code)
    if allow_backfill and missing:
        try:
            pending = schedule_home_daily_backfill(db_manager, missing, sessions, now=now) or pending
        except Exception as exc:
            logger.warning("Home daily window refill unavailable (%s)", type(exc).__name__)
    return HomeDailyEvidence(sessions, close_at, by_symbol, bool(missing) and pending)
