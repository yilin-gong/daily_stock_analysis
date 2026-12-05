"""Reconstruct individual U.S. trading phases from real five-minute candles."""

from __future__ import annotations

import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from threading import Lock
from typing import Any, Iterable, Literal, Sequence
from zoneinfo import ZoneInfo

from src.core.trading_calendar import get_trading_dates
from src.market_phase_summary import extract_market_phase_summary
from src.services import watchlist_extended_quotes as extended
from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.services.report_chart_price_cache import CachedChartPrices, claim_chart_prices, finish_chart_prices, read_chart_prices
from src.services.report_technical_chart import SNAPSHOT_KEY, _aware_time, _identity, _mapping, _value
from src.storage import DatabaseManager

logger = logging.getLogger(__name__)
PhaseName = Literal["pre", "regular", "post"]
SessionName = Literal["pre", "regular", "post", "all"]
_PHASE: dict[PhaseName, extended.SessionPhase] = {"pre": "premarket", "regular": "regular", "post": "postmarket"}
_ET = ZoneInfo("America/New_York")
_STEP = timedelta(minutes=5)
_SETTLE = timedelta(seconds=15)
_HISTORY_DAYS = 60
_RETRY_SECONDS = 45
_WAIT_SECONDS = 2.5
_DAY_WAIT_SECONDS = 0.8
_MAX_ACTIVE = 2
_POOL = ThreadPoolExecutor(max_workers=_MAX_ACTIVE, thread_name_prefix="us-session-chart")
_LOCK = Lock()
_FIELDS = ("open", "high", "low", "close", "volume")
_PRICE_FIELDS = _FIELDS[:4]
_SOURCES = {"yfinance": ("Yahoo Finance", "provider_adjusted"), "alpaca_sip_delayed": ("Alpaca SIP (delayed)", "unadjusted")}
_PROVIDERS: tuple[extended.ChartSource, ...] = ("yfinance", "alpaca_sip_delayed")


@dataclass(frozen=True)
class _Edition:
    bars: tuple[dict[str, Any], ...]
    source: str | None
    fetched_at: datetime
    attempted_at: datetime
    through: datetime
    price_cache: str | None = None


@dataclass(frozen=True)
class _Refill:
    session: extended.ExtendedSession
    key: str
    target: datetime
    entry: CachedChartPrices | None
    previous: _Edition | None


_Resolution = dict[extended.SessionPhase, tuple[_Edition | None, bool]]
_JOBS: dict[tuple[DatabaseManager, str, date], Future[_Resolution]] = {}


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


def _make_edition(
    series: extended.WatchlistSessionSeries | None, request: _Refill, fetched: datetime, now: datetime,
) -> _Edition:
    bars = _bars((
        (bar.starts_at, (bar.open, bar.high, bar.low, bar.close, bar.volume)) for bar in series.bars
        if bar.ends_at == bar.starts_at + _STEP
    ), request.session, request.target) if series and series.source in _SOURCES else ()
    return _Edition(bars, series.source if bars else None, fetched, now, request.target)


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


def _fill(db: DatabaseManager, symbol: str, requests: Sequence[_Refill], now: datetime) -> _Resolution:
    result: _Resolution = {}
    claimed = []
    for request in requests:
        phase = request.session.phase
        claim = claim_chart_prices(db, request.key, invalid_saved_at=request.entry.saved_at if request.entry else None)
        if claim.pending:
            result[phase] = request.previous, True
        elif claim.cached is not None:
            result[phase] = _read(claim.cached, request.key, request.session, now) or request.previous, False
        else:
            claimed.append((request, claim.token))
    if not claimed:
        return result

    try:
        sessions = [request.session for request, _ in claimed]
        if len(sessions) == 1:
            session = sessions[0]
            single = extended.fetch_watchlist_session_bars([symbol], session=session, now=now, interval_minutes=5, provider_order=_PROVIDERS)
            loaded = {session.phase: single[symbol]} if symbol in single else {}
        else:
            loaded = extended.fetch_watchlist_day_bars(symbol, sessions=sessions, now=now, provider_order=_PROVIDERS)
        fetched = _now()
    except Exception as exc:
        logger.debug("US session candles could not be retrieved (%s)", type(exc).__name__)
        for request, token in claimed:
            if token:
                finish_chart_prices(db, request.key, token, payload=None, complete=False)
            result[request.session.phase] = request.previous, False
        return result

    for request, token in claimed:
        session, target = request.session, request.target
        current = _select_edition(request.previous, _make_edition(loaded.get(session.phase), request, fetched, now), session)
        if token:
            complete = target == session.ends_at and len(current.bars) == (target - session.starts_at) // _STEP
            saved = finish_chart_prices(db, request.key, token, payload=_encode(current, request.key), complete=complete)
            if saved and current.bars and current.price_cache is None:
                current = replace(current, price_cache="saved")
        result[session.phase] = current, False
    return result


