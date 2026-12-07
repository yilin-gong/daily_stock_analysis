"""US regular-session hourly candles anchored to an immutable saved report."""

from __future__ import annotations

import asyncio
import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from threading import Lock
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from src.core.trading_calendar import get_trading_dates, get_trading_session_close, get_trading_session_open
from src.market_phase_summary import extract_market_phase_summary
from src.services.alpaca_volume_data import _credentials, _read_page, alpaca_volume_symbol
from src.services.report_chart_price_cache import (
    CachedChartPrices, claim_chart_prices, finish_chart_prices, read_chart_prices,
)
from src.services.report_technical_chart import SNAPSHOT_KEY, _aware_time, _identity, _mapping, _value
from src.services.us_chart_archive import ArchivedUsBar, chart_archive_bar, chart_archive_editions, read_us_chart_bars, save_us_chart_bars
from src.storage import DatabaseManager

logger = logging.getLogger(__name__)
HOURLY_MIN_BARS = 20
HOURLY_MAX_BARS = 120
HOURLY_DEFAULT_BARS = 60
_WARMUP = 118
_WINDOW_BARS = HOURLY_MAX_BARS + _WARMUP
_ET = ZoneInfo("America/New_York")
_HOUR = timedelta(hours=1)
_HALF_HOUR = timedelta(minutes=30)
_PUBLICATION_DELAY = timedelta(minutes=16)
_PROVIDER_WAIT_SECONDS = 4.0
_YAHOO = "Yahoo Finance"
_ALPACA = "Alpaca SIP"
_BASIS = "provider_adjusted"
_SOURCES = {_YAHOO, _ALPACA}
_ADJUSTMENTS = {_YAHOO: "split_dividend", _ALPACA: "split"}
_VALID_ADJUSTMENTS = {"split", "split_dividend", "unadjusted"}
_FIELDS = ("open", "high", "low", "close", "volume")
_MAX_DOWNLOADS = 2
_POOL = ThreadPoolExecutor(max_workers=_MAX_DOWNLOADS, thread_name_prefix="report-hourly")
_WATCHLIST_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="watchlist-hourly")
_WATCHLIST_JOB_KEY = "us-watchlist-hourly-archive-v1"
_MAX_WATCHLIST_SYMBOLS = 48
_LOCK = Lock()


@dataclass(frozen=True)
class _Slot:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class _Edition:
    bars: tuple[dict[str, Any], ...]
    source: str | None
    queried_through: datetime
    fetched_at: datetime
    price_cache: str | None = None
    adjustment: str | None = None

    @property
    def effective_adjustment(self) -> str | None:
        return self.adjustment or _ADJUSTMENTS.get(self.source)

    @property
    def price_basis(self) -> str:
        return "unadjusted" if self.effective_adjustment == "unadjusted" else _BASIS


_JOBS: dict[tuple[DatabaseManager, str], Future[tuple[_Edition | None, bool]]] = {}
_WATCHLIST_JOBS: dict[DatabaseManager, Future[None]] = {}


def _slots(report_at: datetime) -> tuple[_Slot, ...]:
    today = report_at.astimezone(_ET).date()
    dates = get_trading_dates("us", today - timedelta(days=70), today)
    if dates is None:
        return ()
    slots = []
    for label in dates:
        day = label.date()
        opening = get_trading_session_open("us", day)
        closing = get_trading_session_close("us", day)
        if opening is None or closing is None or opening >= closing:
            return ()
        opened_at, closed_at = opening.astimezone(_ET), closing.astimezone(_ET)
        start = opened_at
        while start < closed_at:
            end = min(start + _HOUR, closed_at)
            if end > report_at:
                break
            slots.append(_Slot(start, end))
            start = end
    return tuple(slots[-_WINDOW_BARS:])


def _values(raw: Mapping[str, Any]) -> tuple[float, float, float, float, float | None] | None:
    opened, high, low, closed = (_value(raw.get(field)) for field in _FIELDS[:4])
    if None in (opened, high, low, closed) or not low <= min(opened, closed) <= max(opened, closed) <= high:
        return None
    volume = _value(raw.get("volume"), allow_zero=True)
    return opened, high, low, closed, volume


