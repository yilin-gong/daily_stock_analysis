"""Batch upcoming U.S. earnings dates from Yahoo through the yfinance client."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from time import monotonic, time
from typing import Literal, TypedDict
from zoneinfo import ZoneInfo

from typing_extensions import NotRequired

from data_provider.us_index_mapping import is_us_stock_code


logger = logging.getLogger(__name__)
_MARKET_TZ = ZoneInfo("America/New_York")
_QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/quote"
_QUOTE_FIELDS = (
    "symbol,quoteType,earningsTimestamp,earningsTimestampStart,earningsTimestampEnd,"
    "isEarningsDateEstimate,shortName,longName,currency"
)
_MAX_SYMBOLS_PER_BATCH = 64
_MAX_CACHED_SYMBOLS = 384
_MAX_WAIT_SECONDS = 3
_MIN_BATCH_INTERVAL_SECONDS = 1
_SUCCESS_TTL_SECONDS = 4 * 60 * 60
_MISSING_TTL_SECONDS = 15 * 60
_FAILED_TTL_SECONDS = 60
_HORIZON_DAYS = 95
_CURRENCY = re.compile(r"[A-Z]{3}")
_NON_EARNINGS_QUOTE_TYPES = {"ETF", "MUTUALFUND", "INDEX", "CRYPTOCURRENCY", "CURRENCY", "FUTURE", "OPTION", "BOND"}
_LOCK = Lock()
_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="us-public-earnings")


class PublicEarningsEvent(TypedDict):
    symbol: str
    report_date: str
    report_date_end: str | None
    estimate: float | None
    name: str | None
    currency: str | None
    source: Literal["yfinance"]
    time_of_day: Literal["unknown"]
    date_certainty: Literal["confirmed", "estimated"]
    stale: NotRequired[bool]


class PublicEarningsResult(TypedDict):
    events: list[PublicEarningsEvent]
    unresolved_codes: list[str]
    pending_codes: list[str]
    checked_at: str | None
    non_earnings_codes: NotRequired[list[str]]
    failed_codes: NotRequired[list[str]]


@dataclass(frozen=True)
class _QuoteDates:
    report_date: date | None
    start_date: date | None
    end_date: date | None
    name: str | None
    currency: str | None
    non_earnings_instrument: bool = False
    date_estimate: bool | None = None


@dataclass(frozen=True)
class _CacheEntry:
    expires: float
    checked_at: datetime | None
    dates: _QuoteDates | None
    stale: bool = False


_CACHE: dict[str, _CacheEntry] = {}
_JOB: Future[None] | None = None
_NEXT_BATCH_AT = 0.0


def _canonical(code: str) -> str:
    return code.strip().upper().removesuffix(".US").replace("-", ".").replace("_", ".")


def _quote_date(value: object) -> date | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not value > 0:
        return None
    try:
        timestamp = datetime.fromtimestamp(value, tz=timezone.utc)
        return timestamp.astimezone(_MARKET_TZ).date()
    except (ValueError, OverflowError, OSError):
        return None


def _parse_quotes(payload: object, requested: tuple[str, ...]) -> dict[str, _QuoteDates]:
    envelope = payload.get("quoteResponse") if isinstance(payload, dict) else None
    if not isinstance(envelope, dict) or envelope.get("error") or not isinstance(envelope.get("result"), list):
        raise ValueError("Yahoo quote response unavailable")

    expected = {code.replace(".", "-"): code for code in requested}
    quotes = {}
    for row in envelope["result"]:
        if not isinstance(row, dict):
            continue
        symbol = row.get("symbol")
        code = expected.get(symbol) if isinstance(symbol, str) else None
        if code is None or code in quotes:
            continue
        name = row.get("shortName") or row.get("longName")
        currency = row.get("currency")
        quote_type = row.get("quoteType")
        quotes[code] = _QuoteDates(
            report_date=_quote_date(row.get("earningsTimestamp")),
            start_date=_quote_date(row.get("earningsTimestampStart")),
            end_date=_quote_date(row.get("earningsTimestampEnd")),
            name=name.strip() if isinstance(name, str) and name.strip() and name.isprintable() and len(name) <= 200 else None,
            currency=currency if isinstance(currency, str) and _CURRENCY.fullmatch(currency) else None,
            non_earnings_instrument=(
                isinstance(quote_type, str) and quote_type.upper() in _NON_EARNINGS_QUOTE_TYPES
            ),
            date_estimate=row.get("isEarningsDateEstimate") if type(row.get("isEarningsDateEstimate")) is bool else None,
        )
    return quotes


def _fetch_quotes(stock_codes: tuple[str, ...]) -> dict[str, _QuoteDates]:
    from yfinance.data import YfData

    payload = YfData().get_raw_json(
        _QUOTE_URL,
        params={"symbols": ",".join(code.replace(".", "-") for code in stock_codes), "fields": _QUOTE_FIELDS},
        timeout=3,
    )
    return _parse_quotes(payload, stock_codes)


def _refresh_cache(stock_codes: tuple[str, ...]) -> None:
    checked_at = None
    try:
        quotes = _fetch_quotes(stock_codes)
        checked_at = datetime.now(timezone.utc)
    except Exception as error:
        logger.info("Public U.S. earnings lookup unavailable (%s)", type(error).__name__)
        quotes = {}

    tick = monotonic()
    with _LOCK:
        for code in stock_codes:
            dates = quotes.get(code)
            if checked_at is None:
                lifetime = _FAILED_TTL_SECONDS
            elif dates and (dates.non_earnings_instrument or any((dates.report_date, dates.start_date, dates.end_date))):
                lifetime = _SUCCESS_TTL_SECONDS
            else:
                lifetime = _MISSING_TTL_SECONDS
            _CACHE.pop(code, None)
            if len(_CACHE) >= _MAX_CACHED_SYMBOLS:
                _CACHE.pop(next(iter(_CACHE)))
            _CACHE[code] = _CacheEntry(tick + lifetime, checked_at, dates)


def _event_for_symbol(symbol: str, dates: _QuoteDates, today: date) -> PublicEarningsEvent | None:
    last_day = today + timedelta(days=_HORIZON_DAYS)
    if dates.non_earnings_instrument:
        return None
    # A provider's window remains a window when today's date falls inside it.
    # The first date is preserved and the reported endpoint never becomes an
    # independent exact date just because the beginning has passed.
    if dates.start_date and dates.end_date and dates.start_date <= today <= dates.end_date <= last_day:
        first = dates.start_date
    else:
        candidates = [value for value in (dates.report_date, dates.start_date) if value and today <= value <= last_day]
        if not candidates:
            return None
        first = min(candidates)
    end = dates.end_date if dates.start_date == first and dates.end_date is not None and first < dates.end_date <= last_day else None
    return {
        "symbol": symbol,
        "report_date": first.isoformat(),
        "report_date_end": end.isoformat() if end else None,
        "estimate": None,
        "name": dates.name,
        "currency": dates.currency,
        "source": "yfinance",
        "time_of_day": "unknown",
        "date_certainty": "confirmed" if end is None and first == dates.report_date and dates.date_estimate is False else "estimated",
    }


def get_public_us_earnings(
    stock_codes: list[str], *, now: datetime | None = None, cache_path: Path | None = None,
    wait_seconds: float = _MAX_WAIT_SECONDS,
) -> PublicEarningsResult:
    """Return upcoming dates, unresolved symbols, and pending public checks."""
    global _JOB, _NEXT_BATCH_AT

    symbols = tuple(dict.fromkeys(
        symbol for code in stock_codes
        if isinstance(code, str) and is_us_stock_code(symbol := _canonical(code))
    ))
    if not symbols:
        return {"events": [], "unresolved_codes": [], "pending_codes": [], "checked_at": None}

    market_now = now or datetime.now(_MARKET_TZ)
    if market_now.tzinfo is None:
        market_now = market_now.replace(tzinfo=_MARKET_TZ)
    today = market_now.astimezone(_MARKET_TZ).date()
    if cache_path is not None:
        observed = _cached_public_observations(cache_path, symbols)
        missing = tuple(symbol for symbol in symbols if symbol not in observed or observed[symbol].expires <= time())
        if missing and wait_seconds > 0:
            if _refill_public(cache_path, missing[:_MAX_SYMBOLS_PER_BATCH]):
                observed = _cached_public_observations(cache_path, symbols)
        pending = {symbol for symbol in symbols if symbol not in observed or observed[symbol].expires <= time()}
        return _as_result(symbols, observed, today, pending=pending)

    tick = monotonic()
    with _LOCK:
        missing = tuple(code for code in symbols if code not in _CACHE or _CACHE[code].expires <= tick)
        future = None
        if missing:
            if _JOB is not None and not _JOB.done():
                future = _JOB
            elif tick >= _NEXT_BATCH_AT:
                _NEXT_BATCH_AT = tick + _MIN_BATCH_INTERVAL_SECONDS
                future = _JOB = _WORKER.submit(_refresh_cache, missing[:_MAX_SYMBOLS_PER_BATCH])
    if future is not None:
        try:
            future.result(timeout=min(_MAX_WAIT_SECONDS, wait_seconds))
        except TimeoutError:
            pass

    tick = monotonic()
    with _LOCK:
        entries = {code: entry for code in symbols if (entry := _CACHE.get(code)) and entry.expires > tick}

    return _as_result(symbols, entries, today)


def _as_result(
    symbols: tuple[str, ...], entries: dict[str, _CacheEntry], today: date, *, pending: set[str] | None = None,
) -> PublicEarningsResult:
    events, unresolved, non_earnings, failed = [], [], [], []
    for code in symbols:
        entry = entries.get(code)
        dates = entry.dates if entry is not None else None
        event = _event_for_symbol(code, dates, today) if dates is not None else None
        if event is not None:
            if entry.stale:
                event["stale"] = True
            events.append(event)
        elif dates is not None and dates.non_earnings_instrument:
            non_earnings.append(code)
        else:
            unresolved.append(code)
            if entry is not None and entry.checked_at is None:
                failed.append(code)
    observed_at = [entry.checked_at for entry in entries.values() if entry.checked_at is not None]
    return {
        "events": sorted(events, key=lambda event: (event["report_date"], event["symbol"])),
        "unresolved_codes": unresolved,
        "pending_codes": [code for code in symbols if (code in pending if pending is not None else code not in entries)],
        "checked_at": max(observed_at).isoformat() if observed_at else None,
        "non_earnings_codes": non_earnings,
        "failed_codes": failed,
    }


@contextmanager
def _write_earnings_cache(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=0.3)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS earnings_observation ("
            "key TEXT PRIMARY KEY, expires REAL NOT NULL, payload TEXT)"
        )
        yield connection


def read_earnings_observations(path: Path, keys: list[str], *, stale_for: float = 0) -> dict[str, tuple[float, dict]]:
    if not keys or not path.is_file():
        return {}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as connection:
            rows = connection.execute(
                f"SELECT key, expires, payload FROM earnings_observation WHERE key IN ({','.join('?' for _ in keys)}) "
                "AND expires > ? AND payload IS NOT NULL",
                (*keys, time() - stale_for),
            ).fetchall()
        return {key: (expires, json.loads(payload)) for key, expires, payload in rows}
    except (OSError, sqlite3.Error, ValueError):
        return {}


def claim_earnings_refresh(path: Path, key: str, seconds: float) -> float | None:
    now = time()
    expires = now + seconds
    try:
        with _write_earnings_cache(path) as connection:
            claim = connection.execute(
                "INSERT INTO earnings_observation(key, expires) VALUES(?, ?) ON CONFLICT(key) "
                "DO UPDATE SET expires=excluded.expires, payload=NULL WHERE earnings_observation.expires <= ?",
                (key, expires, now),
            )
            return expires if claim.rowcount == 1 else None
    except (OSError, sqlite3.Error):
        return None


def write_earnings_observations(
    path: Path, rows: dict[str, tuple[float, dict]], *, release: tuple[str, float] | None = None,
) -> bool:
    try:
        with _write_earnings_cache(path) as connection:
            if release is not None and connection.execute(
                "SELECT 1 FROM earnings_observation WHERE key = ? AND expires = ?", release,
            ).fetchone() is None:
                return False
            connection.executemany(
                "INSERT INTO earnings_observation(key, expires, payload) VALUES(?, ?, ?) ON CONFLICT(key) "
                "DO UPDATE SET expires=excluded.expires, payload=excluded.payload",
                ((key, expires, json.dumps(payload, default=str)) for key, (expires, payload) in rows.items()),
            )
            if release is not None:
                connection.execute("DELETE FROM earnings_observation WHERE key = ? AND expires = ?", release)
            connection.execute("DELETE FROM earnings_observation WHERE expires < ?", (time() - 14 * 86400,))
        return True
    except (OSError, sqlite3.Error, ValueError):
        return False


def _cached_public_observations(path: Path, symbols: tuple[str, ...]) -> dict[str, _CacheEntry]:
    rows = read_earnings_observations(path, [f"yahoo:{symbol}" for symbol in symbols], stale_for=2 * 86400)
    result = {}
    now = time()
    for key, (expires, payload) in rows.items():
        try:
            checked = datetime.fromisoformat(payload["checked_at"]) if payload["checked_at"] else None
            raw_dates = payload["dates"]
            dates = None
            if raw_dates is not None:
                for field in ("report_date", "start_date", "end_date"):
                    raw_dates[field] = date.fromisoformat(raw_dates[field]) if raw_dates[field] is not None else None
                dates = _QuoteDates(**raw_dates)
            if expires <= now and dates is None:
                continue
            stale = payload.get("stale") is True or expires <= now
            if dates is not None and stale and checked and now - checked.timestamp() > 3 * 86400:
                continue
            result[key.removeprefix("yahoo:")] = _CacheEntry(expires, checked, dates, stale)
        except (KeyError, ValueError, TypeError):
            continue
    return result


def _refill_public(path: Path, symbols: tuple[str, ...]) -> bool:
    lease_key = "lease:yahoo"
    lease = claim_earnings_refresh(path, lease_key, 20)
    if lease is None:
        return False
    cached = _cached_public_observations(path, symbols)
    missing = tuple(symbol for symbol in symbols if symbol not in cached or cached[symbol].expires <= time())
    checked = None
    quotes = {}
    try:
        if missing:
            quotes = _fetch_quotes(missing)
            checked = datetime.now(timezone.utc)
    except Exception as error:
        logger.info("Public U.S. earnings lookup unavailable (%s)", type(error).__name__)
    tick = time()
    rows = {}
    for symbol in missing:
        dates = quotes.get(symbol)
        saved = cached.get(symbol)
        observation_time = checked
        stale = False
        if checked is None:
            lifetime = _FAILED_TTL_SECONDS
            if saved is not None and saved.dates is not None:
                dates = saved.dates
                observation_time = saved.checked_at
                stale = True
        elif dates and (dates.non_earnings_instrument or any((dates.report_date, dates.start_date, dates.end_date))):
            lifetime = _SUCCESS_TTL_SECONDS
        else:
            lifetime = _MISSING_TTL_SECONDS
        rows[f"yahoo:{symbol}"] = (
            tick + lifetime, {
                "dates": asdict(dates) if dates else None,
                "checked_at": observation_time.isoformat() if observation_time else None, "stale": stale,
            },
        )
    return write_earnings_observations(path, rows, release=(lease_key, lease))
