"""Reconstruct individual U.S. trading phases from real five-minute candles."""

from __future__ import annotations

import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from threading import Lock
from typing import Any, Iterable, Literal
from zoneinfo import ZoneInfo

from src.core.trading_calendar import get_trading_dates
from src.market_phase_summary import extract_market_phase_summary
from src.services import watchlist_extended_quotes as extended
from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.services.report_chart_price_cache import CachedChartPrices, claim_chart_prices, finish_chart_prices, read_chart_prices
from src.services.report_technical_chart import SNAPSHOT_KEY, _aware_time, _identity, _mapping, _value
from src.storage import DatabaseManager

logger = logging.getLogger(__name__)
SessionName = Literal["pre", "regular", "post"]
_PHASE: dict[SessionName, extended.SessionPhase] = {"pre": "premarket", "regular": "regular", "post": "postmarket"}
_ET = ZoneInfo("America/New_York")
_STEP = timedelta(minutes=5)
_SETTLE = timedelta(seconds=15)
_HISTORY_DAYS = 60
_RETRY_SECONDS = 45
_WAIT_SECONDS = 2.5
_MAX_ACTIVE = 2
_POOL = ThreadPoolExecutor(max_workers=_MAX_ACTIVE, thread_name_prefix="us-session-chart")
_LOCK = Lock()
_FIELDS = ("open", "high", "low", "close", "volume")
_PRICE_FIELDS = _FIELDS[:4]
_SOURCES = {"yfinance": ("Yahoo Finance", "provider_adjusted"), "alpaca_sip_delayed": ("Alpaca SIP (delayed)", "unadjusted")}


@dataclass(frozen=True)
class _Edition:
    bars: tuple[dict[str, Any], ...]
    source: str | None
    fetched_at: datetime
    attempted_at: datetime
    through: datetime
    price_cache: str | None = None


