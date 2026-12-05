"""Lazy lookup of independently sourced U.S. equity analyst consensus targets."""

from __future__ import annotations

import logging
import re
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from math import isfinite
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Literal

from data_provider.base import normalize_stock_code
from data_provider.us_index_mapping import is_us_stock_code
from src.services.us_earnings_calendar import _cache_path
from src.services.us_public_earnings import claim_earnings_refresh, read_earnings_observations, write_earnings_observations

if TYPE_CHECKING:
    from src.config import Config

_LOG = logging.getLogger(__name__)
_FIELDS = {"mean": "targetMeanPrice", "median": "targetMedianPrice", "high": "targetHighPrice", "low": "targetLowPrice"}
_NON_EQUITY = {"ETF", "MUTUALFUND", "INDEX", "CRYPTOCURRENCY", "CURRENCY", "FUTURE", "OPTION"}
_CACHE_TTL = timedelta(hours=12)
_FAILURE_TTL = timedelta(minutes=20)
_BUSY_TTL = timedelta(seconds=2)
_STALE_TTL = timedelta(days=7)
_MAX_CACHE = 128
_MAX_ACTIVE = 2
_REFRESH_LEASE_SECONDS = 120
_TRANSIENT = {"provider_rate_limited", "provider_unavailable", "unverified_targets", "temporarily_busy"}
_LOCK = Lock()
_POOL = ThreadPoolExecutor(max_workers=_MAX_ACTIVE, thread_name_prefix="analyst-targets")


@dataclass(frozen=True)
class AnalystPriceTargets:
    stock_code: str
    status: Literal["ready", "pending", "stale", "unavailable", "not_applicable"]
    source: Literal["yfinance"] | None = None
    source_url: str | None = None
    checked_at: datetime | None = None
    fetched_at: datetime | None = None
    provider_as_of: datetime | None = None
    currency: str | None = None
    mean: float | None = None
    median: float | None = None
    high: float | None = None
    low: float | None = None
    analyst_count: int | None = None
    refresh_pending: bool = False
    reason: str | None = None


@dataclass(frozen=True)
class _CacheEntry:
    result: AnalystPriceTargets
    refresh_after: datetime


_Scope = tuple[Path | None, str]
_CACHE: OrderedDict[_Scope, _CacheEntry] = OrderedDict()
_ACTIVE: dict[_Scope, Future[AnalystPriceTargets]] = {}
_COOLDOWN_UNTIL: datetime | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _symbol(stock_code: str) -> str:
    return normalize_stock_code(stock_code).upper()


def _price(raw: object) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (float, int)):
        return None
    try:
        value = float(raw)
    except OverflowError:
        return None
    return value if isfinite(value) and value > 0 else None


def _from_yahoo(code: str, info: object, checked_at: datetime) -> AnalystPriceTargets:
    missing = AnalystPriceTargets(code, "unavailable", checked_at=checked_at, reason="provider_unavailable")
    if not isinstance(info, dict) or not info:
        return missing
    symbol = info.get("symbol")
    quote_type = info.get("quoteType")
    market = info.get("market")
    if not isinstance(symbol, str) or _symbol(symbol) != code or (market is not None and market != "us_market"):
        return replace(missing, reason="unverified_targets")
    if isinstance(quote_type, str) and quote_type.upper() in _NON_EQUITY:
        return AnalystPriceTargets(code, "not_applicable", checked_at=checked_at, reason="non_equity")
    if not isinstance(quote_type, str) or quote_type.upper() != "EQUITY":
        return replace(missing, reason="unverified_targets")
    values = {key: _price(info.get(field)) for key, field in _FIELDS.items()}
    if all(value is None for value in values.values()):
        return replace(missing, reason="no_targets")
    low, high = values["low"], values["high"]
    central = [values[key] for key in ("mean", "median") if values[key] is not None]
    if (
        (low is not None and high is not None and low > high)
        or any((low is not None and value < low) or (high is not None and value > high) for value in central)
    ):
        return replace(missing, reason="unverified_targets")
    currency = info.get("currency")
    currency = currency if isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency) else None
    # Yahoo's last trade time, financial statement currency, analyst-opinion
    # count and earnings-estimate counts do not describe this consensus payload.
    return AnalystPriceTargets(
        code, "ready", source="yfinance", source_url=f"https://finance.yahoo.com/quote/{code.replace('.', '-')}/analysis/",
        checked_at=checked_at, fetched_at=checked_at, currency=currency, **values,
    )


def _lookup(code: str) -> AnalystPriceTargets:
    try:
        import yfinance

        return _from_yahoo(code, yfinance.Ticker(code.replace(".", "-")).get_info(), _now())
    except Exception as exc:
        # yfinance transport/HTTP errors can contain the URL and raw upstream body.
        error = type(exc).__name__
        _LOG.info("Analyst price target source failed (%s)", error)
        reason = "provider_rate_limited" if error == "YFRateLimitError" else "provider_unavailable"
        return AnalystPriceTargets(code, "unavailable", checked_at=_now(), reason=reason)


