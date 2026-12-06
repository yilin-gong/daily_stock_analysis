"""Yahoo Finance current- and next-quarter analyst estimates with source dates."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from urllib.parse import quote

from src.services import us_filing_source as cache
from src.services.us_quarterly_earnings import _instant, _number

_LOG = logging.getLogger(__name__)
_QUOTE_SUMMARY = "https://query2.finance.yahoo.com/v10/finance/quoteSummary"
_HORIZONS = {"0q": 0, "+1q": 1}
_EPS_BASIS = {"gaap": "reported", "nongaap": "adjusted"}
_CURRENCY = re.compile(r"[A-Z]{3}")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TTL = 6 * 3600
_MAX_AGE = timedelta(days=3)
_WAIT = 0.8
_HTTP_TIMEOUT = 2.5
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="yahoo-forward-earnings")
_LOCK = Lock()
_JOBS: dict[tuple[Path | None, str], Future] = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _day(value: object) -> date | None:
    if type(value) is date:
        return value
    try:
        return date.fromisoformat(value) if isinstance(value, str) and _DAY.fullmatch(value) else None
    except ValueError:
        return None


def _raw(value: object) -> object:
    return value.get("raw") if isinstance(value, dict) else value


def _metric_observation(payload: object, *, metric: str, basis: str) -> dict | None:
    if not isinstance(payload, dict):
        return None
    currency_key = "earningsCurrency" if metric == "eps" else "revenueCurrency"
    currency, estimate = _raw(payload.get(currency_key)), _number(_raw(payload.get("avg")))
    if (estimate is None or (metric == "revenue" and estimate < 0)
            or not isinstance(currency, str) or not _CURRENCY.fullmatch(currency)):
        return None
    count = _number(_raw(payload.get("numberOfAnalysts")))
    if count == 0:
        return None
    analyst_count = int(count) if count is not None and 1 <= count <= 1000 and count == int(count) else None
    result = {"metric": metric, "estimate": estimate, "currency": currency, "basis": basis, "analyst_count": analyst_count}
    low, high = _number(_raw(payload.get("low"))), _number(_raw(payload.get("high")))
    if low is not None and high is not None and low <= estimate <= high and (metric == "eps" or low >= 0):
        result.update(estimate_low=low, estimate_high=high)
    return result


def _revision_counts(payload: object, currency: str) -> dict[str, dict[str, int]]:
    if not isinstance(payload, dict) or payload.get("epsRevisionsCurrency", currency) != currency:
        return {}
    revisions = {}
    for days in ("7", "30"):
        counts = {}
        for direction in ("up", "down"):
            field = f"{direction}last{days}days"
            values = [_number(_raw(raw)) for label, raw in payload.items() if isinstance(label, str) and label.casefold() == field]
            if len(values) == 1 and (value := values[0]) is not None and 0 <= value <= 1000 and value == int(value):
                counts[direction] = int(value)
        if counts:
            revisions[days] = counts
    return revisions


def _parse_summary(symbol: str, payload: object, observed: datetime) -> list[dict] | None:
    if not isinstance(payload, dict) or not isinstance(result := payload.get("quoteSummary"), dict) or result.get("error"):
        return None
    modules = result.get("result")
    if not isinstance(modules, list) or len(modules) != 1 or not isinstance(modules[0], dict):
        return None
    modules = modules[0]
    price, estimates = modules.get("price"), modules.get("earningsTrend")
    if not isinstance(price, dict) or cache._ticker(price.get("symbol")) != symbol:
        return None
    if price.get("quoteType") != "EQUITY":
        return []
    if not isinstance(estimates, dict) or not isinstance(trend := estimates.get("trend"), list) or len(trend) > 12:
        return None
    methodology = estimates.get("defaultMethodology")
    eps_basis = _EPS_BASIS.get(methodology, "provider_comparable") if isinstance(methodology, str) else "provider_comparable"
    provider_url = f"https://finance.yahoo.com/quote/{quote(symbol.replace('.', '-'), safe='')}/analysis/"
    groups: dict[int, tuple[date, list[dict]]] = {}
    ambiguous: set[int] = set()
    for row in trend:
        if not isinstance(row, dict) or not isinstance(period := row.get("period"), str) or period not in _HORIZONS:
            continue  # Annual estimates may share an end date with a quarter.
        end = _day(row.get("endDate"))
        if end is None or not -130 <= (end - observed.date()).days <= 240:
            continue
        horizon = _HORIZONS[period]
        revenue = _metric_observation(row.get("revenueEstimate"), metric="revenue", basis="provider_comparable")
        eps = _metric_observation(row.get("earningsEstimate"), metric="eps", basis=eps_basis)
        if eps and (revisions := _revision_counts(row.get("epsRevisions"), eps["currency"])):
            eps["revision_counts"] = revisions
        rows = [{**item, "symbol": symbol, "source": "Yahoo Finance", "source_url": provider_url,
                 "period_end": end.isoformat(), "period_end_basis": "provider", "horizon": horizon,
                 "known_by": observed.isoformat(), "is_upcoming": True} for item in (revenue, eps) if item]
        edition = end, rows
        if horizon in groups and groups[horizon] != edition:
            ambiguous.add(horizon)
        groups[horizon] = edition
    current, next_quarter = groups.get(0), groups.get(1)
    if current and next_quarter and not 75 <= (next_quarter[0] - current[0]).days <= 112:
        ambiguous.update((0, 1))
    return [item for horizon in sorted(groups) if horizon not in ambiguous for item in groups[horizon][1]]


def _quote_summary(symbol: str) -> object:
    # yfinance handles the provider's normal anonymous session. Its public
    # tables retain relative offsets but discard the actual source end dates.
    import yfinance as yf

    yahoo_symbol = symbol.replace(".", "-")
    ticker = yf.Ticker(yahoo_symbol)
    return ticker._data.get_raw_json(
        f"{_QUOTE_SUMMARY}/{quote(yahoo_symbol, safe='')}",
        params={"modules": "earningsTrend,price", "corsDomain": "finance.yahoo.com", "formatted": "false", "symbol": yahoo_symbol},
        timeout=_HTTP_TIMEOUT,
    )


def _load(symbol: str) -> cache._Observation:
    try:
        payload = _quote_summary(symbol)
        observed = _now()
        rows = _parse_summary(symbol, payload, observed)
    except Exception as error:
        _LOG.debug("Yahoo Finance forward earnings request failed: %s", type(error).__name__)
        return cache._Observation(reason="provider_unavailable")
    return cache._Observation({"items": rows}) if rows is not None else cache._Observation(reason="provider_payload_invalid")


def _path(db_manager) -> Path | None:
    path = cache._cache_path(db_manager)
    if path is None:
        return None
    return path.with_name(path.name.removesuffix(".us-edgar.sqlite3") + ".us-yahoo-forward.sqlite3")


def _refresh(path: Path | None, symbol: str) -> cache._Observation:
    identity = path, symbol
    with _LOCK:
        for key in [key for key, future in _JOBS.items() if future.done()]:
            del _JOBS[key]
        task = _JOBS.get(identity)
        if task is None and len(_JOBS) < 2:
            task = _JOBS[identity] = _POOL.submit(cache._cached, path, symbol, _TTL, lambda: _load(symbol))
    if task is None:
        return cache._Observation(reason="provider_pending")
    try:
        return task.result(timeout=_WAIT)
    except TimeoutError:
        return cache._Observation(reason="provider_pending")


def _selected_rows(
    observation: cache._Observation, *, cutoff: datetime, quarters: Sequence[Mapping], periods: Mapping[int, date | str] | None,
) -> list[dict]:
    # A source month already disclosed by the issuer is not still upcoming.
    disclosed = [end for quarter in quarters if isinstance(quarter, Mapping) and (end := _day(quarter.get("period_end")))]
    last = max(disclosed, default=None)
    rows = []
    for item in (observation.data or {}).get("items", ()):
        if not isinstance(item, dict):
            continue
        known, end = _instant(item.get("known_by")), _day(item.get("period_end"))
        if known is None or end is None or known > cutoff or cutoff - known > _MAX_AGE:
            continue
        if last is not None and (end.year, end.month) <= (last.year, last.month):
            continue
        basis = "verified" if periods and _day(periods.get(item.get("horizon"))) == end else "provider"
        rows.append({**item, "period_end_basis": basis})
    return rows


def read_yahoo_earnings_estimates(
    symbol: str, *, as_of: datetime, db_manager=None, quarters: Sequence[Mapping] = (), live: bool = False,
    config=None, periods: Mapping[int, date | str] | None = None,
) -> tuple[list[dict], set[str]]:
    """Read observed forward-only consensus. Saved reports never refresh Yahoo."""
    code = cache._ticker(symbol)
    cutoff = _instant(as_of)
    if code is None or cutoff is None:
        return [], set()
    path = _path(db_manager)
    retained = cache._read_cache(path, code)
    if retained is not None and (not live or datetime.fromtimestamp(retained.expires, timezone.utc) > _now()):
        return _selected_rows(retained.observation, cutoff=_now() if live else cutoff, quarters=quarters, periods=periods), set()
    if not live:
        return [], set()
    result = _refresh(path, code)
    pending = {"forward"} if result.reason == "provider_pending" else set()
    observation = retained.observation if pending and retained is not None else result
    return _selected_rows(observation, cutoff=_now(), quarters=quarters, periods=periods), pending