_JOBS: dict[tuple[DatabaseManager, str], Future[tuple[_Edition | None, bool]]] = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _closed_through(session: extended.ExtendedSession, cutoff: datetime) -> datetime:
    if cutoff <= session.starts_at:
        return session.starts_at
    elapsed = min(cutoff, session.ends_at) - session.starts_at
    return session.starts_at + (elapsed // _STEP) * _STEP


def _bars(raw: Iterable[tuple[Any, Iterable[Any]]], session: extended.ExtendedSession, cutoff: datetime) -> tuple[dict[str, Any], ...]:
    points = {}
    conflicts = set()
    for value, fields in raw:
        start = _aware_time(value)
        if start is None or not session.starts_at <= start < start + _STEP <= cutoff:
            continue
        start = start.astimezone(_ET)
        if (start - session.starts_at) % _STEP:
            continue
        opened, high, low, closed, raw_volume = fields
        opened, high, low, closed = map(_value, (opened, high, low, closed))
        if None in (opened, high, low, closed) or not low <= min(opened, closed) <= max(opened, closed) <= high:
            continue
        volume = _value(raw_volume, allow_zero=True)
        prices = (opened, high, low, closed, volume)
        if points.setdefault(start, prices) != prices:
            conflicts.add(start)

    rows = []
    previous = None
    for start in sorted(points.keys() - conflicts):
        rows.append({
            "date": session.session_date.isoformat(), "timestamp": start.isoformat(), "ended_at": (start + _STEP).isoformat(),
            **dict(zip(_FIELDS, points[start], strict=True)),
            "session_break": previous is not None and start - previous > _STEP, "shortened": False,
        })
        previous = start
    return tuple(rows)


def _read(entry: CachedChartPrices | None, key: str, session: extended.ExtendedSession, now: datetime) -> _Edition | None:
    if entry is None:
        return None
    payload = _mapping(entry.payload)
    fetched, attempted, through = (_aware_time(payload.get(key)) for key in ("fetched_at", "attempted_at", "through"))
    raw = payload.get("bars")
    source = payload.get("source")
    if (
        payload.get("key") != key or fetched is None or attempted is None or through is None or attempted > now
        or not session.starts_at < through <= session.ends_at or through > attempted
        or (through - session.starts_at) % _STEP
        or not isinstance(raw, list) or len(raw) > 78 or bool(source) != bool(raw)
        or (source is not None and (not isinstance(source, str) or source not in _SOURCES))
        or any(not isinstance(row, list) or len(row) != len(_FIELDS) + 1 for row in raw)
    ):
        return None
    bars = _bars(((row[0], row[1:]) for row in raw), session, through)
    if len(bars) != len(raw):
        return None
    return _Edition(bars, source, fetched, attempted, through, "reused" if bars else None)


def _encode(edition: _Edition, key: str) -> str:
    return json.dumps({
        "key": key, "source": edition.source, "fetched_at": edition.fetched_at.isoformat(),
        "attempted_at": edition.attempted_at.isoformat(), "through": edition.through.isoformat(),
        "bars": [[bar["timestamp"], *(bar[field] for field in _FIELDS)] for bar in edition.bars],
    }, allow_nan=False, separators=(",", ":"))


def _download(symbol: str, session: extended.ExtendedSession, through: datetime, now: datetime) -> _Edition:
    series = extended.fetch_watchlist_session_bars(
        [symbol], session=session, now=now, interval_minutes=5, provider_order=("yfinance", "alpaca_sip_delayed"),
    ).get(symbol)
    bars = _bars((
        (bar.starts_at, (bar.open, bar.high, bar.low, bar.close, bar.volume)) for bar in series.bars
        if bar.ends_at == bar.starts_at + _STEP
    ), session, through) if series and series.source in _SOURCES else ()
    return _Edition(bars, series.source if bars else None, _now(), now, through)


def _needs_refresh(edition: _Edition, session: extended.ExtendedSession, target: datetime, now: datetime) -> bool:
    if edition.through < target:
        return True
    # The feed can publish a newly ended bar after the first read. Back off
    # between live attempts without forcing a user to wait for the next slot.
    latest = edition.bars[-1]["ended_at"] if edition.bars else None
    lagged = latest is None or _aware_time(latest) < target
    return lagged and now < session.ends_at + timedelta(minutes=20) and (now - edition.attempted_at).total_seconds() >= _RETRY_SECONDS


def _quality(edition: _Edition) -> tuple[int, str, int]:
    latest = edition.bars[-1]["timestamp"] if edition.bars else ""
    return len(edition.bars), latest, sum(bar["volume"] is not None for bar in edition.bars)


def _select_edition(previous: _Edition | None, current: _Edition, session: extended.ExtendedSession) -> _Edition:
    if previous is None or not previous.bars:
        return current
    if previous.source == current.source:
        old = {bar["timestamp"]: bar for bar in previous.bars}
        new = {bar["timestamp"]: bar for bar in current.bars}
        overlap = old.keys() & new.keys()
        if overlap and all(old[stamp][field] == new[stamp][field] for stamp in overlap for field in _PRICE_FIELDS):
            # Yahoo can revise a previously downloaded price basis. Agreeing
            # OHLC on common slots establishes the basis before filling gaps.
            for stamp in overlap:
                if new[stamp]["volume"] is None and old[stamp]["volume"] is not None:
                    new[stamp] = {**new[stamp], "volume": old[stamp]["volume"]}
            prices = ((stamp, tuple(bar[field] for field in _FIELDS)) for stamp, bar in (old | new).items())
            return replace(current, bars=_bars(prices, session, current.through))
    if _quality(current) >= _quality(previous):
        return current
    return replace(previous, attempted_at=current.attempted_at, through=current.through)


def _fill(
    db: DatabaseManager, key: str, symbol: str, session: extended.ExtendedSession, target: datetime,
    now: datetime, entry: CachedChartPrices | None, previous: _Edition | None,
) -> tuple[_Edition | None, bool]:
    invalid = entry.saved_at if entry else None
    claim = claim_chart_prices(db, key, invalid_saved_at=invalid)
    if claim.pending:
        return previous, True
    if claim.cached is not None:
        return _read(claim.cached, key, session, now) or previous, False
    try:
        current = _select_edition(previous, _download(symbol, session, target, now), session)
        if claim.token:
            complete = target == session.ends_at and len(current.bars) == (target - session.starts_at) // _STEP
            saved = finish_chart_prices(db, key, claim.token, payload=_encode(current, key), complete=complete)
            if saved and current.bars and current.price_cache is None:
                current = replace(current, price_cache="saved")
        return current, False
    except Exception as exc:
        logger.debug("US session candles could not be retrieved (%s)", type(exc).__name__)
        if claim.token:
            finish_chart_prices(db, key, claim.token, payload=None, complete=False)
        return previous, False


def _resolve(db: DatabaseManager, symbol: str, session: extended.ExtendedSession, now: datetime) -> tuple[_Edition | None, bool]:
    key = sha256(f"us-session-chart-v1:{symbol}:{session.starts_at.isoformat()}:{session.ends_at.isoformat()}".encode()).hexdigest()
    entry = read_chart_prices(db, key)
    previous = _read(entry, key, session, now)
    target = _closed_through(session, now - _SETTLE)
    if target <= session.starts_at:
        return None, True
    if now.astimezone(_ET).date() - session.session_date >= timedelta(days=_HISTORY_DAYS):
        return previous, False
    if entry and previous and entry.is_fresh() and not _needs_refresh(previous, session, target, now):
        return previous, False
    with _LOCK:
        for finished in [job_key for job_key, future in _JOBS.items() if future.done()]:
            del _JOBS[finished]
        job_key = (db, key)
        future = _JOBS.get(job_key)
        if future is None:
            if len(_JOBS) >= _MAX_ACTIVE:
                return previous, True
            future = _POOL.submit(_fill, db, key, symbol, session, target, now, entry, previous)
            _JOBS[job_key] = future
    try:
        return future.result(timeout=_WAIT_SECONDS)
    except TimeoutError:
        return previous, True


def _result(code: str, session: SessionName) -> dict[str, Any]:
    return {
        "stock_code": code, "interval": "5m", "market_session": session, "session_timezone": _ET.key,
        "status": "unavailable", "reason": "unsupported_asset", "bars": [],
    }


def load_stock_session_chart(
    db: DatabaseManager, code: str, *, session: SessionName = "regular", session_date: date | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Load a selected U.S. session. Missing date means today's New York date."""
    stamp = now or _now()
    identity = _identity(code, None)
    if identity is None or identity.market != "us" or (symbol := alpaca_volume_symbol(identity.refill_code)) is None:
        return _result(code, session)
    return _session_chart(db, symbol, session, session_date or stamp.astimezone(_ET).date(), stamp, stamp)


def load_report_session_chart(
    db: DatabaseManager, report_id: int, *, session: SessionName, now: datetime | None = None,
) -> dict[str, Any] | None:
    """Load closed bars from the report's own New York date, as known at capture."""
    record = db.get_analysis_history_by_id(report_id)
    if record is None:
        return None
    result = {**_result(record.code, session), "report_id": report_id}
    context = _mapping(record.context_snapshot)
    if record.code.upper() == "MARKET" or "market_review" in (record.report_type, context.get("report_kind")):
        return result
    if _mapping(record.raw_result).get("success") is False:
        return {**result, "reason": "report_failed"}
    phase = extract_market_phase_summary(context) or {}
    frozen = _mapping(context.get(SNAPSHOT_KEY))
    if frozen.get("stock_code") != record.code:
        frozen = {}
    identity = _identity(record.code, phase.get("market") or frozen.get("market"))
    if identity is None:
        return {**result, "reason": "invalid_report_identity"}
    result["market"] = identity.market
    if identity.market != "us" or (symbol := alpaca_volume_symbol(identity.refill_code)) is None:
        return result
    stamp = now or _now()
    observed = _aware_time(phase.get("market_local_time")) or _aware_time(frozen.get("report_at"))
    known = [value for value in (observed, _aware_time(record.created_at)) if value is not None]
    if stamp.utcoffset() is None or not known or min(known) > stamp:
        return {**result, "reason": "missing_report_time"}
    anchor = min(known).astimezone(_ET)
    prices = _session_chart(db, symbol, session, anchor.date(), anchor, stamp)
    return {**prices, "stock_code": record.code, "report_id": report_id, "report_at": anchor.isoformat()}


def _session_chart(db: DatabaseManager, symbol: str, name: SessionName, day: date, cutoff: datetime, now: datetime) -> dict[str, Any]:
    result = {**_result(symbol, name), "market": "us", "session_date": day.isoformat(), "as_of_session": day.isoformat()}
    if cutoff.utcoffset() is None or now.utcoffset() is None:
        return {**result, "reason": "missing_report_time"}
    session = extended.extended_session_for_date(day, _PHASE[name])
    if session is None:
        dates = get_trading_dates("us", day, day)
        return {**result, "reason": "non_trading_day" if dates is not None and dates.empty else "calendar_unavailable"}
    result.update(session_starts_at=session.starts_at.isoformat(), session_ends_at=session.ends_at.isoformat())
    if cutoff < session.starts_at:
        return {**result, "reason": "session_not_started"}
    through = _closed_through(session, cutoff)
    if through <= session.starts_at:
        return {**result, "reason": "no_completed_bars"}
    result["as_of_at"] = through.isoformat()
    edition, pending = _resolve(db, symbol, session, now)
    bars = [bar for bar in edition.bars if _aware_time(bar["ended_at"]) <= through] if edition else []
    settling = through > now - _SETTLE
    if not bars:
        old = now.astimezone(_ET).date() - day >= timedelta(days=_HISTORY_DAYS)
        reason = "provider_pending" if pending or settling else "history_out_of_range" if old else "no_session_bars"
        return {**result, "reason": reason}
    reason = None
    if len(bars) < (through - session.starts_at) // _STEP:
        reason = "provider_pending" if pending or settling else "missing_sessions"
    elif any(bar["volume"] is None for bar in bars):
        reason = "missing_volume"
    source, basis = _SOURCES[edition.source]
    return {
        **result, "bars": bars, "status": "partial" if reason else "available", "reason": reason,
        "source": source, "price_basis": basis, "data_mode": "provider_reconstruction",
        "provider_fetched_at": edition.fetched_at.isoformat(), "price_cache": edition.price_cache,
    }