def _restore(raw: object, code: str) -> AnalystPriceTargets:
    if not isinstance(raw, dict) or raw.get("stock_code") != code:
        raise ValueError("Analyst targets cache identity mismatch")
    values = raw.copy()
    for key in ("checked_at", "fetched_at", "provider_as_of"):
        if values.get(key):
            value = datetime.fromisoformat(values[key])
            if value.tzinfo is None:
                raise ValueError("Analyst targets cache timestamp has no timezone")
            values[key] = value
    return AnalystPriceTargets(**values)


def _read_durable(path: Path, code: str) -> _CacheEntry | None:
    key = f"analyst-targets:v1:{code}"
    retry = f"retry:{key}"
    rows = read_earnings_observations(path, [key, retry], stale_for=_STALE_TTL.total_seconds())
    try:
        if key in rows:
            expires, data = rows[key]
            result = _restore(data, code)
            if result.checked_at and retry in rows:
                retry_expires, failure = rows[retry]
                attempt = _restore(failure, code)
                if attempt.checked_at and attempt.checked_at > result.checked_at:
                    if result.fetched_at:
                        result = replace(result, status="stale", checked_at=attempt.checked_at, reason=attempt.reason)
                    else:
                        result = attempt
                    expires = retry_expires
        elif retry in rows:
            expires, data = rows[retry]
            result = _restore(data, code)
        else:
            return None
        return _CacheEntry(result, datetime.fromtimestamp(expires, timezone.utc))
    except (TypeError, ValueError, OverflowError):
        return None


def _refresh(code: str, path: Path | None) -> AnalystPriceTargets:
    if path is None:
        return _lookup(code)
    key = f"analyst-targets:v1:{code}"
    lease_key = "lease:" + key
    lease = claim_earnings_refresh(path, lease_key, _REFRESH_LEASE_SECONDS)
    if lease is None:
        return AnalystPriceTargets(code, "unavailable", checked_at=_now(), reason="temporarily_busy")
    release = (lease_key, lease)
    current = _read_durable(path, code)
    if current and current.refresh_after > _now():
        write_earnings_observations(path, {}, release=release)
        return current.result
    result = _lookup(code)
    checked_at = result.checked_at or _now()
    ttl = _CACHE_TTL if result.status in {"ready", "not_applicable"} else _FAILURE_TTL
    if result.reason in _TRANSIENT:
        key = "retry:" + key
    write_earnings_observations(path, {key: ((checked_at + ttl).timestamp(), asdict(result))}, release=release)
    return result


def _harvest(now: datetime) -> None:
    global _COOLDOWN_UNTIL
    for scope, job in tuple(_ACTIVE.items()):
        if not job.done():
            continue
        result = job.result()
        del _ACTIVE[scope]
        checked_at = result.checked_at or now
        ttl = _CACHE_TTL if result.status in {"ready", "not_applicable"} else _FAILURE_TTL
        if result.reason == "temporarily_busy":
            ttl = _BUSY_TTL
        if result.reason == "provider_rate_limited":
            _COOLDOWN_UNTIL = checked_at + _FAILURE_TTL
        previous = _CACHE.get(scope)
        if (
            result.reason in _TRANSIENT
            and previous and previous.result.fetched_at and now - previous.result.fetched_at < _STALE_TTL
        ):
            result = replace(previous.result, status="stale", checked_at=checked_at, reason=result.reason)
        _CACHE[scope] = _CacheEntry(result, checked_at + ttl)
        _CACHE.move_to_end(scope)
    while len(_CACHE) > _MAX_CACHE:
        _CACHE.popitem(last=False)


def get_us_analyst_price_targets(stock_code: str, *, config: Config | None = None) -> AnalystPriceTargets:
    """Return cached public data and queue at most one optional worker per symbol."""
    code = _symbol(stock_code)
    if not is_us_stock_code(code):
        return AnalystPriceTargets(code, "not_applicable", reason="unsupported_market")
    now = _now()
    path = _cache_path(config) if config is not None else None
    scope = (path, code)
    with _LOCK:
        _harvest(now)
        entry = _CACHE.get(scope)
        if path is not None and (entry is None or now >= entry.refresh_after):
            saved = _read_durable(path, code)
            if saved and (entry is None or now < saved.refresh_after):
                entry = _CACHE[scope] = saved
        if entry:
            _CACHE.move_to_end(scope)
        cached = entry.result if entry else None
        if cached and cached.fetched_at and now - cached.fetched_at >= _STALE_TTL:
            cached = AnalystPriceTargets(
                code, "unavailable", checked_at=cached.checked_at, reason="expired_targets",
            )
        if entry and now < entry.refresh_after:
            return cached
        cooling = _COOLDOWN_UNTIL is not None and now < _COOLDOWN_UNTIL
        if not cooling and scope not in _ACTIVE and len(_ACTIVE) < _MAX_ACTIVE:
            _ACTIVE[scope] = _POOL.submit(_refresh, code, path)
        pending = scope in _ACTIVE
    if cached and cached.fetched_at:
        return replace(cached, status="stale", refresh_pending=pending)
    if cooling:
        return AnalystPriceTargets(
            code, "unavailable", checked_at=cached.checked_at if cached else None, reason="provider_rate_limited",
        )
    return AnalystPriceTargets(
        code, "pending" if pending else "unavailable", checked_at=cached.checked_at if cached else None,
        refresh_pending=pending, reason="loading" if pending else "temporarily_busy",
    )
