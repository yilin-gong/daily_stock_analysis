"""Completed daily candles and indicators anchored to an immutable analysis record."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from threading import Lock
from time import monotonic
from typing import Any, Mapping, Sequence

from src.core.trading_calendar import get_market_now, get_trading_dates, get_trading_session_close
from src.market_phase_summary import extract_market_phase_summary
from src.repositories.stock_repo import StockRepository
from src.services.stock_code_utils import DailyStockIdentity, resolve_daily_stock_identity
from src.storage import DatabaseManager

logger = logging.getLogger(__name__)

SNAPSHOT_KEY = "technical_chart_snapshot"
MIN_VISIBLE_BARS = 20
MAX_VISIBLE_BARS = 120
DEFAULT_VISIBLE_BARS = 60
_WARMUP_BARS = 118
_MAX_STORED_BARS = MAX_VISIBLE_BARS + _WARMUP_BARS
_FETCH_TIMEOUT_SECONDS = 4.5
_FETCH_CACHE_SECONDS = 900
_FAILED_FETCH_COOLDOWN_SECONDS = 5
_MAX_ACTIVE_DOWNLOADS = 2
_MAX_CACHED_WINDOWS = 24
_FETCH_POOL = ThreadPoolExecutor(max_workers=_MAX_ACTIVE_DOWNLOADS, thread_name_prefix="report-chart")
_FETCH_LOCK = Lock()

_SUPERTREND = {
    "length": 10, "factor": 2.5, "neighbors": 3, "data_points": 10,
    "price_length": 20, "prediction_length": 100, "moving_average": "WMA",
}
_FIELDS = ("date", "open", "high", "low", "close", "volume")


@dataclass(frozen=True)
class _Anchor:
    report_at: datetime
    session: date
    sessions: tuple[date, ...]


@dataclass(frozen=True)
class _Window:
    bars: list[dict[str, Any]]
    source: str | None
    price_basis: str
    data_mode: str


_FETCHES: dict[tuple[str, str, date, date], tuple[float, Future[_Window | None]]] = {}


def _aware_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
        return parsed if isinstance(parsed, datetime) and parsed.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _identity(code: str, market: str | None) -> DailyStockIdentity | None:
    # Explicit index records must never share a bare six-digit stock bucket.
    from src.services.stock_list_parser import ParseStatus, parse_analysis_target

    target = parse_analysis_target(code)
    if target.asset_type == ParseStatus.INDEX:
        canonical = target.canonical_id
        if not canonical or (market and market != "cn"):
            return None
        return DailyStockIdentity(canonical, "cn", canonical, (canonical,))
    identity = resolve_daily_stock_identity(code, market_hint=market)
    if identity is None or (market and identity.market != market):
        return None
    return identity


def _anchor(market: str, report_at: datetime, recorded_session: date | None) -> _Anchor | None:
    local_time = get_market_now(market, current_time=report_at)
    nearby = get_trading_dates(market, local_time.date() - timedelta(days=18), local_time.date())
    if nearby is None:
        return None
    for label in reversed(nearby):
        session = label.date()
        close_at = get_trading_session_close(market, session)
        if close_at is None:
            return None
        if close_at <= report_at:
            break
    else:
        return None
    if recorded_session is not None and recorded_session < session:
        if get_trading_session_close(market, recorded_session) is None:
            return None
        session = recorded_session
    expected = get_trading_dates(market, session - timedelta(days=450), session)
    if expected is None or len(expected) == 0 or expected[-1].date() != session:
        return None
    sessions = tuple(day.date() for day in expected[-_MAX_STORED_BARS:])
    return _Anchor(report_at, session, sessions)


def _value(raw: Any, *, allow_zero: bool = False) -> float | None:
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if isfinite(value) and (value >= 0 if allow_zero else value > 0) else None


def _candle(raw: Mapping[str, Any], allowed: set[date]) -> dict[str, Any] | None:
    day = _day(raw.get("date"))
    if day not in allowed:
        return None
    opening, high, low, close = (_value(raw.get(key)) for key in _FIELDS[1:5])
    if None in (opening, high, low, close) or not (low <= min(opening, close) <= max(opening, close) <= high):
        return None
    return {
        "date": day.isoformat(), "open": opening, "high": high, "low": low, "close": close,
        "volume": _value(raw.get("volume"), allow_zero=True),
    }


def _ordered_candles(rows: Sequence[Mapping[str, Any]], sessions: Sequence[date]) -> list[dict[str, Any]]:
    allowed = set(sessions)
    by_date: dict[str, dict[str, Any]] = {}
    conflicted: set[str] = set()
    for raw in rows:
        bar = _candle(raw, allowed)
        if bar is not None:
            day = bar["date"]
            if day in by_date and by_date[day] != bar:
                conflicted.add(day)
            by_date[day] = bar
    return [by_date[day] for day in sorted(by_date) if day not in conflicted]


def _coverage(window: _Window | None, anchor: _Anchor, *, with_volume: bool = False) -> tuple[int, int]:
    available = {
        bar["date"] for bar in window.bars if not with_volume or bar["volume"] is not None
    } if window else set()
    contiguous = 0
    for session in reversed(anchor.sessions):
        if session.isoformat() not in available:
            break
        contiguous += 1
    return contiguous, len(available)


def _window_quality(window: _Window | None, anchor: _Anchor, limit: int) -> tuple[int, int, int]:
    contiguous, total = _coverage(window, anchor)
    volume_span, _ = _coverage(window, anchor, with_volume=True)
    return min(contiguous, limit), volume_span, total


def _local_basis(source: str | None) -> str:
    return "provider_adjusted" if source in {
        "YfinanceFetcher", "yfinance", "Yahoo Finance", "AkshareFetcher", "EfinanceFetcher",
    } else "unknown"


def _usable_revision(updated_at: Any, saved_at: Any) -> bool:
    if not isinstance(updated_at, datetime) or not isinstance(saved_at, datetime):
        return False
    # Both legacy SQLite fields were written using the same database-local
    # convention. Do not infer a timezone when the conventions differ.
    if (updated_at.utcoffset() is None) != (saved_at.utcoffset() is None):
        return False
    return updated_at <= saved_at


def _was_complete_when_stored(market: str, day: date, updated_at: Any) -> bool:
    if not isinstance(updated_at, datetime):
        return False
    # StockDaily writes naive deployment-local wall time. Convert with the
    # deployment's system time zone, just as for other local DB timestamps.
    observed = updated_at.astimezone(timezone.utc)
    if (observed.date() - day).days >= 2:
        return True
    closed = get_trading_session_close(market, day)
    return closed is not None and observed >= closed


def _local_window(
    db: DatabaseManager, identity: DailyStockIdentity, anchor: _Anchor, *, legacy_saved_at: datetime | None = None,
) -> _Window | None:
    stock_repo = StockRepository(db)
    allowed = set(anchor.sessions)
    best: _Window | None = None
    for code in identity.code_candidates:
        groups: dict[tuple[str | None, datetime | None], list[dict[str, Any]]] = defaultdict(list)
        rows = stock_repo.get_daily_on_dates(code=code, dates=anchor.sessions)
        for row in rows.values():
            revision = getattr(row, "updated_at", None)
            if legacy_saved_at is not None and not _usable_revision(revision, legacy_saved_at):
                continue
            source = getattr(row, "data_source", None)
            source = source if isinstance(source, str) and source.strip() else None
            bar = _candle({key: getattr(row, key, None) for key in _FIELDS}, allowed)
            if bar is not None and _was_complete_when_stored(identity.market, row.date, revision):
                # Dividend/split-adjusted batches may be rescaled on refresh.
                # A single retrieval revision avoids stitching those bases.
                edition = revision if _local_basis(source) == "provider_adjusted" else None
                groups[(source, edition)].append(bar)
        for (source, _), bars in groups.items():
            bars.sort(key=lambda item: item["date"])
            window = _Window(bars, source, _local_basis(source), "local_reconstruction")
            if _window_quality(window, anchor, DEFAULT_VISIBLE_BARS) > _window_quality(best, anchor, DEFAULT_VISIBLE_BARS):
                best = window
    return best


def capture_report_technical_chart(
    *, stock_code: str, market_phase_summary: Any, db_manager: DatabaseManager,
) -> dict[str, Any] | None:
    """Capture compact local bars during generation without adding a provider call."""
    if not isinstance(market_phase_summary, Mapping):
        return None
    source_market = market_phase_summary.get("market")
    report_at = _aware_time(market_phase_summary.get("market_local_time"))
    identity = _identity(stock_code, source_market)
    if identity is None or report_at is None:
        return None
    anchor = _anchor(identity.market, report_at, _day(market_phase_summary.get("effective_daily_bar_date")))
    if anchor is None:
        return None
    window = _local_window(db_manager, identity, anchor)
    if window is None:
        return None
    return {
        "version": 1, "stock_code": stock_code, "market": identity.market, "report_at": report_at.isoformat(),
        "as_of_session": anchor.session.isoformat(), "source": window.source, "price_basis": window.price_basis,
        "bars": [[bar[key] for key in _FIELDS] for bar in window.bars],
    }


def _frozen_window(
    snapshot: Any, code: str, identity: DailyStockIdentity, anchor: _Anchor,
) -> _Window | None:
    if (
        not isinstance(snapshot, Mapping) or snapshot.get("version") != 1
        or snapshot.get("stock_code") != code or snapshot.get("market") != identity.market
        or _aware_time(snapshot.get("report_at")) != anchor.report_at
        or _day(snapshot.get("as_of_session")) != anchor.session
        or not isinstance(snapshot.get("bars"), list)
    ):
        return None
    raws = [dict(zip(_FIELDS, row)) for row in snapshot["bars"][:_MAX_STORED_BARS] if (
        isinstance(row, (list, tuple)) and len(row) == len(_FIELDS)
    )]
    bars = _ordered_candles(raws, anchor.sessions)
    if not bars:
        return None
    source = snapshot.get("source")
    basis = snapshot.get("price_basis")
    return _Window(
        bars, source if isinstance(source, str) else None,
        basis if basis in ("unadjusted", "provider_adjusted", "unknown") else "unknown", "report_snapshot",
    )


async def _alpaca_rows(symbol: str, anchor: _Anchor) -> list[dict[str, Any]]:
    import httpx

    from src.services.alpaca_volume_data import _credentials, _read_page

    key, secret = _credentials()
    if not key or not secret:
        return []
    # Split-adjustment keeps the entire indicator lookback in one price/share
    # basis. The API labels this as a retrospective reconstruction.
    params = {
        "timeframe": "1Day", "feed": "sip", "adjustment": "split", "currency": "USD",
        "asof": anchor.session.isoformat(), "start": anchor.sessions[0].isoformat(),
        "end": get_trading_session_close("us", anchor.session).astimezone(timezone.utc).isoformat(),
        "limit": str(_MAX_STORED_BARS + 5),
    }
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret, "Accept-Encoding": "identity"}
    async with asyncio.timeout(2.5), httpx.AsyncClient(headers=headers, timeout=2, follow_redirects=False) as client:
        response = await _read_page(client, f"https://data.alpaca.markets/v2/stocks/{symbol}/bars", params)
    bars = response.get("bars")
    if response.get("next_page_token") or not isinstance(bars, list):
        return []
    rows = []
    for bar in bars:
        if isinstance(bar, Mapping) and (timestamp := _aware_time(bar.get("t"))):
            rows.append({
                "date": get_market_now("us", current_time=timestamp).date(), "open": bar.get("o"),
                "high": bar.get("h"), "low": bar.get("l"), "close": bar.get("c"), "volume": bar.get("v"),
            })
    return rows


def _yahoo_symbol(identity: DailyStockIdentity) -> str | None:
    from data_provider.yfinance_fetcher import YfinanceFetcher

    symbol = identity.refill_code
    if not symbol:
        return None
    if identity.market == "cn" and identity.normalized_code.lower().startswith(("sh", "sz", "csi")):
        prefix = identity.normalized_code[:2].lower()
        if prefix not in ("sh", "sz"):
            return None
        return f"{identity.normalized_code[2:]}.{'SS' if prefix == 'sh' else 'SZ'}"
    converted = YfinanceFetcher()._convert_stock_code(symbol)
    return converted.replace(".", "-") if identity.market == "us" and "." in converted else converted


def _download_window(identity: DailyStockIdentity, anchor: _Anchor) -> _Window | None:
    from src.services.alpaca_volume_data import alpaca_volume_symbol

    alpaca: _Window | None = None
    if identity.market == "us" and (symbol := alpaca_volume_symbol(identity.refill_code)):
        try:
            rows = asyncio.run(_alpaca_rows(symbol, anchor))
            bars = _ordered_candles(rows, anchor.sessions)
            if bars:
                alpaca = _Window(bars, "Alpaca SIP", "provider_adjusted", "provider_reconstruction")
                if _coverage(alpaca, anchor, with_volume=True)[0] == len(anchor.sessions):
                    return alpaca
        except Exception as exc:
            logger.debug("Alpaca report chart unavailable (%s)", type(exc).__name__)
    try:
        import yfinance as yf

        if (symbol := _yahoo_symbol(identity)) is None:
            return alpaca
        frame = yf.Ticker(symbol).history(
            start=anchor.sessions[0].isoformat(), end=(anchor.session + timedelta(days=1)).isoformat(),
            interval="1d", auto_adjust=True, actions=False, timeout=3,
        )
        rows = [
            {"date": stamp, "open": row.get("Open"), "high": row.get("High"), "low": row.get("Low"),
             "close": row.get("Close"), "volume": row.get("Volume")}
            for stamp, row in frame.iterrows()
        ]
        bars = _ordered_candles(rows, anchor.sessions)
        yahoo = _Window(bars, "Yahoo Finance", "provider_adjusted", "provider_reconstruction") if bars else None
        return yahoo if (
            _window_quality(yahoo, anchor, DEFAULT_VISIBLE_BARS)
            > _window_quality(alpaca, anchor, DEFAULT_VISIBLE_BARS)
        ) else alpaca
    except Exception as exc:
        logger.debug("Yahoo report chart unavailable (%s)", type(exc).__name__)
        return alpaca


def _provider_window(identity: DailyStockIdentity, anchor: _Anchor) -> tuple[_Window | None, bool]:
    cache_key = (identity.market, identity.normalized_code, anchor.sessions[0], anchor.session)
    now = monotonic()
    started = False
    with _FETCH_LOCK:
        for key, (expires, job) in list(_FETCHES.items()):
            if job.done() and expires < now:
                del _FETCHES[key]
        if cache_key not in _FETCHES:
            if sum(not job.done() for _, job in _FETCHES.values()) >= _MAX_ACTIVE_DOWNLOADS:
                return None, True
            if len(_FETCHES) == _MAX_CACHED_WINDOWS:
                del _FETCHES[next(key for key, (_, job) in _FETCHES.items() if job.done())]
            _FETCHES[cache_key] = now + _FETCH_CACHE_SECONDS, _FETCH_POOL.submit(_download_window, identity, anchor)
            started = True
        _, future = _FETCHES[cache_key]
    if started:
        future.add_done_callback(lambda done: _expire_failed_fetch(cache_key, done))
    try:
        return future.result(timeout=_FETCH_TIMEOUT_SECONDS), False
    except TimeoutError:
        return None, not future.done()
    except Exception as exc:
        logger.debug("Report chart provider task failed (%s)", type(exc).__name__)
        return None, False


def _expire_failed_fetch(
    cache_key: tuple[str, str, date, date], job: Future[_Window | None],
) -> None:
    try:
        if job.result() is not None:
            return
    except Exception:
        pass
    with _FETCH_LOCK:
        current = _FETCHES.get(cache_key)
        if current is not None and current[1] is job:
            _FETCHES[cache_key] = (
                min(current[0], monotonic() + _FAILED_FETCH_COOLDOWN_SECONDS), job,
            )


def _indicators(bars: list[dict[str, Any]], sessions: tuple[date, ...], limit: int) -> dict[str, Any]:
    from src.services.report_momentum_indicators import build_momentum_indicators
    from src.services.volume_supertrend import calculate_volume_supertrend

    points = calculate_volume_supertrend(bars, expected_dates=sessions, **_SUPERTREND)
    momentum = build_momentum_indicators(bars, expected_dates=sessions)
    return {
        "bars": [{**bar, **point} for bar, point in zip(bars[-limit:], points[-limit:])],
        "momentum_indicators": {**momentum, "points": momentum["points"][-limit:]},
    }


def load_report_technical_chart(
    db_manager: DatabaseManager, report_id: int, *, limit: int = DEFAULT_VISIBLE_BARS,
) -> dict[str, Any] | None:
    """Read exactly one report and reconstruct only its eligible window when needed."""
    record = db_manager.get_analysis_history_by_id(report_id)
    if record is None:
        return None
    code = record.code
    result = {
        "report_id": report_id, "stock_code": code, "market": None, "report_at": None, "as_of_session": None,
        "status": "unavailable", "reason": "unsupported_asset", "source": None, "price_basis": None,
        "data_mode": None, "bars": [], "indicators": {"supertrend": _SUPERTREND}, "momentum_indicators": None,
    }
    if record.report_type == "market_review" or code.upper() == "MARKET":
        return result

    context = _mapping(record.context_snapshot)
    if _mapping(record.raw_result).get("success") is False:
        return {**result, "reason": "report_failed"}
    if context.get("report_kind") == "market_review":
        return result
    summary = extract_market_phase_summary(context) or {}
    frozen = context.get(SNAPSHOT_KEY)
    frozen_identity = frozen if isinstance(frozen, Mapping) and frozen.get("stock_code") == code else {}
    identity = _identity(code, summary.get("market") or frozen_identity.get("market"))
    if identity is None:
        return {**result, "reason": "invalid_report_identity"}
    result["market"] = identity.market
    report_at = (
        _aware_time(summary.get("market_local_time")) or _aware_time(frozen_identity.get("report_at"))
        or _aware_time(record.created_at)
    )
    if report_at is None or report_at > datetime.now(timezone.utc):
        return {**result, "reason": "missing_report_time"}
    result["report_at"] = report_at.isoformat()
    anchor = _anchor(
        identity.market, report_at,
        _day(summary.get("effective_daily_bar_date")) or _day(frozen_identity.get("as_of_session")),
    )
    if anchor is None:
        return {**result, "reason": "calendar_unavailable"}
    result["as_of_session"] = anchor.session.isoformat()

    window = _frozen_window(frozen, code, identity, anchor)
    if window is None and isinstance(record.created_at, datetime):
        window = _local_window(db_manager, identity, anchor, legacy_saved_at=record.created_at)
    pending = False
    if _coverage(window, anchor, with_volume=True)[0] < limit + _WARMUP_BARS:
        provider, pending = _provider_window(identity, anchor)
        if _window_quality(provider, anchor, limit) > _window_quality(window, anchor, limit):
            window = provider
    if window is None:
        return {**result, "reason": "provider_pending" if pending else "no_daily_bars"}

    coverage, candles = _coverage(window, anchor)
    computed = _indicators(window.bars, anchor.sessions, limit)
    warm = bool(computed["bars"]) and computed["bars"][-1].get("ai_score") is not None
    if coverage < min(limit, candles):
        reason = "missing_sessions"
    elif candles < limit:
        reason = "insufficient_history"
    elif not warm:
        reason = "indicator_warmup"
    else:
        reason = None
    return {
        **result, **computed, "status": "available" if reason is None else "partial",
        "reason": "provider_pending" if pending and reason else reason,
        "source": window.source, "price_basis": window.price_basis, "data_mode": window.data_mode,
    }


def _mapping(raw: Any) -> Mapping[str, Any]:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, Mapping) else {}