def _fill_day(db: DatabaseManager, symbol: str, requests: Sequence[_Refill], now: datetime) -> _Resolution:
    day = requests[0].session.session_date
    lease_key = sha256(f"us-session-chart-day-lease-v1:{symbol}:{day.isoformat()}".encode()).hexdigest()
    lease = claim_chart_prices(db, lease_key)
    if lease.pending:
        return {request.session.phase: (request.previous, True) for request in requests}
    try:
        return _fill(db, symbol, requests, now)
    finally:
        if lease.token:
            finish_chart_prices(db, lease_key, lease.token, payload=None, complete=False)


def _resolve(
    db: DatabaseManager, symbol: str, sessions: Sequence[extended.ExtendedSession], now: datetime, *, wait: float,
) -> _Resolution:
    result: _Resolution = {}
    requests = []
    for session in sessions:
        key = sha256(f"us-session-chart-v1:{symbol}:{session.starts_at.isoformat()}:{session.ends_at.isoformat()}".encode()).hexdigest()
        entry = read_chart_prices(db, key)
        previous = _read(entry, key, session, now)
        target = _closed_through(session, now - _SETTLE)
        if target <= session.starts_at:
            result[session.phase] = None, True
            continue
        old = now.astimezone(_ET).date() - session.session_date >= timedelta(days=_HISTORY_DAYS)
        reusable = entry and previous and entry.is_fresh() and not _needs_refresh(previous, session, target, now)
        result[session.phase] = previous, not (old or reusable)
        if not old and not reusable:
            requests.append(_Refill(session, key, target, entry, previous))
    if not requests:
        return result

    with _LOCK:
        for finished in [job_key for job_key, future in _JOBS.items() if future.done()]:
            del _JOBS[finished]
        job_key = (db, symbol, requests[0].session.session_date)
        future = _JOBS.get(job_key)
        if future is None:
            if len(_JOBS) >= _MAX_ACTIVE:
                return result
            future = _POOL.submit(_fill_day, db, symbol, requests, now)
            _JOBS[job_key] = future
    try:
        resolved = future.result(timeout=wait)
        for request in requests:
            phase = request.session.phase
            if phase in resolved:
                edition, pending = resolved[phase]
                result[phase] = edition, pending or (edition is not None and edition.through < request.target)
    except TimeoutError:
        pass
    return result


def _result(code: str, session: SessionName) -> dict[str, Any]:
    return {
        "stock_code": code, "interval": "5m", "market_session": session, "session_timezone": _ET.key,
        "status": "unavailable", "reason": "unsupported_asset", "bars": [],
    }