def _bars(
    raw: Sequence[tuple[datetime, Mapping[str, Any]]], slots: tuple[_Slot, ...],
) -> tuple[dict[str, Any], ...]:
    expected = {slot.start: (index, slot) for index, slot in enumerate(slots)}
    points = {}
    conflicts = set()
    for timestamp, price in raw:
        if timestamp not in expected or (values := _values(price)) is None:
            continue
        if points.setdefault(timestamp, values) != values:
            conflicts.add(timestamp)
    bars = []
    prior_index = None
    for timestamp in sorted(points.keys() - conflicts):
        index, slot = expected[timestamp]
        bars.append({
            "timestamp": slot.start.isoformat(), "ended_at": slot.end.isoformat(), "date": slot.start.date().isoformat(),
            **dict(zip(_FIELDS, points[timestamp], strict=True)),
            "session_break": prior_index is not None and index > prior_index + 1,
            "shortened": slot.end - slot.start < _HOUR,
        })
        prior_index = index
    return tuple(bars)


def _yahoo_bars(symbol: str, slots: tuple[_Slot, ...]) -> tuple[dict[str, Any], ...]:
    import yfinance as yf

    frame = yf.Ticker(symbol.replace(".", "-")).history(
        start=slots[0].start, end=slots[-1].end, interval="60m",
        prepost=False, auto_adjust=True, actions=False, timeout=3,
    )
    return _yahoo_frame_bars(frame, slots)


def _yahoo_frame_bars(frame, slots: tuple[_Slot, ...]) -> tuple[dict[str, Any], ...]:
    return _bars([
        (timestamp, {field: row.get(field.capitalize()) for field in _FIELDS})
        for stamp, row in frame.iterrows() if (timestamp := _aware_time(stamp)) is not None
    ], slots)


def _yahoo_watchlist_bars(codes: tuple[str, ...], slots: tuple[_Slot, ...]) -> dict[str, tuple[dict[str, Any], ...]]:
    import pandas as pd
    import yfinance as yf

    symbols = {code: code.replace(".", "-") for code in codes}
    frame = yf.download(
        list(symbols.values()), start=slots[0].start, end=slots[-1].end, interval="60m", prepost=False,
        auto_adjust=True, actions=False, ignore_tz=False, group_by="ticker", threads=6, timeout=4, progress=False,
    )
    if frame is None or frame.empty:
        return {}
    multi = isinstance(frame.columns, pd.MultiIndex)
    returned = set(frame.columns.get_level_values(0)) if multi else set()
    return {
        code: _yahoo_frame_bars(frame[ticker] if multi else frame, slots)
        for code, ticker in symbols.items() if ticker in returned or (not multi and len(symbols) == 1)
    }


def _archive_hourly_bars(
    candles: Sequence[Mapping[str, Any]], source: str, fetched_at: datetime,
) -> tuple[ArchivedUsBar, ...]:
    return tuple(bar for row in candles if (bar := chart_archive_bar(
        row["timestamp"], row["ended_at"], row, source=source, fetched_at=fetched_at,
        adjustment=_ADJUSTMENTS[source],
    )))


def _watchlist_attempted(cached: CachedChartPrices | None, through: datetime) -> set[str]:
    receipt = _mapping(cached.payload) if cached else {}
    codes = receipt.get("attempted")
    if _aware_time(receipt.get("through")) != through or not isinstance(codes, list):
        return set()
    return {code for code in codes if isinstance(code, str)}


def _fill_watchlist_archive(db: DatabaseManager, codes: tuple[str, ...], slots: tuple[_Slot, ...]) -> None:
    through = slots[-1].end
    cached = read_chart_prices(db, _WATCHLIST_JOB_KEY)
    attempted = _watchlist_attempted(cached, through)
    missing = tuple(code for code in codes if code not in attempted)[:_MAX_WATCHLIST_SYMBOLS]
    if not missing:
        return
    claim = claim_chart_prices(db, _WATCHLIST_JOB_KEY, invalid_saved_at=cached.saved_at if cached else None)
    if not claim.token:
        return
    try:
        try:
            returned = _yahoo_watchlist_bars(missing, slots)
            fetched_at = datetime.now(timezone.utc)
            saved = save_us_chart_bars(db, "1h", {
                code: _archive_hourly_bars(bars, _YAHOO, fetched_at) for code, bars in returned.items() if code in missing
            })
        except Exception as exc:
            logger.info("Watchlist hourly history batch unavailable (%s)", type(exc).__name__)
            saved = False

        finish_chart_prices(db, _WATCHLIST_JOB_KEY, claim.token, payload=json.dumps({
            "through": through.isoformat(), "attempted": sorted(attempted | set(missing)),
        }), complete=saved)
    except Exception:
        finish_chart_prices(db, _WATCHLIST_JOB_KEY, claim.token, payload=None, complete=False)
        raise


