"""Cached US regular and extended-session quotes for the configured watchlist."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, Literal, Optional

from pydantic import AwareDatetime, BaseModel, Field, FiniteFloat

from data_provider.us_index_mapping import is_us_stock_code
from src.core import trading_calendar

if TYPE_CHECKING:
    from src.services.watchlist_extended_quotes import ExtendedSession, ExtendedWatchlistQuote

try:
    import fcntl
except ImportError:  # Windows only; a single application worker owns refreshes.
    fcntl = None

logger = logging.getLogger(__name__)
_HOUR = timedelta(hours=1)
_POLL_SECONDS = 30
_MAX_WORKERS = 4
_EXTENDED_INTERVAL = timedelta(minutes=5)
_EXTENDED_RETRY = timedelta(minutes=30)
_EXTENDED_SETTLEMENT = timedelta(minutes=16)
_MAX_EXTENDED_SYMBOLS = 128
_EXTENDED_ALPACA_BATCH = 64
_EXTENDED_PUBLIC_BATCH = 16
_OBSERVED_PROVIDERS = frozenset({"yfinance", "finnhub", "alphavantage", "longbridge"})
_MarketState = Literal["open", "closed", "unknown"]
_ExtendedPhase = Literal["premarket", "postmarket"]
_EXTENDED_PHASES: tuple[_ExtendedPhase, ...] = ("premarket", "postmarket")


class WatchlistExtendedQuote(BaseModel):
    price: FiniteFloat = Field(gt=0, strict=True)
    change_percent: Optional[FiniteFloat] = None
    provider_timestamp: AwareDatetime
    observed_through: AwareDatetime
    session_date: date
    source: Literal["alpaca_iex", "alpaca_sip_delayed", "yfinance"]
    price_kind: Literal["trade", "bar_close"]
    fetched_at: AwareDatetime
    reference_price: Optional[FiniteFloat] = Field(None, gt=0, strict=True)
    reference_date: Optional[date] = None
    reference_source: Optional[str] = None


class WatchlistQuote(BaseModel):
    stock_code: str
    current_price: Optional[float] = Field(description="Regular-session price. Null when only an extended-session quote is available.")
    change_percent: Optional[float] = None
    fetched_at: datetime
    provider_timestamp: Optional[datetime] = None
    provider_date: Optional[date] = None
    stale: bool
    pre_market: Optional[WatchlistExtendedQuote] = None
    post_market: Optional[WatchlistExtendedQuote] = None


class WatchlistQuotesResponse(BaseModel):
    market_state: _MarketState
    next_market_phase_at: Optional[AwareDatetime] = Field(None, description="Next verified US session phase boundary, independent of quote jobs.")
    regular_session_open_at: Optional[AwareDatetime] = Field(None, description="Regular open for the current New York date when it is a US trading session.")
    regular_session_close_at: Optional[AwareDatetime] = Field(None, description="Regular close for the current New York date when it is a US trading session.")
    updated_at: Optional[datetime] = None
    next_refresh_at: Optional[datetime] = None
    session_date: Optional[date] = None
    extended_market_phase: Optional[_ExtendedPhase] = None
    next_extended_refresh_at: Optional[datetime] = None
    next_scheduled_extended_refresh_at: Optional[AwareDatetime] = Field(None, description="Next nominal extended-hours quote slot, excluding catch-up and retries.")
    auto_quotes_enabled: bool = False
    hourly_analysis_enabled: bool = False
    next_analysis_at: Optional[datetime] = Field(None, description="Next nominal US hourly analysis kickoff, excluding retries.")
    after_close_review_delay_minutes: Optional[int] = None
    next_review_at: Optional[datetime] = Field(None, description="Next nominal US market review kickoff, excluding retries.")
    quotes: list[WatchlistQuote]


@dataclass(frozen=True)
class _FetchedQuote:
    quote: WatchlistQuote
    observed_provider: Optional[str] = None


@dataclass(frozen=True)
class _SessionSlot:
    market_state: _MarketState
    current: Optional[datetime] = None
    next: Optional[datetime] = None
    session_close: Optional[datetime] = None
    next_session_close: Optional[datetime] = None
    session_open: Optional[datetime] = None

    def next_review(self, now: datetime, delay_minutes: Optional[int]) -> Optional[datetime]:
        if delay_minutes is None:
            return None
        delay = timedelta(minutes=delay_minutes)
        for close in (self.session_close, self.next_session_close):
            if close is not None:
                scheduled_at = close + delay
                if scheduled_at > now:
                    return scheduled_at
        return None


@dataclass(frozen=True)
class _ExtendedJob:
    session: ExtendedSession
    slot: datetime
    codes: tuple[str, ...]


def watchlist_quotes_enabled() -> bool:
    return os.getenv("DSA_WATCHLIST_AUTO_QUOTES_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def _session_slot(now: datetime) -> _SessionSlot:
    """Return the current exchange-open hourly slot and next scheduled refresh."""
    if not trading_calendar._XCALS_AVAILABLE:
        return _SessionSlot("unknown")
    try:
        calendar = trading_calendar.xcals.get_calendar(trading_calendar.MARKET_EXCHANGE["us"])
        local_date = trading_calendar.get_market_now("us", current_time=now).date()
        if not calendar.is_session(local_date):
            next_session = calendar.date_to_session(local_date, direction="next")
            return _SessionSlot(
                "closed", next=calendar.session_open(next_session).to_pydatetime(),
                next_session_close=calendar.session_close(next_session).to_pydatetime(),
            )

        session = calendar.date_to_session(local_date)
        opened_at = calendar.session_open(session).to_pydatetime()
        closes_at = calendar.session_close(session).to_pydatetime()
        if now < opened_at:
            return _SessionSlot("closed", next=opened_at, session_close=closes_at, session_open=opened_at)
        if now < closes_at:
            current = opened_at + ((now - opened_at) // _HOUR) * _HOUR
            if current + _HOUR < closes_at:
                return _SessionSlot("open", current, current + _HOUR, session_close=closes_at, session_open=opened_at)
            next_session = calendar.next_session(session)
            return _SessionSlot(
                "open", current, calendar.session_open(next_session).to_pydatetime(),
                session_close=closes_at, session_open=opened_at,
            )

        next_session = calendar.next_session(session)
        return _SessionSlot(
            "closed", next=calendar.session_open(next_session).to_pydatetime(), session_close=closes_at,
            next_session_close=calendar.session_close(next_session).to_pydatetime(), session_open=opened_at,
        )
    except Exception:
        # Fail closed if the exchange calendar cannot establish a session.
        return _SessionSlot("unknown")


def _us_symbols(stock_codes: list[str]) -> list[str]:
    from data_provider.base import normalize_stock_code

    symbols = []
    for raw in stock_codes:
        code = normalize_stock_code(raw).upper().removesuffix(".US")
        if re.fullmatch(r"[A-Z]{1,5}-[A-Z]", code):
            code = code.replace("-", ".")
        if trading_calendar.get_market_for_stock(code) == "us":
            symbols.append(code)
    return list(dict.fromkeys(symbols))


def _snapshot_path() -> Path:
    from src.config import get_config

    db_path = Path(get_config().database_path)
    return db_path.with_name(f"{db_path.name}.watchlist-quotes.json")


def _extended_snapshot_path() -> Path:
    regular = _snapshot_path()
    return regular.with_suffix(".extended.json")


def _read_snapshot(path: Path) -> dict:
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(snapshot, dict) and isinstance(snapshot.get("quotes"), dict):
            return snapshot
    except (OSError, ValueError):
        pass
    return {"quotes": {}}


def _save_snapshot(path: Path, snapshot: dict) -> None:
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=f".{path.name}.", encoding="utf-8", mode="w", delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            json.dump(snapshot, stream, allow_nan=False, separators=(",", ":"))
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


@contextmanager
def _refresh_lock(path: Path) -> Iterator[bool]:
    """Coalesce refreshes across overlapping Linux application processes."""
    if fcntl is None:
        yield True
        return
    with path.with_suffix(".lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            try:
                yield True
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)


def _as_utc(value: object) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _provider_success_times(snapshot: dict) -> dict[str, datetime]:
    raw = snapshot.get("provider_successes")
    if not isinstance(raw, dict):
        return {}
    return {
        name: timestamp
        for name in _OBSERVED_PROVIDERS
        if (timestamp := _as_utc(raw.get(name))) is not None
    }


def read_watchlist_provider_successes(*, since: datetime, until: datetime) -> dict[str, datetime]:
    """Read actual U.S. equity retrieval evidence without calling any provider."""
    try:
        if since.utcoffset() is None or until.utcoffset() is None:
            return {}
        start, end = since.astimezone(timezone.utc), until.astimezone(timezone.utc)
        snapshot = _read_snapshot(_snapshot_path())
        return {
            provider: fetched_at
            for provider, fetched_at in _provider_success_times(snapshot).items()
            if start <= fetched_at <= end
        }
    except (AttributeError, OSError, OverflowError, RuntimeError, TypeError, ValueError):
        return {}


def _finite_float(value: object) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _quote_date(value: object) -> Optional[date]:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _regular_stamp(provider_timestamp: Optional[datetime]) -> bool:
    if provider_timestamp is None:
        return True
    from src.services.watchlist_extended_quotes import extended_session_for_date

    observed_date = trading_calendar.get_market_now("us", current_time=provider_timestamp).date()
    window = extended_session_for_date(observed_date, "regular")
    return window is not None and window.starts_at <= provider_timestamp <= window.ends_at


def _fetch_quote(manager, stock_code: str, session_date: date) -> Optional[_FetchedQuote]:
    try:
        quote = manager.get_realtime_quote(stock_code, log_final_failure=False)
        price = _finite_float(getattr(quote, "price", None))
        if price is None or price <= 0:
            return None
        fetched_at = _as_utc(getattr(quote, "fetched_at", None))
        source = getattr(quote, "source", None)
        source = getattr(source, "value", source)
        observed_provider = None
        if (
            fetched_at is not None and isinstance(source, str) and source in _OBSERVED_PROVIDERS
            and is_us_stock_code(stock_code) and getattr(quote, "cache_hit", None) is not True
        ):
            observed_provider = source
        provider_timestamp = _as_utc(getattr(quote, "provider_timestamp", None))
        provider_date = _quote_date(getattr(quote, "quote_date", None))
        if not _regular_stamp(provider_timestamp):
            return None
        timestamp_date = (
            trading_calendar.get_market_now("us", current_time=provider_timestamp).date()
            if provider_timestamp is not None else None
        )
        result = WatchlistQuote(
            stock_code=stock_code,
            current_price=price,
            change_percent=_finite_float(getattr(quote, "change_pct", None)),
            fetched_at=fetched_at or datetime.now(timezone.utc),
            provider_timestamp=provider_timestamp,
            provider_date=provider_date,
            stale=(
                getattr(quote, "is_stale", None) is True
                or (provider_date is not None and provider_date < session_date)
                or (timestamp_date is not None and timestamp_date < session_date)
            ),
        )
        return _FetchedQuote(result, observed_provider)
    except Exception:
        # Provider errors can contain URLs and credentials. Report only aggregate results.
        return None


def _refresh_due(now: Optional[datetime] = None) -> None:
    from data_provider.base import DataFetcherManager
    from src.config import get_config

    slot = _session_slot(now if now is not None else datetime.now(timezone.utc))
    if slot.current is None:
        return

    path = _snapshot_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _refresh_lock(path) as owns_refresh:
        if not owns_refresh:
            return
        snapshot = _read_snapshot(path)
        last_slot = _as_utc(snapshot.get("last_slot"))
        if last_slot is not None and last_slot >= slot.current:
            return

        config = copy(get_config())
        config.refresh_stock_list()
        codes = _us_symbols(config.stock_list)
        previous = snapshot["quotes"]
        refresh_started = datetime.now(timezone.utc)
        provider_successes = {
            provider: timestamp
            for provider, timestamp in _provider_success_times(snapshot).items()
            if timestamp <= refresh_started
        }
        latest = {}
        updated = 0
        if codes:
            manager = DataFetcherManager()
            session_date = trading_calendar.get_market_now("us", current_time=slot.current).date()
            with ThreadPoolExecutor(max_workers=min(len(codes), _MAX_WORKERS)) as workers:
                results = workers.map(lambda code: _fetch_quote(manager, code, session_date), codes)
                for code, result in zip(codes, results):
                    if result is not None:
                        quote = result.quote
                        latest[code] = quote.model_dump(mode="json")
                        updated += 1
                        provider = result.observed_provider
                        if provider and slot.current <= quote.fetched_at <= datetime.now(timezone.utc):
                            provider_successes[provider] = max(
                                quote.fetched_at, provider_successes.get(provider, quote.fetched_at),
                            )
                    elif isinstance(previous.get(code), dict):
                        latest[code] = {**previous[code], "stale": True}

        _save_snapshot(path, {
            "last_slot": slot.current.isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat() if updated else snapshot.get("updated_at"),
            "quotes": latest,
            "provider_successes": {provider: stamp.isoformat() for provider, stamp in provider_successes.items()},
        })
        logger.info(
            "US watchlist quote refresh slot=%s requested=%d updated=%d retained=%d",
            slot.current.isoformat(), len(codes), updated, len(latest) - updated,
        )


def _extended_windows(now: datetime) -> tuple[Optional[date], tuple[ExtendedSession, ...]]:
    from src.services.watchlist_extended_quotes import display_session_date, extended_session_for_date

    day = display_session_date(now)
    if day is None:
        return None, ()
    return day, tuple(
        window for phase in _EXTENDED_PHASES
        if (window := extended_session_for_date(day, phase)) is not None
    )


def _next_premarket_start(now: datetime, state: _SessionSlot) -> Optional[datetime]:
    from src.services.watchlist_extended_quotes import extended_session_for_date

    if state.next is None:
        return None
    next_date = trading_calendar.get_market_now("us", current_time=state.next).date()
    if next_date <= trading_calendar.get_market_now("us", current_time=now).date():
        return None
    window = extended_session_for_date(next_date, "premarket")
    return window.starts_at.astimezone(timezone.utc) if window else None


def _next_phase_boundary(
    now: datetime, state: _SessionSlot, windows: tuple[ExtendedSession, ...], next_premarket: Optional[datetime],
) -> Optional[datetime]:
    if state.market_state == "unknown":
        return None
    boundaries = [state.session_open, state.session_close, next_premarket]
    boundaries.extend(boundary for window in windows for boundary in (window.starts_at, window.ends_at))
    preferred = min((boundary for boundary in boundaries if boundary is not None and boundary > now), default=None)
    if preferred is not None:
        return preferred.astimezone(timezone.utc)
    return state.next if state.market_state == "closed" else None


def _next_scheduled_extended_refresh(
    now: datetime, windows: tuple[ExtendedSession, ...],
) -> Optional[datetime]:
    slots = []
    for window in windows:
        if now < window.starts_at:
            slots.append(window.starts_at)
        elif now < window.ends_at:
            elapsed_slots = (now - window.starts_at) // _EXTENDED_INTERVAL
            slot = window.starts_at + (elapsed_slots + 1) * _EXTENDED_INTERVAL
            if slot < window.ends_at:
                slots.append(slot)
    # The background planner may finalize the ending phase at its endpoint.
    # That is different from a nominal quote slot inside the extended phase.
    next_slot = min(slots, default=None)
    return next_slot.astimezone(timezone.utc) if next_slot else None


def _extended_codes(symbols: list[str]) -> list[str]:
    return [symbol for symbol in symbols if is_us_stock_code(symbol)][:_MAX_EXTENDED_SYMBOLS]


def _load_extended_session(path: Path, day: Optional[date]) -> dict:
    snapshot = _read_snapshot(path)
    if day is not None and snapshot.get("session_date") == day.isoformat():
        if not isinstance(snapshot.get("attempts"), dict):
            snapshot["attempts"] = {}
        return snapshot
    return {"session_date": day.isoformat() if day else None, "attempts": {}, "quotes": {}}


def _extended_attempts(snapshot: dict, phase: str, slot: datetime) -> dict:
    record = snapshot["attempts"].get(phase)
    if not isinstance(record, dict) or _as_utc(record.get("slot")) != slot:
        return {}
    symbols = record.get("symbols")
    return symbols if isinstance(symbols, dict) else {}


def _extended_plan(
    snapshot: dict, windows: tuple[ExtendedSession, ...], codes: list[str], now: datetime,
) -> tuple[list[_ExtendedJob], Optional[datetime]]:
    """Plan session refresh slots and two bounded attempts for missing closed phases."""
    if not codes or not windows:
        return [], None
    from src.services.alpaca_volume_data import alpaca_volume_configured

    batch_size = _EXTENDED_ALPACA_BATCH if alpaca_volume_configured() else _EXTENDED_PUBLIC_BATCH
    jobs = []
    times = []
    for session in windows:
        if now < session.starts_at:
            times.append(session.starts_at)
            continue
        complete = now >= session.ends_at
        if complete:
            slot = session.ends_at
        else:
            slot = session.starts_at + ((now - session.starts_at) // _EXTENDED_INTERVAL) * _EXTENDED_INTERVAL
            times.append(min(slot + _EXTENDED_INTERVAL, session.ends_at))
        previous = _extended_attempts(snapshot, session.phase, slot)
        due = []
        retries = []
        for code in codes:
            attempt = previous.get(code)
            if not isinstance(attempt, dict) or (at := _as_utc(attempt.get("at"))) is None or at > now:
                due.append(code)
            elif complete and not attempt.get("resolved") and attempt.get("count") == 1:
                retry_at = at + _EXTENDED_RETRY
                if now >= retry_at:
                    retries.append(code)
                else:
                    times.append(retry_at)
        batch = due[:batch_size] or retries[:_EXTENDED_PUBLIC_BATCH]
        if batch:
            jobs.append(_ExtendedJob(session, slot, tuple(batch)))
            times.append(now + timedelta(seconds=_POLL_SECONDS))

    if not times:
        from src.services.watchlist_extended_quotes import extended_session_for_date

        local_day = trading_calendar.get_market_now("us", current_time=now).date()
        next_day = trading_calendar.get_next_trading_date("us", local_day)
        next_session = extended_session_for_date(next_day, "premarket") if next_day is not None else None
        if next_session is not None:
            times.append(next_session.starts_at)
    return jobs, min(times) if times else None


def _checked_extended_quote(
    raw: object, *, session: ExtendedSession, now: datetime,
) -> Optional[WatchlistExtendedQuote]:
    try:
        quote = WatchlistExtendedQuote.model_validate(raw)
    except ValueError:
        return None
    if not (
        quote.session_date == session.session_date
        and session.starts_at <= quote.provider_timestamp < session.ends_at
        and quote.provider_timestamp <= quote.observed_through <= min(now, session.ends_at)
        and quote.observed_through <= quote.fetched_at <= now
    ):
        return None
    duration = quote.observed_through - quote.provider_timestamp
    if (
        (quote.price_kind == "trade" and duration)
        or (quote.price_kind == "bar_close" and not timedelta(0) < duration <= _EXTENDED_INTERVAL)
    ):
        return None
    if (
        quote.reference_date != session.reference_session_date
        or quote.reference_price is None or not quote.reference_source
    ):
        quote.change_percent = None
        quote.reference_price = None
        quote.reference_date = None
        quote.reference_source = None
    else:
        change = (quote.price / quote.reference_price - 1) * 100
        quote.change_percent = change if math.isfinite(change) else None
    quote.provider_timestamp = quote.provider_timestamp.astimezone(timezone.utc)
    quote.observed_through = quote.observed_through.astimezone(timezone.utc)
    quote.fetched_at = quote.fetched_at.astimezone(timezone.utc)
    return quote


def _extended_raw(row: ExtendedWatchlistQuote, fetched_at: datetime) -> dict:
    return {
        "price": row.current_price,
        "change_percent": row.change_percent,
        "provider_timestamp": row.provider_timestamp,
        "observed_through": row.observed_through,
        "session_date": row.session_date,
        "source": row.source,
        "price_kind": row.price_kind,
        "fetched_at": fetched_at,
        "reference_price": row.reference_price,
        "reference_date": row.reference_date,
        "reference_source": row.reference_source,
    }


def _refresh_extended_due(now: Optional[datetime] = None) -> None:
    from src.config import get_config
    from src.services.watchlist_extended_quotes import fetch_extended_watchlist_quotes

    stamp = now if now is not None else datetime.now(timezone.utc)
    day, windows = _extended_windows(stamp)
    if not any(session.starts_at <= stamp for session in windows):
        return
    config = copy(get_config())
    config.refresh_stock_list()
    codes = _extended_codes(_us_symbols(config.stock_list))
    if not codes:
        return
    path = _extended_snapshot_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _refresh_lock(path) as owns_refresh:
        if not owns_refresh:
            return
        snapshot = _load_extended_session(path, day)
        jobs, _ = _extended_plan(snapshot, windows, codes, stamp)
        for job in jobs:
            session = job.session
            phase = session.phase
            attempts = _extended_attempts(snapshot, phase, job.slot)
            for code in job.codes:
                prior = attempts.get(code)
                count = prior.get("count") if isinstance(prior, dict) else None
                attempts[code] = {"at": stamp.isoformat(), "count": 2 if count == 1 else 1}
            snapshot["attempts"][phase] = {"slot": job.slot.isoformat(), "symbols": attempts}
            # Persist failed/in-flight attempts too, so a process restart
            # cannot turn closed-hour backfill into repeated upstream calls.
            _save_snapshot(path, snapshot)
            try:
                batch = fetch_extended_watchlist_quotes(job.codes, session=session, now=stamp, config=config)
            except Exception:
                logger.warning("US watchlist extended quote batch failed phase=%s", phase)
                continue

            received_at = stamp if now is not None else datetime.now(timezone.utc)
            updated = 0
            for code in job.codes:
                row = batch.get(code)
                if row is None or row.stock_code != code or row.phase != phase:
                    continue
                quote = _checked_extended_quote(_extended_raw(row, received_at), session=session, now=received_at)
                if quote is None or quote.observed_through > stamp:
                    continue
                saved = snapshot["quotes"].get(code)
                if not isinstance(saved, dict):
                    saved = {}
                previous = _checked_extended_quote(saved.get(phase), session=session, now=received_at)
                if (
                    previous is None or quote.observed_through > previous.observed_through
                    or (
                        quote.observed_through == previous.observed_through
                        and quote.change_percent is not None and previous.change_percent is None
                    )
                ):
                    saved[phase] = quote.model_dump(mode="json")
                    snapshot["quotes"][code] = saved
                    updated += 1
                attempts[code]["resolved"] = stamp >= session.ends_at + _EXTENDED_SETTLEMENT
            _save_snapshot(path, snapshot)
            logger.info(
                "US watchlist extended quote refresh phase=%s session=%s requested=%d updated=%d",
                phase, session.session_date, len(job.codes), updated,
            )


def _refresh_completed_daily_coverage() -> None:
    from src.config import get_config
    from src.services.home_attention import refresh_home_daily_coverage
    from src.services.report_hourly_chart import schedule_watchlist_hourly_archive
    from src.storage import DatabaseManager

    config = copy(get_config())
    config.refresh_stock_list()
    db, now = DatabaseManager.get_instance(), datetime.now(timezone.utc)
    try:
        refresh_home_daily_coverage(db, config.stock_list, now=now)
    finally:
        schedule_watchlist_hourly_archive(db, config.stock_list, now=now)


async def run_watchlist_quote_worker() -> None:
    """Refresh independently of the browser, without blocking the event loop."""
    loop = asyncio.get_running_loop()
    next_daily_check = loop.time()
    while True:
        if loop.time() >= next_daily_check:
            try:
                await asyncio.to_thread(_refresh_completed_daily_coverage)
            except Exception:
                logger.exception("Could not schedule US completed-session coverage")
            next_daily_check = loop.time() + 15 * 60
        try:
            await asyncio.to_thread(_refresh_due)
        except Exception:
            logger.warning("US watchlist quote refresh failed")
        try:
            await asyncio.to_thread(_refresh_extended_due)
        except Exception:
            logger.warning("US watchlist extended quote refresh failed")
        await asyncio.sleep(_POLL_SECONDS)


def _read_regular_quote(raw: object, code: str, now: datetime, state: _SessionSlot) -> Optional[WatchlistQuote]:
    try:
        quote = WatchlistQuote.model_validate(raw)
    except ValueError:
        return None
    if (
        quote.stock_code != code
        or quote.fetched_at.utcoffset() is None or quote.fetched_at > now
        or _finite_float(quote.current_price) is None or quote.current_price <= 0
        or (
            quote.provider_timestamp is not None
            and (
                quote.provider_timestamp.utcoffset() is None
                or quote.provider_timestamp > now
                or not _regular_stamp(quote.provider_timestamp)
            )
        )
    ):
        return None
    if now - quote.fetched_at >= _HOUR or (state.current is not None and quote.fetched_at < state.current):
        quote.stale = True
    return quote


def read_watchlist_quotes(stock_codes: list[str]) -> WatchlistQuotesResponse:
    from src.config import get_config
    from src.services.us_session_scheduler import us_session_report_schedule

    hourly_analysis, review_delay = us_session_report_schedule(get_config())
    now = datetime.now(timezone.utc)
    state = _session_slot(now)
    snapshot = _read_snapshot(_snapshot_path())
    session_date, extended_windows = _extended_windows(now)
    extended = _load_extended_session(_extended_snapshot_path(), session_date) if extended_windows else {"quotes": {}}
    symbols = _us_symbols(stock_codes)
    auto_quotes_enabled = watchlist_quotes_enabled()
    extended_codes = _extended_codes(symbols) if auto_quotes_enabled else []
    next_premarket = _next_premarket_start(now, state) if not any(window.ends_at > now for window in extended_windows) else None
    next_extended = next_scheduled_extended = None
    if extended_codes:
        _, next_extended = _extended_plan(extended, extended_windows, extended_codes, now)
        next_scheduled_extended = _next_scheduled_extended_refresh(now, extended_windows)
        if next_scheduled_extended is None:
            next_premarket = next_premarket or _next_premarket_start(now, state)
            next_scheduled_extended = next_premarket
    active_phase = next((
        window.phase for window in extended_windows if window.starts_at <= now < window.ends_at
    ), None)
    quotes = []
    for code in symbols:
        quote = _read_regular_quote(snapshot["quotes"].get(code), code, now, state)
        raw_extended = extended["quotes"].get(code)
        phases = {
            window.phase: _checked_extended_quote(raw_extended.get(window.phase), session=window, now=now)
            for window in extended_windows
        } if isinstance(raw_extended, dict) else {}
        available = [row for row in phases.values() if row is not None]
        if quote is None and not available:
            continue
        if quote is None:
            quote = WatchlistQuote(
                stock_code=code, current_price=None, fetched_at=max(row.fetched_at for row in available), stale=True,
            )
        quote.pre_market = phases.get("premarket")
        quote.post_market = phases.get("postmarket")
        quotes.append(quote)
    return WatchlistQuotesResponse(
        market_state=state.market_state,
        next_market_phase_at=_next_phase_boundary(now, state, extended_windows, next_premarket),
        regular_session_open_at=state.session_open,
        regular_session_close_at=state.session_close,
        updated_at=_as_utc(snapshot.get("updated_at")),
        next_refresh_at=state.next if auto_quotes_enabled and symbols else None,
        session_date=session_date,
        extended_market_phase=active_phase,
        next_extended_refresh_at=next_extended,
        next_scheduled_extended_refresh_at=next_scheduled_extended,
        auto_quotes_enabled=auto_quotes_enabled,
        hourly_analysis_enabled=hourly_analysis,
        next_analysis_at=state.next if hourly_analysis and any(is_us_stock_code(code) for code in symbols) else None,
        after_close_review_delay_minutes=review_delay,
        next_review_at=state.next_review(now, review_delay),
        quotes=quotes,
    )