def load_stock_session_chart(
    db: DatabaseManager, code: str, *, session: SessionName = "regular", session_date: date | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Load U.S. prices; an undated whole-day view uses the latest exchange day."""
    stamp = now or _now()
    identity = _identity(code, None)
    if identity is None or identity.market != "us" or (symbol := alpaca_volume_symbol(identity.refill_code)) is None:
        return _result(code, session)
    default_day = extended.display_session_date(stamp) if session == "all" and session_date is None else None
    return _session_chart(db, symbol, session, session_date or default_day or stamp.astimezone(_ET).date(), stamp, stamp)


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
    names = tuple(_PHASE) if name == "all" else (name,)
    windows = {phase: extended.extended_session_for_date(day, _PHASE[phase]) for phase in names}
    if not any(windows.values()):
        dates = get_trading_dates("us", day, day)
        return {**result, "reason": "non_trading_day" if dates is not None and dates.empty else "calendar_unavailable"}

    eligible = [session for session in windows.values() if session is not None and _closed_through(session, cutoff) > session.starts_at]
    resolved = _resolve(db, symbol, eligible, now, wait=_DAY_WAIT_SECONDS if name == "all" else _WAIT_SECONDS)
    segments = {
        phase: _segment(session, cutoff, now, *resolved.get(session.phase, (None, False))) if session else
        {"status": "unavailable", "reason": "calendar_unavailable", "bars": []}
        for phase, session in windows.items()
    }
    if name != "all":
        return {**result, **segments[name]}
    return {**result, **_full_day(segments)}


def _segment(
    session: extended.ExtendedSession, cutoff: datetime, now: datetime, edition: _Edition | None, pending: bool,
) -> dict[str, Any]:
    result = {
        "session_starts_at": session.starts_at.isoformat(), "session_ends_at": session.ends_at.isoformat(),
        "status": "unavailable", "bars": [],
    }
    if cutoff < session.starts_at:
        return {**result, "reason": "session_not_started"}
    through = _closed_through(session, cutoff)
    if through <= session.starts_at:
        return {**result, "reason": "no_completed_bars"}
    result["as_of_at"] = through.isoformat()
    bars = [bar for bar in edition.bars if _aware_time(bar["ended_at"]) <= through] if edition else []
    settling = through > now - _SETTLE
    if not bars:
        old = now.astimezone(_ET).date() - session.session_date >= timedelta(days=_HISTORY_DAYS)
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


def _full_day(segments: dict[PhaseName, dict[str, Any]]) -> dict[str, Any]:
    bars_by_stamp = {}
    coverage = []
    observed = []
    for phase, segment in segments.items():
        coverage.append({"market_session": phase, **{key: value for key, value in segment.items() if key not in {"bars", "data_mode"}}})
        if segment["bars"]:
            observed.append(segment)
        for bar in segment["bars"]:
            bars_by_stamp.setdefault(bar["timestamp"], {**bar, "market_session": phase})

    bars = []
    for timestamp in sorted(bars_by_stamp):
        bar = bars_by_stamp[timestamp]
        if bars:
            prior = bars[-1]
            basis = segments[bar["market_session"]].get("price_basis")
            prior_basis = segments[prior["market_session"]].get("price_basis")
            if timestamp > prior["ended_at"] or basis != prior_basis:
                bar["session_break"] = True
        bars.append(bar)

    starts = [segment["session_starts_at"] for segment in segments.values() if "session_starts_at" in segment]
    ends = [segment["session_ends_at"] for segment in segments.values() if "session_ends_at" in segment]
    cutoffs = [segment["as_of_at"] for segment in segments.values() if "as_of_at" in segment]
    reasons = {segment.get("reason") for segment in segments.values()} - {None, "session_not_started", "no_completed_bars"}
    result = {
        "segments": coverage, "bars": bars, "session_starts_at": min(starts), "session_ends_at": max(ends),
        "as_of_at": max(cutoffs, default=None),
    }
    if not bars:
        priority = ("provider_pending", "history_out_of_range", "no_session_bars", "calendar_unavailable")
        if reason := next((reason for reason in priority if reason in reasons), None):
            return {**result, "status": "unavailable", "reason": reason}
        started = any(segment.get("reason") == "no_completed_bars" for segment in segments.values())
        return {**result, "status": "unavailable", "reason": "no_completed_bars" if started else "session_not_started"}

    reason = "provider_pending" if "provider_pending" in reasons else (
        "missing_sessions" if reasons - {"missing_volume"} else "missing_volume" if reasons else None
    )
    result.update(status="partial" if reason else "available", reason=reason, data_mode="provider_reconstruction")
    for field in ("source", "price_basis", "price_cache"):
        values = {segment.get(field) for segment in observed}
        result[field] = values.pop() if len(values) == 1 else None
    result["mixed_price_basis"] = len({segment["price_basis"] for segment in observed}) > 1
    if result.get("source"):
        result["provider_fetched_at"] = max(segment["provider_fetched_at"] for segment in observed)
    return result