def schedule_watchlist_hourly_archive(db: DatabaseManager, watchlist: Sequence[str], *, now: datetime) -> None:
    """At most one active batch and one attempt per symbol and completed slot."""
    codes = tuple(dict.fromkeys(symbol for code in watchlist if (symbol := alpaca_volume_symbol(code))))
    if not codes or now.utcoffset() is None:
        return
    slots = _slots(now - _PUBLICATION_DELAY)
    if not slots:
        return
    cached = read_chart_prices(db, _WATCHLIST_JOB_KEY)
    if set(codes) <= _watchlist_attempted(cached, slots[-1].end):
        return
    with _LOCK:
        for old in [key for key, job in _WATCHLIST_JOBS.items() if job.done()]:
            del _WATCHLIST_JOBS[old]
        if not _WATCHLIST_JOBS:
            _WATCHLIST_JOBS[db] = _WATCHLIST_POOL.submit(_fill_watchlist_archive, db, codes, slots)


async def _alpaca_half_hours(symbol: str, slots: tuple[_Slot, ...]) -> list[Mapping[str, Any]]:
    import httpx

    key, secret = _credentials()
    if not key or not secret:
        return []
    params = {
        "timeframe": "30Min", "feed": "sip", "adjustment": "split", "currency": "USD",
        "asof": slots[-1].start.date().isoformat(),
        "start": slots[0].start.astimezone(timezone.utc).isoformat(),
        "end": slots[-1].end.astimezone(timezone.utc).isoformat(), "limit": "5000",
    }
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret, "Accept-Encoding": "identity"}
    async with asyncio.timeout(3), httpx.AsyncClient(headers=headers, timeout=2, follow_redirects=False) as client:
        response = await _read_page(client, f"https://data.alpaca.markets/v2/stocks/{symbol}/bars", params)
    bars = response.get("bars")
    if response.get("next_page_token") or not isinstance(bars, list):
        return []
    return [bar for bar in bars if isinstance(bar, Mapping)]


