"""Hourly US regular-session quote snapshots for the configured watchlist."""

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
from typing import Iterator, Literal, Optional

from pydantic import BaseModel, Field

from data_provider.us_index_mapping import is_us_stock_code
from src.core import trading_calendar

try:
    import fcntl
except ImportError:  # Windows only; a single application worker owns refreshes.
    fcntl = None

logger = logging.getLogger(__name__)
_HOUR = timedelta(hours=1)
_POLL_SECONDS = 30
_MAX_WORKERS = 4
_OBSERVED_PROVIDERS = frozenset({"yfinance", "finnhub", "alphavantage", "longbridge"})
_MarketState = Literal["open", "closed", "unknown"]


class WatchlistQuote(BaseModel):
    stock_code: str
    current_price: float
    change_percent: Optional[float] = None
    fetched_at: datetime
    provider_timestamp: Optional[datetime] = None
    provider_date: Optional[date] = None
    stale: bool


class WatchlistQuotesResponse(BaseModel):
    market_state: _MarketState
    updated_at: Optional[datetime] = None
    next_refresh_at: Optional[datetime] = None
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
            return _SessionSlot("closed", next=opened_at, session_close=closes_at)
        if now < closes_at:
            current = opened_at + ((now - opened_at) // _HOUR) * _HOUR
            if current + _HOUR < closes_at:
                return _SessionSlot("open", current, current + _HOUR, session_close=closes_at)
            next_session = calendar.next_session(session)
            return _SessionSlot(
                "open", current, calendar.session_open(next_session).to_pydatetime(), session_close=closes_at,
            )

        next_session = calendar.next_session(session)
        return _SessionSlot(
            "closed", next=calendar.session_open(next_session).to_pydatetime(), session_close=closes_at,
            next_session_close=calendar.session_close(next_session).to_pydatetime(),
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


def _refresh_completed_daily_coverage() -> None:
    from src.config import get_config
    from src.services.home_attention import refresh_home_daily_coverage
    from src.storage import DatabaseManager

    config = copy(get_config())
    config.refresh_stock_list()
    refresh_home_daily_coverage(DatabaseManager.get_instance(), config.stock_list, now=datetime.now(timezone.utc))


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
        await asyncio.sleep(_POLL_SECONDS)


def read_watchlist_quotes(stock_codes: list[str]) -> WatchlistQuotesResponse:
    from src.config import get_config
    from src.services.us_session_scheduler import us_session_report_schedule

    hourly_analysis, review_delay = us_session_report_schedule(get_config())
    now = datetime.now(timezone.utc)
    state = _session_slot(now)
    snapshot = _read_snapshot(_snapshot_path())
    symbols = _us_symbols(stock_codes)
    auto_quotes_enabled = watchlist_quotes_enabled()
    quotes = []
    for code in symbols:
        raw_quote = snapshot["quotes"].get(code)
        if not isinstance(raw_quote, dict):
            continue
        try:
            quote = WatchlistQuote.model_validate(raw_quote)
        except ValueError:
            continue
        if quote.fetched_at.tzinfo is None or _finite_float(quote.current_price) is None or quote.current_price <= 0:
            continue
        if now - quote.fetched_at >= _HOUR or (state.current is not None and quote.fetched_at < state.current):
            quote.stale = True
        quotes.append(quote)
    return WatchlistQuotesResponse(
        market_state=state.market_state,
        updated_at=_as_utc(snapshot.get("updated_at")),
        next_refresh_at=state.next if auto_quotes_enabled and symbols else None,
        auto_quotes_enabled=auto_quotes_enabled,
        hourly_analysis_enabled=hourly_analysis,
        next_analysis_at=state.next if hourly_analysis and any(is_us_stock_code(code) for code in symbols) else None,
        after_close_review_delay_minutes=review_delay,
        next_review_at=state.next_review(now, review_delay),
        quotes=quotes,
    )
