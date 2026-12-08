"""Dated, nominal U.S. regular closes and stock splits for operating-book history."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from math import isfinite
from threading import BoundedSemaphore
from time import monotonic
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from data_provider.us_index_mapping import is_us_index_code
from src.core.trading_calendar import get_trading_dates, get_trading_session_close, get_trading_session_open
from src.services.report_chart_price_cache import claim_chart_prices, finish_chart_prices, read_chart_prices
from src.storage import DatabaseManager

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")
_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/"
_US_EXCHANGES = {"NMS", "NGM", "NCM", "NYQ", "ASE", "PCX", "BTS"}
_SYMBOL = re.compile(r"[A-Z]{1,5}(?:[.-][A-Z])?")
_DISPLAY_DAYS = 5 * 366 + 35  # Allows five fiscal years plus a filing-to-quote buffer.
_ARCHIVE_DAYS = 7 * 366
_MAX_RESPONSE_BYTES = 1_048_576
_SLOTS = BoundedSemaphore(2)


@dataclass(frozen=True)
class OperatingBookDailyPrice:
    session_date: date
    closed_at: datetime
    close: float
    source_url: str


@dataclass(frozen=True)
class OperatingBookSplit:
    session_date: date
    ratio: Decimal


@dataclass(frozen=True)
class OperatingBookPriceHistory:
    prices: dict[date, OperatingBookDailyPrice] = field(default_factory=dict)
    splits: tuple[OperatingBookSplit, ...] = ()
    status: str = "unavailable"
    reason: str | None = None
    currency: str | None = None
    source_url: str | None = None
    coverage_start: date | None = None
    coverage_end: date | None = None

    def shares_multiplier(self, after: date, through: date) -> Decimal | None:
        """Adjust measured share counts only through the supplied price session."""
        if self.coverage_start is None or self.coverage_end is None:
            return None
        if not self.coverage_start <= after <= through <= self.coverage_end:
            return None
        factor = Decimal(1)
        for split in self.splits:
            if after < split.session_date <= through:
                factor *= split.ratio
        return factor


@dataclass(frozen=True)
class _Edition:
    start: date
    through: date
    first_trade: date
    prices: dict[date, float] = field(default_factory=dict)
    splits: tuple[OperatingBookSplit, ...] = ()
    reason: str | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _epoch(value: object) -> datetime | None:
    if type(value) is not int:
        return None
    try:
        return datetime.fromtimestamp(value, tz=_ET)
    except (ValueError, OverflowError, OSError):
        return None


def _price(value: object) -> float | None:
    if type(value) in (float, int) and 0 < value < 100_000_000 and isfinite(value):
        return float(value)
    return None


def _leg(value: object) -> int | None:
    if type(value) in (int, float) and 1 <= value <= 100_000 and int(value) == value:
        return int(value)
    return None


def _split_rows(events: object, *, start: date, observed_at: datetime) -> tuple[OperatingBookSplit, ...] | None:
    if not isinstance(events, dict) or not isinstance(splits := events.get("splits", {}), dict) or len(splits) > 48:
        return None
    parsed: dict[date, OperatingBookSplit] = {}
    for key, row in splits.items():
        if not isinstance(row, dict) or (instant := _epoch(row.get("date"))) is None or key != str(row["date"]):
            return None
        day = instant.date()
        numerator, denominator = _leg(row.get("numerator")), _leg(row.get("denominator"))
        canonical_open = get_trading_session_open("us", day)
        if (
            canonical_open is None or canonical_open != instant or instant > observed_at or day < start
            or day in parsed or numerator is None or denominator is None or numerator == denominator
            or row.get("splitRatio") != f"{numerator}:{denominator}"
        ):
            return None
        parsed[day] = OperatingBookSplit(day, Decimal(numerator) / Decimal(denominator))
    return tuple(parsed[day] for day in sorted(parsed))


def _fetch_chart(ticker: str, start: date, observed_at: datetime) -> dict | None:
    params = {
        "period1": int(datetime.combine(start, time.min, _ET).timestamp()),
        "period2": int(observed_at.timestamp()),
        "interval": "1d", "includePrePost": "false", "events": "splits", "includeAdjustedClose": "false",
    }
    deadline = monotonic() + 4.0
    try:
        with httpx.stream(
            "GET", _CHART_URL + quote(ticker, safe=""), params=params,
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            follow_redirects=False, timeout=httpx.Timeout(4.0),
        ) as response:
            if response.status_code != 200:
                return None
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=16_384):
                body.extend(chunk)
                if len(body) > _MAX_RESPONSE_BYTES or monotonic() >= deadline:
                    return None
        value = json.loads(body)
        return value if isinstance(value, dict) else None
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug("Operating-book price lookup unavailable (%s)", type(exc).__name__)
        return None


def _parse_chart(
    payload: dict | None, ticker: str, start: date, through: date, *,
    calendar: dict[date, datetime], observed_at: datetime,
) -> _Edition:
    def failure(reason: str) -> _Edition:
        return _Edition(start, through, start, reason=reason)

    chart = payload.get("chart") if payload else None
    results = chart.get("result") if isinstance(chart, dict) and not chart.get("error") else None
    if not isinstance(results, list) or len(results) != 1 or not isinstance(result := results[0], dict):
        return failure("price_provider_unavailable")
    meta = result.get("meta")
    if not isinstance(meta, dict) or (
        meta.get("symbol") != ticker or meta.get("currency") != "USD" or meta.get("exchangeTimezoneName") != _ET.key
        or meta.get("dataGranularity") != "1d" or not isinstance(meta.get("exchangeName"), str)
    ):
        return failure("price_identity_unverified")
    if meta.get("instrumentType") != "EQUITY" or meta["exchangeName"] not in _US_EXCHANGES:
        return failure("unsupported_price_instrument")
    first_trade = _epoch(meta.get("firstTradeDate"))
    last_mark = _epoch(meta.get("regularMarketTime"))
    if first_trade is None or last_mark is None or first_trade > last_mark:
        return failure("price_identity_unverified")
    splits = _split_rows(result.get("events", {}), start=start, observed_at=observed_at)
    if splits is None:
        return failure("price_split_basis_unverified")

    stamps, indicators = result.get("timestamp"), result.get("indicators")
    quotes = indicators.get("quote") if isinstance(indicators, dict) else None
    closes = quotes[0].get("close") if isinstance(quotes, list) and len(quotes) == 1 and isinstance(quotes[0], dict) else None
    if not isinstance(stamps, list) or not isinstance(closes, list) or len(stamps) != len(closes) or len(stamps) > 2400:
        return failure("price_provider_unavailable")
    observed: dict[date, float] = {}
    conflicts = set()
    for stamp, value in zip(stamps, closes, strict=True):
        instant, amount = _epoch(stamp), _price(value)
        if instant is None or amount is None or not start <= (day := instant.date()) <= through:
            continue
        if day < first_trade.date() or day not in calendar or calendar[day] > min(observed_at, last_mark):
            continue
        if instant != get_trading_session_open("us", day):
            continue
        if observed.setdefault(day, amount) != amount:
            conflicts.add(day)

    # Yahoo's Close is split-adjusted. Adj Close also factors distributions and is never used here.
    # Undo all later effective splits from this observation, including those after a historical query cutoff.
    prices = {}
    remaining_splits = list(splits)
    factor = Decimal(1)
    for day in sorted(observed.keys() - conflicts, reverse=True):
        while remaining_splits and remaining_splits[-1].session_date > day:
            factor *= remaining_splits.pop().ratio
        amount = _price(observed[day] * float(factor))
        if amount is not None:
            prices[day] = amount
    if not prices:
        return failure("price_history_missing")
    return _Edition(start, through, first_trade.date(), prices, tuple(split for split in splits if split.session_date <= through))


def _encode(ticker: str, edition: _Edition) -> str:
    return json.dumps({
        "ticker": ticker, "start": edition.start.isoformat(), "through": edition.through.isoformat(),
        "first_trade": edition.first_trade.isoformat(), "reason": edition.reason,
        "prices": {day.isoformat(): amount for day, amount in edition.prices.items()},
        "splits": [[split.session_date.isoformat(), str(split.ratio)] for split in edition.splits],
    }, separators=(",", ":"), allow_nan=False)


def _decode(ticker: str, payload: str | None) -> _Edition | None:
    if not payload:
        return None
    try:
        raw = json.loads(payload)
        if not isinstance(raw, dict) or raw.get("ticker") != ticker:
            return None
        start, through, first_trade = (date.fromisoformat(raw[key]) for key in ("start", "through", "first_trade"))
        prices = {date.fromisoformat(day): _price(value) for day, value in raw["prices"].items()}
        splits = tuple(OperatingBookSplit(date.fromisoformat(day), Decimal(ratio)) for day, ratio in raw["splits"])
        if (
            not start <= through or not all(max(start, first_trade) <= day <= through and value is not None for day, value in prices.items())
            or any(not start <= split.session_date <= through or not split.ratio.is_finite()
                   or not Decimal("0.00001") <= split.ratio <= 100_000 or split.ratio == 1 for split in splits)
            or sorted({split.session_date for split in splits}) != [split.session_date for split in splits]
        ):
            return None
        return _Edition(start, through, first_trade, prices, splits, raw.get("reason"))
    except (AttributeError, ArithmeticError, TypeError, ValueError, KeyError):
        return None


def _retain_prior_prices(prior: _Edition, fresh: _Edition) -> _Edition:
    if not fresh.prices:
        # The attempted session receives a partial TTL while verified coverage still ends at the last actual row.
        return replace(prior, through=fresh.through, reason=fresh.reason)
    common_start, common_end = max(prior.start, fresh.start), min(prior.through, fresh.through)
    prior_actions = tuple(split for split in prior.splits if common_start <= split.session_date <= common_end)
    fresh_actions = tuple(split for split in fresh.splits if common_start <= split.session_date <= common_end)
    if prior.first_trade != fresh.first_trade or prior_actions != fresh_actions:
        return fresh
    retained = {day: amount for day, amount in prior.prices.items() if common_start <= day <= common_end}
    return replace(fresh, prices={**retained, **fresh.prices})


def _project(
    edition: _Edition | None, *, calendar: dict[date, datetime], start: date, as_of: datetime, source_url: str,
    pending: bool = False,
) -> OperatingBookPriceHistory:
    if edition is None or not edition.prices:
        reason = "price_provider_pending" if pending else (edition.reason if edition else "price_provider_unavailable")
        status = "pending" if pending else "unsupported" if reason == "unsupported_price_instrument" else "unavailable"
        return OperatingBookPriceHistory(status=status, reason=reason)
    coverage_start = max(edition.start, edition.first_trade)
    expected = {day for day, closed_at in calendar.items() if max(start, edition.first_trade) <= day and closed_at <= as_of}
    prices = {
        day: OperatingBookDailyPrice(day, calendar[day], edition.prices[day], source_url)
        for day in sorted(expected.intersection(edition.prices))
    }
    if not prices:
        return OperatingBookPriceHistory(reason="price_history_missing")
    coverage_end = max(prices)
    splits = tuple(split for split in edition.splits if coverage_start <= split.session_date <= coverage_end)
    reason = None
    if pending:
        reason = "price_provider_pending"
    elif set(prices) != expected or max(start, edition.first_trade) < edition.start:
        reason = "incomplete_price_history"
    return OperatingBookPriceHistory(
        prices, splits, "partial" if reason else "available", reason, "USD", source_url, coverage_start, coverage_end,
    )


def load_operating_book_prices(
    symbol: str, *, as_of: datetime, db_manager: DatabaseManager | None = None,
) -> OperatingBookPriceHistory:
    """Load public nominal closes and effective splits, clipped to the requested instant."""
    raw = symbol.strip().upper().removesuffix(".US") if isinstance(symbol, str) and symbol.isascii() else ""
    if not _SYMBOL.fullmatch(raw) or is_us_index_code(raw):
        return OperatingBookPriceHistory(status="unsupported", reason="unsupported_price_symbol")
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        return OperatingBookPriceHistory(reason="price_cutoff_unverified")
    ticker = raw.replace(".", "-")
    observed_at = _now()
    cutoff = min(as_of, observed_at)
    today = observed_at.astimezone(_ET).date()
    archive_start = today - timedelta(days=_ARCHIVE_DAYS)
    display_start = cutoff.astimezone(_ET).date() - timedelta(days=_DISPLAY_DAYS)
    labels = get_trading_dates("us", archive_start, today)
    if labels is None:
        return OperatingBookPriceHistory(reason="price_calendar_unavailable")
    calendar = {}
    for label in labels:
        day = label.date()
        closed_at = get_trading_session_close("us", day)
        if closed_at is None:
            return OperatingBookPriceHistory(reason="price_calendar_unavailable")
        calendar[day] = closed_at
    completed = [day for day, closed_at in calendar.items() if closed_at <= observed_at]
    target = next((day for day in reversed(completed) if calendar[day] <= cutoff), None)
    if target is None:
        return OperatingBookPriceHistory(reason="price_history_out_of_range")
    through = completed[-1]
    source_url = f"https://finance.yahoo.com/quote/{quote(ticker, safe='')}/history/"
    db = db_manager if db_manager is not None else DatabaseManager.get_instance()
    key = sha256(f"operating-book-nominal-v1:{ticker}".encode()).hexdigest()
    cached = read_chart_prices(db, key)
    edition = _decode(ticker, cached.payload if cached else None)

    def project(value: _Edition | None, *, pending: bool = False) -> OperatingBookPriceHistory:
        return _project(value, calendar=calendar, start=display_start, as_of=cutoff, source_url=source_url, pending=pending)

    if cached and edition and cached.is_fresh() and edition.through >= target:
        return project(edition)
    if not _SLOTS.acquire(blocking=False):
        return project(edition, pending=True)
    try:
        claim = claim_chart_prices(db, key, invalid_saved_at=cached.saved_at if cached else None)
        if claim.cached:
            return project(_decode(ticker, claim.cached.payload))
        if not claim.token:
            return project(edition, pending=claim.pending)
        # Fetch to the observation time so a later split already applied by Yahoo cannot distort an old window.
        fresh = _parse_chart(_fetch_chart(ticker, archive_start, observed_at), ticker, archive_start, through,
                             calendar=calendar, observed_at=observed_at)
        if edition and edition.prices:
            fresh = _retain_prior_prices(edition, fresh)
        expected = {day for day in completed if day >= fresh.first_trade}
        finish_chart_prices(db, key, claim.token, payload=_encode(ticker, fresh), complete=bool(fresh.prices) and set(fresh.prices) == expected)
        return project(fresh)
    finally:
        _SLOTS.release()