def _alpaca_bars(symbol: str, slots: tuple[_Slot, ...]) -> tuple[dict[str, Any], ...]:
    # Provider 1Hour starts at the top of the wall-clock hour. Two regular
    # 30-minute bars are required for a half-hour anchored NYSE interval.
    if any((slot.end - slot.start) % _HALF_HOUR or slot.start.minute not in (0, 30) for slot in slots):
        return ()
    half_hours = {}
    conflicts = set()
    for row in asyncio.run(_alpaca_half_hours(symbol, slots)):
        timestamp = _aware_time(row.get("t"))
        values = _values(dict(zip(_FIELDS, (row.get(field) for field in ("o", "h", "l", "c", "v")), strict=True)))
        if timestamp is not None and values is not None and half_hours.setdefault(timestamp, values) != values:
            conflicts.add(timestamp)

    rows = []
    for slot in slots:
        starts = tuple(slot.start + index * _HALF_HOUR for index in range((slot.end - slot.start) // _HALF_HOUR))
        if any(start not in half_hours or start in conflicts for start in starts):
            continue
        components = [half_hours[start] for start in starts]
        volumes = [bar[4] for bar in components]
        rows.append((slot.start, {
            "open": components[0][0], "high": max(bar[1] for bar in components), "low": min(bar[2] for bar in components),
            "close": components[-1][3], "volume": sum(volumes) if all(volume is not None for volume in volumes) else None,
        }))
    return _bars(rows, slots)


def _quality(edition: _Edition, slots: tuple[_Slot, ...]) -> tuple[int, int, int]:
    observed = {row["timestamp"]: row for row in edition.bars}
    latest_contiguous = 0
    for slot in reversed(slots):
        if slot.start.isoformat() not in observed:
            break
        latest_contiguous += 1
    return latest_contiguous, len(observed), sum(row["volume"] is not None for row in observed.values())


def _prefer_edition(candidate: _Edition, current: _Edition | None, slots: tuple[_Slot, ...]) -> bool:
    if current is None:
        return True
    offered, available = _quality(candidate, slots), _quality(current, slots)
    if (
        offered[:2] == available[:2] and candidate.source == current.source
        and candidate.effective_adjustment == current.effective_adjustment
        and candidate.fetched_at != current.fetched_at
        and tuple(bar["timestamp"] for bar in candidate.bars) == tuple(bar["timestamp"] for bar in current.bars)
    ):
        # For the same dated coverage from one provider, a newer correction
        # supersedes the cached edition even when it withdraws volume.
        return candidate.fetched_at > current.fetched_at
    return offered > available


def _archived_edition(db: DatabaseManager, symbol: str, slots: tuple[_Slot, ...], now: datetime) -> _Edition | None:
    saved = read_us_chart_bars(db, symbol, "1h", slots[0].start.date(), slots[-1].start.date())
    expected = {slot.start: slot.end for slot in slots}
    previous = None
    eligible = (bar for bar in saved if bar.source in _SOURCES and bar.fetched_at <= now
                and expected.get(bar.timestamp) == bar.ended_at)
    for cohort in chart_archive_editions(eligible):
        bars = _bars([(bar.timestamp, bar.values()) for bar in cohort], slots)
        if bars:
            edition = _Edition(bars, cohort[0].source, slots[-1].end, max(bar.fetched_at for bar in cohort),
                               "reused", adjustment=cohort[0].adjustment)
            if _prefer_edition(edition, previous, slots):
                previous = edition
    return previous


def _download(symbol: str, slots: tuple[_Slot, ...]) -> _Edition:
    sources = ((_YAHOO, _yahoo_bars), (_ALPACA, _alpaca_bars))
    best = _Edition((), None, slots[-1].end, datetime.now(timezone.utc))
    for source, fetch in sources:
        try:
            bars = fetch(symbol, slots)
        except Exception as exc:
            logger.debug("Hourly report candles unavailable from %s (%s)", source, type(exc).__name__)
            continue
        candidate = _Edition(bars, source, slots[-1].end, datetime.now(timezone.utc))
        if _quality(candidate, slots) > _quality(best, slots):
            best = candidate
        if _quality(best, slots) == (len(slots),) * 3:
            break
    return best


def _cache_key(symbol: str, slots: tuple[_Slot, ...]) -> str:
    # Symbols with different future adjustment anchors must not share a series.
    payload = ("report-us-hourly-v1", symbol, *(f"{slot.start.isoformat()}/{slot.end.isoformat()}" for slot in slots))
    return sha256("\0".join(payload).encode()).hexdigest()


def _cached(
    cached: CachedChartPrices | None, key: str, slots: tuple[_Slot, ...],
) -> _Edition | None:
    if cached is None:
        return None
    payload = _mapping(cached.payload)
    source, raw = payload.get("source"), payload.get("bars")
    adjustment = payload.get("adjustment")
    fetched = _aware_time(payload.get("fetched_at"))
    through = _aware_time(payload.get("queried_through"))
    if (
        payload.get("key") != key or (source is not None and (not isinstance(source, str) or source not in _SOURCES))
        or (adjustment is not None and (not isinstance(adjustment, str) or adjustment not in _VALID_ADJUSTMENTS))
        or fetched is None or through not in {slot.end for slot in slots}
        or not isinstance(raw, list) or len(raw) > len(slots) or bool(raw) != bool(source)
    ):
        return None
    rows = []
    for row in raw:
        if not isinstance(row, list) or len(row) != len(_FIELDS) + 1 or (timestamp := _aware_time(row[0])) is None:
            return None
        rows.append((timestamp, dict(zip(_FIELDS, row[1:], strict=True))))
    bars = _bars(rows, tuple(slot for slot in slots if slot.end <= through))
    if len(bars) != len(raw):
        return None
    edition = _Edition(bars, source, through, fetched, "reused" if bars else None, adjustment=adjustment)
    return edition if payload.get("price_basis") == edition.price_basis else None


def _encode(edition: _Edition, key: str) -> str:
    return json.dumps({
        "key": key, "source": edition.source, "price_basis": edition.price_basis,
        "adjustment": edition.effective_adjustment, "fetched_at": edition.fetched_at.isoformat(),
        "queried_through": edition.queried_through.isoformat(),
        "bars": [[bar["timestamp"], *(bar[field] for field in _FIELDS)] for bar in edition.bars],
    }, separators=(",", ":"), allow_nan=False)


def _fill(
    db: DatabaseManager, key: str, symbol: str, slots: tuple[_Slot, ...], mature: tuple[_Slot, ...],
    cached: CachedChartPrices | None, previous: _Edition | None,
) -> tuple[_Edition | None, bool]:
    invalid = cached.saved_at if cached is not None and (previous is None or previous.queried_through != mature[-1].end) else None
    claim = claim_chart_prices(db, key, invalid_saved_at=invalid)
    if claim.pending:
        return previous, True
    if claim.cached:
        current = _cached(claim.cached, key, slots)
        if current is not None and current.queried_through == mature[-1].end:
            return current if _prefer_edition(current, previous, mature) else previous, False
        claim = claim_chart_prices(db, key, invalid_saved_at=claim.cached.saved_at)
        if claim.pending:
            return previous, True
        if (current := _cached(claim.cached, key, slots)) is not None and current.queried_through == mature[-1].end:
            return current if _prefer_edition(current, previous, mature) else previous, False
    selected = _download(symbol, mature)
    if selected.bars and selected.source:
        save_us_chart_bars(db, "1h", {symbol: _archive_hourly_bars(selected.bars, selected.source, selected.fetched_at)})
    if previous is not None and not _prefer_edition(selected, previous, mature):
        # Refresh the partial cooldown without changing original price provenance.
        selected = replace(previous, queried_through=mature[-1].end)
    if claim.token:
        complete = _quality(selected, slots) == (len(slots),) * 3
        saved = finish_chart_prices(db, key, claim.token, payload=_encode(selected, key), complete=complete)
        if saved and selected.bars and selected.price_cache is None:
            selected = replace(selected, price_cache="saved")
    return selected, False


def _resolve(
    db: DatabaseManager, symbol: str, slots: tuple[_Slot, ...], now: datetime,
) -> tuple[_Edition | None, bool]:
    mature = tuple(slot for slot in slots if slot.end + _PUBLICATION_DELAY <= now)
    key = _cache_key(symbol, slots)
    entry = read_chart_prices(db, key)
    previous = _cached(entry, key, slots)
    settling = len(mature) < len(slots)
    if not mature:
        return None, True
    if previous is not None and previous.queried_through > mature[-1].end:
        previous = None
    archived = _archived_edition(db, symbol, mature, now)
    if archived is not None and _prefer_edition(archived, previous, mature):
        previous = archived
        if _quality(archived, mature) == (len(mature),) * 3:
            return archived, settling
    if entry and previous and entry.is_fresh() and previous.queried_through == mature[-1].end:
        return previous, settling
    with _LOCK:
        for job_key in [job_key for job_key, future in _JOBS.items() if future.done()]:
            del _JOBS[job_key]
        job_key = (db, key)
        future = _JOBS.get(job_key)
        if future is None:
            if len(_JOBS) >= _MAX_DOWNLOADS:
                return previous, True
            future = _POOL.submit(_fill, db, key, symbol, slots, mature, entry, previous)
            _JOBS[job_key] = future
    try:
        edition, pending = future.result(timeout=_PROVIDER_WAIT_SECONDS)
        resolved = edition or previous
        return resolved, pending or settling or (resolved is not None and resolved.queried_through < mature[-1].end)
    except TimeoutError:
        return previous, True
    except Exception as exc:
        logger.debug("Hourly report price refill failed (%s)", type(exc).__name__)
        return previous, False


def _hourly_result(code: str) -> dict[str, Any]:
    return {
        "stock_code": code, "market": None, "as_of_at": None, "as_of_session": None,
        "status": "unavailable", "reason": "unsupported_asset", "source": None, "price_basis": None,
        "data_mode": None, "price_cache": None, "provider_fetched_at": None,
        "interval": "1h", "session_timezone": _ET.key, "bars": [], "warmup_bars": [], "expected_timestamps": [],
    }


def load_watchlist_hourly_chart(
    db_manager: DatabaseManager, code: str, *, limit: int = HOURLY_DEFAULT_BARS, now: datetime,
) -> dict[str, Any]:
    """Read the current regular-session hourly window via the shared archive and cache."""
    result = _hourly_result(code)
    identity = _identity(code, None)
    if identity is None or identity.market != "us" or (symbol := alpaca_volume_symbol(identity.refill_code)) is None:
        return result
    result.update(stock_code=symbol, market="us")
    slots = _slots(now - _PUBLICATION_DELAY)
    return _hourly_window_result(db_manager, symbol, slots, now, limit, result)


def load_report_hourly_chart(
    report_id: int, *, db_manager: DatabaseManager, limit: int = HOURLY_DEFAULT_BARS, now: datetime | None = None,
) -> dict[str, Any] | None:
    """Resolve one saved report into its eligible closed regular-session hours."""
    record = db_manager.get_analysis_history_by_id(report_id)
    if record is None:
        return None
    result = {**_hourly_result(record.code), "report_id": report_id, "report_at": None}
    code = record.code
    context = _mapping(record.context_snapshot)
    if not isinstance(code, str) or code.upper() == "MARKET" or "market_review" in (record.report_type, context.get("report_kind")):
        return result
    if _mapping(record.raw_result).get("success") is False:
        return {**result, "reason": "report_failed"}
    summary = extract_market_phase_summary(context) or {}
    frozen = _mapping(context.get(SNAPSHOT_KEY))
    if frozen.get("stock_code") != code:
        frozen = {}
    identity = _identity(code, summary.get("market") or frozen.get("market"))
    if identity is None:
        return {**result, "reason": "invalid_report_identity"}
    result["market"] = identity.market
    if identity.market != "us" or (symbol := alpaca_volume_symbol(identity.refill_code)) is None:
        return result
    stamp = now or datetime.now(timezone.utc)
    observed = _aware_time(summary.get("market_local_time")) or _aware_time(frozen.get("report_at"))
    known = [point for point in (observed, _aware_time(record.created_at)) if point is not None]
    if stamp.utcoffset() is None or not known or min(known) > stamp:
        return {**result, "reason": "missing_report_time"}
    report_at = min(known)
    result["report_at"] = report_at.isoformat()
    return _hourly_window_result(db_manager, symbol, _slots(report_at), stamp, limit, result)


def _hourly_window_result(
    db_manager: DatabaseManager, symbol: str, slots: tuple[_Slot, ...], stamp: datetime,
    limit: int, result: dict[str, Any],
) -> dict[str, Any]:
    if not slots:
        return {**result, "reason": "calendar_unavailable"}
    result.update(as_of_at=slots[-1].end.isoformat(), as_of_session=slots[-1].start.date().isoformat())
    edition, pending = _resolve(db_manager, symbol, slots, stamp)
    if edition is None or not edition.bars:
        return {**result, "reason": "provider_pending" if pending else "no_hourly_bars"}

    limit = max(HOURLY_MIN_BARS, min(int(limit), HOURLY_MAX_BARS))
    selected = list(edition.bars[-limit:])
    expected = [slot.start.isoformat() for slot in slots]
    present = {row["timestamp"] for row in selected}
    if pending:
        reason = "provider_pending"
    elif set(expected[-limit:]) - present:
        reason = "missing_sessions" if selected[0]["timestamp"] <= expected[-limit] else "insufficient_history"
    elif any(row["volume"] is None for row in selected):
        reason = "missing_volume"
    else:
        reason = None
    return {
        **result, "status": "partial" if reason else "available", "reason": reason,
        "source": edition.source, "price_basis": edition.price_basis, "data_mode": "provider_reconstruction",
        "price_cache": edition.price_cache, "provider_fetched_at": edition.fetched_at.isoformat(),
        "bars": selected, "warmup_bars": list(edition.bars), "expected_timestamps": expected,
    }
