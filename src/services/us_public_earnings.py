"""Batch upcoming U.S. earnings dates from Yahoo through the yfinance client."""

from __future__ import annotations

import logging
import re
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from threading import Lock
from time import monotonic
from typing import Literal, TypedDict
from zoneinfo import ZoneInfo

from data_provider.us_index_mapping import is_us_stock_code


logger = logging.getLogger(__name__)
_MARKET_TZ = ZoneInfo("America/New_York")
_QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/quote"
_QUOTE_FIELDS = "symbol,quoteType,earningsTimestamp,earningsTimestampStart,earningsTimestampEnd,shortName,longName,currency"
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


class PublicEarningsResult(TypedDict):
    events: list[PublicEarningsEvent]
    unresolved_codes: list[str]
    pending_codes: list[str]
    checked_at: str | None


@dataclass(frozen=True)
class _QuoteDates:
    report_date: date | None
    start_date: date | None
    end_date: date | None
    name: str | None
    currency: str | None
    non_earnings_instrument: bool = False


@dataclass(frozen=True)
class _CacheEntry:
    expires: float
    checked_at: datetime | None
    dates: _QuoteDates | None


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
    candidates = [
        value for value in (dates.report_date, dates.start_date, dates.end_date)
        if value is not None and today <= value <= last_day
    ]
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
    }


def get_public_us_earnings(stock_codes: list[str], *, now: datetime | None = None) -> PublicEarningsResult:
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
            future.result(timeout=_MAX_WAIT_SECONDS)
        except TimeoutError:
            pass

    tick = monotonic()
    with _LOCK:
        entries = {code: entry for code in symbols if (entry := _CACHE.get(code)) and entry.expires > tick}

    events = []
    unresolved = []
    for code in symbols:
        entry = entries.get(code)
        dates = entry.dates if entry is not None else None
        event = _event_for_symbol(code, dates, today) if dates is not None else None
        if event is not None:
            events.append(event)
        elif dates is None or not dates.non_earnings_instrument:
            unresolved.append(code)
    observed_at = [entry.checked_at for entry in entries.values() if entry.checked_at is not None]
    return {
        "events": sorted(events, key=lambda event: (event["report_date"], event["symbol"])),
        "unresolved_codes": unresolved,
        "pending_codes": [code for code in unresolved if code not in entries],
        "checked_at": max(observed_at).isoformat() if observed_at else None,
    }
