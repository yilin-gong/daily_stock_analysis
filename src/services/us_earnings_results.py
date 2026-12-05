"""Dated, provider-reported U.S. earnings results for tracked holdings."""

from __future__ import annotations

import re
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, field
from datetime import date, datetime, time as clock, timedelta, timezone
from math import isfinite
from pathlib import Path
from threading import Lock
from time import time
from typing import TYPE_CHECKING, Any, Iterable
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from data_provider.us_index_mapping import is_us_stock_code
from src.core.trading_calendar import get_trading_session_close
from src.services.us_earnings_calendar import _cache_path, _fetch_calendar_json, earnings_symbol
from src.services.us_public_earnings import claim_earnings_refresh, read_earnings_observations, write_earnings_observations

if TYPE_CHECKING:
    from src.config import Config

_NY = ZoneInfo("America/New_York")
_YAHOO = "https://finance.yahoo.com/calendar/earnings"
_FINNHUB = "https://finnhub.io/api/v1/calendar/earnings"
_FINNHUB_SOURCE = "https://finnhub.io/docs/api/earnings-calendar"
_YAHOO_DATE = re.compile(r"([A-Za-z]+ \d{1,2}, \d{4})(?: at (\d{1,2}(?::\d{2})? [AP]M) (?:E[DS]?T))?")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_CURRENCY = re.compile(r"[A-Z]{3}")
_PHASES = {"bmo": "before_open", "amc": "after_close", "dmh": "during_session"}
_FIELDS = {
    "eps": ("eps_actual", "eps_consensus", "eps_count", "per_share"),
    "revenue": ("revenue_actual", "revenue_consensus", "revenue_count", "amount"),
}
_MAX_HOLDINGS = 64
_MAX_PULL = 40
_MAX_YAHOO_BODY = 2 * 1024 * 1024
_READY_TTL = 6 * 3600
_FAILED_TTL = 30 * 60
_AWAITING_TTL = 30 * 60
_PUBLISHED_GRACE = 7 * 86400
_LEASE = ("lease:holding-results", 180)
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="holding-earnings")
_LOCK = Lock()
_JOBS: dict[Path, Future] = {}


@dataclass
class HoldingEarningsResults:
    items: list[dict[str, Any]] = field(default_factory=list)
    pending_codes: set[str] = field(default_factory=set)
    unavailable_codes: set[str] = field(default_factory=set)
    checked_at: datetime | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _codes(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(code for raw in values if isinstance(raw, str) and is_us_stock_code(code := earnings_symbol(raw))))


def _number(raw: object) -> float | None:
    if not isinstance(raw, (str, int, float)) or isinstance(raw, bool):
        return None
    try:
        value = float(raw.strip().replace(",", "").replace("−", "-") if isinstance(raw, str) else raw)
    except (OverflowError, ValueError):
        return None
    return value if isfinite(value) else None


def _date(raw: object) -> date | None:
    if isinstance(raw, str) and _ISO_DATE.fullmatch(raw):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass
    return None


def _yahoo_date(raw: str) -> tuple[date, str, str | None] | None:
    match = _YAHOO_DATE.fullmatch(raw.strip())
    if not match:
        return None
    day, hour = match.groups()
    try:
        report_day = datetime.strptime(day, "%B %d, %Y").date()
        if not hour:
            return report_day, "unknown", None
        stamp = datetime.strptime(f"{day} {hour}", "%B %d, %Y %I:%M %p" if ":" in hour else "%B %d, %Y %I %p").replace(tzinfo=_NY)
    except ValueError:
        return None
    close = get_trading_session_close("us", report_day)
    cutoff = close.astimezone(_NY).time() if close else clock(16)
    phase = "before_open" if stamp.time() < clock(9, 30) else "after_close" if stamp.time() >= cutoff else "during_session"
    return report_day, phase, stamp.isoformat() if ":" in hour else None


def _yahoo_rows(symbol: str, html: str) -> list[dict] | None:
    from bs4 import BeautifulSoup

    # Only parse the relevant table, not the rest of the page or its scripts.
    for chunk in html.split("<table")[1:12]:
        table = BeautifulSoup("<table" + chunk.partition("</table>")[0] + "</table>", "html.parser")
        headers = [tag.get_text(" ", strip=True) for tag in table.select("thead th")]
        if not {"Symbol", "Earnings Date", "EPS Estimate", "Reported EPS"}.issubset(headers):
            continue
        rows = []
        source_url = f"{_YAHOO}?{urlencode({'symbol': symbol.replace('.', '-')})}"
        for tr in table.select("tbody tr")[:25]:
            cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if len(cells) != len(headers):
                continue
            raw = dict(zip(headers, cells, strict=True))
            if earnings_symbol(raw["Symbol"]) != symbol or not (date_info := _yahoo_date(raw["Earnings Date"])):
                continue
            report_day, phase, timestamp = date_info
            rows.append({
                "symbol": symbol, "report_date": report_day.isoformat(), "time_of_day": phase, "occurred_at": timestamp,
                "source": "yfinance", "source_url": source_url, "eps_actual": _number(raw["Reported EPS"]),
                "eps_consensus": _number(raw["EPS Estimate"]),
            })
        return rows or None
    return None


def _fetch_yahoo(symbol: str) -> list[dict] | None:
    from yfinance.data import YfData

    try:
        response = YfData().get(_YAHOO, params={"symbol": symbol.replace(".", "-"), "offset": 0, "size": 25}, timeout=4)
        if response.status_code == 200 and len(response.content) <= _MAX_YAHOO_BODY:
            return _yahoo_rows(symbol, response.text)
    except Exception:
        return None
    return None


def _finnhub_rows(payload: dict, symbols: set[str], start: date, end: date) -> dict[str, list[dict]] | None:
    raw_rows = payload.get("earningsCalendar")
    if payload.get("error") or not isinstance(raw_rows, list) or len(raw_rows) > 5000:
        return None
    by_symbol: dict[str, list[dict]] = {}
    for raw in raw_rows:
        if not isinstance(raw, dict) or not isinstance(raw.get("symbol"), str):
            continue
        symbol = earnings_symbol(raw["symbol"])
        day = _date(raw.get("date"))
        if symbol not in symbols or day is None or not start <= day <= end:
            continue
        year, quarter = raw.get("year"), raw.get("quarter")
        currency = raw.get("currency")
        hour = raw.get("hour")
        record = {
            "symbol": symbol, "report_date": day.isoformat(),
            "time_of_day": _PHASES.get(hour, "unknown") if isinstance(hour, str) else "unknown",
            "source": "finnhub", "source_url": _FINNHUB_SOURCE,
            "reference_period": f"FY{year} Q{quarter}" if type(year) is int and 1900 <= year <= 2200 and type(quarter) is int and 1 <= quarter <= 4 else None,
            "fiscal_period_end": period.isoformat() if (period := _date(raw.get("fiscalDateEnding"))) and period <= day else None,
            "currency": currency if isinstance(currency, str) and _CURRENCY.fullmatch(currency) else None,
            "eps_actual": _number(raw.get("epsActual")), "eps_consensus": _number(raw.get("epsEstimate")),
            "revenue_actual": _number(raw.get("revenueActual")), "revenue_consensus": _number(raw.get("revenueEstimate")),
        }
        for input_key, output_key in (("epsEstimateCount", "eps_count"), ("revenueEstimateCount", "revenue_count")):
            if type(count := raw.get(input_key)) is int and count > 0:
                record[output_key] = count
        by_symbol.setdefault(symbol, []).append(record)
    # Keep revenue and EPS attached to one unambiguous reported fiscal period.
    return {
        symbol: [row for row in rows if len({
            other["reference_period"] for other in rows if other["report_date"] == row["report_date"] and other["reference_period"]
        }) <= 1]
        for symbol, rows in by_symbol.items()
    }


def _fetch_finnhub(key: str, symbols: set[str], start: date, end: date) -> dict[str, list[dict]] | None:
    try:
        payload = _fetch_calendar_json(
            _FINNHUB, {"from": start.isoformat(), "to": end.isoformat(), "international": "false"},
            {"Accept": "application/json", "X-Finnhub-Token": key},
        )
        return _finnhub_rows(payload, symbols, start, end)
    except Exception:
        return None


def _exposes_actual(row: dict, now: datetime) -> bool:
    report_day = _date(row.get("report_date"))
    if report_day is None or report_day > now.date():
        return False
    if report_day < now.date():
        return True
    if row.get("occurred_at"):
        return datetime.fromisoformat(row["occurred_at"]) <= now
    if row.get("time_of_day") == "after_close":
        close = get_trading_session_close("us", report_day)
        return now >= close if close else now.time() >= clock(16)
    return True


def _metric(key: str, row: dict, history: list[dict], *, include_actual: bool) -> dict | None:
    actual_key, consensus_key, count_key, unit = _FIELDS[key]
    actual = row.get(actual_key) if include_actual else None
    consensus = row.get(consensus_key)
    if key == "revenue":
        actual = actual if actual is not None and actual >= 0 else None
        consensus = consensus if consensus is not None and consensus >= 0 else None
    if actual is None and consensus is None:
        return None
    prior = max((earlier for earlier in history if earlier["report_date"] < row["report_date"]
                 and earlier["source"] == row["source"] and earlier.get("currency") == row.get("currency")
                 and earlier.get(actual_key) is not None), key=lambda earlier: earlier["report_date"], default={})
    currency = row.get("currency")
    metric = {
        "key": key, "actual": actual, "consensus": consensus, "previous": prior.get(actual_key),
        "unit": ("usd_per_share" if key == "eps" else "usd") if currency == "USD" else unit,
        "currency": currency, "reference_period": row.get("reference_period"),
        "previous_reference_period": prior.get("reference_period"), "source_url": row["source_url"],
    }
    if type(count := row.get(count_key)) is int and count > 0 and consensus is not None:
        metric["consensus_count"] = count
    return metric


def _results(rows: list[dict], start: date, end: date, now: datetime) -> list[dict]:
    dates: dict[str, list[dict]] = {}
    for row in rows:
        day = _date(row.get("report_date"))
        if day is not None and start <= day <= end:
            dates.setdefault(row["report_date"], []).append(row)
    result = []
    for report_date, alternatives in dates.items():
        candidates = []
        for row in alternatives:
            safe_actual = _exposes_actual(row, now)
            for key in _FIELDS:
                if (item := _metric(key, row, rows, include_actual=safe_actual)) is not None:
                    candidates.append((item, row))
        chosen = {}
        for item, row in sorted(candidates, key=lambda pair: (
            pair[0]["actual"] is None, pair[0]["consensus"] is None, pair[1]["source"] != "yfinance",
        )):
            chosen.setdefault(item["key"], (item, row))
        if not chosen:
            continue
        metrics = [item for item, _ in chosen.values()]
        primary = next(row for item, row in chosen.values() if item["actual"] is not None) if any(
            item["actual"] is not None for item in metrics
        ) else next(iter(chosen.values()))[1]
        reported = any(item["actual"] is not None for item in metrics)
        upcoming = not _exposes_actual(primary, now) or report_date == now.date().isoformat()
        period = next((row.get("reference_period") for row in alternatives if row.get("reference_period")), None)
        period_end = next((row.get("fiscal_period_end") for row in alternatives if row.get("fiscal_period_end")), None)
        result.append({
            **{key: primary.get(key) for key in ("symbol", "time_of_day", "occurred_at", "source", "source_url")},
            "report_date": report_date, "reference_period": period, "fiscal_period_end": period_end, "metrics": metrics,
            "date_certainty": "confirmed" if reported else "estimated",
            "result_status": "published" if reported else "awaiting_release" if upcoming else "unavailable",
        })
    return result


def _key(symbol: str) -> str:
    return f"holding-results:{symbol}"


def _finnhub_batch(path: Path, key: str, all_symbols: list[str], today: date) -> tuple[set[str], dict[str, list[dict]]]:
    cache_key = f"holding-results:finnhub:{today.toordinal() % 14}"
    cached = read_earnings_observations(path, [cache_key]).get(cache_key)
    if cached and cached[1].get("market_date") == today.isoformat():
        return set(cached[1].get("covered", [])), cached[1].get("rows", {})
    tracked = set(all_symbols)
    result = _fetch_finnhub(key, tracked, today - timedelta(days=7), today + timedelta(days=29))
    covered = tracked if result is not None else set()
    rows = result or {}
    write_earnings_observations(path, {
        cache_key: (time() + 86400, {"market_date": today.isoformat(), "covered": sorted(covered), "rows": rows}),
    })
    return covered, rows


def _refresh(path: Path, symbols: list[str], all_symbols: list[str], priority: set[str], now: datetime, start: date, end: date, finnhub_key: str) -> None:
    lease = claim_earnings_refresh(path, *_LEASE)
    if lease is None:
        return
    with ThreadPoolExecutor(max_workers=6, thread_name_prefix="yahoo-holding-earnings") as workers:
        yahoo = dict(zip(symbols, workers.map(_fetch_yahoo, symbols), strict=True))
    fallback = {symbol for symbol, rows in yahoo.items() if rows is None}
    for symbol, rows in yahoo.items():
        if rows is None:
            continue
        current = _results(rows, start, end, now)
        missing_actual = any(start.isoformat() <= row["report_date"] < now.date().isoformat()
                             and row.get("eps_actual") is None for row in rows)
        if (symbol in priority and not current) or missing_actual or any(row["result_status"] == "unavailable" for row in current):
            fallback.add(symbol)
    covered, finnhub = _finnhub_batch(path, finnhub_key, all_symbols, now.date()) if finnhub_key and fallback else (set(), {})
    snapshot = _now()
    observations = {}
    previous = read_earnings_observations(path, [_key(symbol) for symbol in symbols], stale_for=_PUBLISHED_GRACE)
    for symbol, rows in yahoo.items():
        available = rows is not None or symbol in covered
        combined = [*(rows or []), *finnhub.get(symbol, [])]
        if not available:
            previous_rows = previous.get(_key(symbol), (0, {}))[1].get("rows", [])
            combined = [row for row in previous_rows if _exposes_actual(row, now)]
        # Refresh the next read of a pending announcement more quickly than an ordinary history cache.
        same_day = [row for row in combined if row["report_date"] == now.date().isoformat()]
        ttl = _AWAITING_TTL if same_day and not any(row.get("eps_actual") is not None for row in same_day) else _READY_TTL
        observations[_key(symbol)] = (time() + (ttl if available else _FAILED_TTL), {
            "available": available, "checked_at": snapshot.isoformat(), "rows": combined,
        })
    write_earnings_observations(path, observations, release=(_LEASE[0], lease))


def _snapshot(path: Path, symbols: list[str], start: date, end: date, now: datetime) -> HoldingEarningsResults:
    cached = read_earnings_observations(path, [_key(code) for code in symbols], stale_for=_PUBLISHED_GRACE)
    snapshot = HoldingEarningsResults()
    for symbol in symbols:
        expires, payload = cached.get(_key(symbol), (0, {}))
        if not payload:
            snapshot.pending_codes.add(symbol)
            continue
        try:
            checked = datetime.fromisoformat(payload["checked_at"])
            if checked > now:
                snapshot.pending_codes.add(symbol)
                continue
            available, expired = payload["available"], expires <= time()
            if expired:
                snapshot.pending_codes.add(symbol)
            elif not available:
                snapshot.unavailable_codes.add(symbol)
            result = _results(payload["rows"], start, end, now)
            snapshot.items.extend(result if available and not expired else (
                row for row in result if row["result_status"] == "published"
            ))
            snapshot.checked_at = max(snapshot.checked_at or checked, checked)
        except (KeyError, TypeError, ValueError):
            snapshot.unavailable_codes.add(symbol)
    snapshot.items.sort(key=lambda row: (row["report_date"], row["symbol"]))
    return snapshot


def get_holding_earnings_results(
    stock_codes: Iterable[str], *, config: Config, now: datetime, start: date, end: date,
    wait_seconds: float = 0, cache_only: bool = False, priority_codes: Iterable[str] = (),
) -> HoldingEarningsResults:
    """Read cached observations and schedule one bounded free-first collection pass."""
    if now.utcoffset() is None:
        return HoldingEarningsResults()
    now = now.astimezone(_NY)
    start = max(start, now.date() - timedelta(days=7))
    end = min(end, now.date() + timedelta(days=29))
    symbols = _codes(stock_codes)[:_MAX_HOLDINGS]
    if not symbols or start > end:
        return HoldingEarningsResults()
    path = _cache_path(config)
    snapshot = _snapshot(path, symbols, start, end, now)
    if not snapshot.pending_codes or cache_only:
        return snapshot
    priority = set(_codes(priority_codes))
    missing = sorted(snapshot.pending_codes, key=lambda symbol: (symbol not in priority, symbol))[:_MAX_PULL]
    with _LOCK:
        for completed in [key for key, job in _JOBS.items() if job.done()]:
            _JOBS.pop(completed, None)
        job = _JOBS.get(path)
        if job is None and not _JOBS:
            finnhub_key = (getattr(config, "finnhub_api_key", None) or "").strip()
            job = _JOBS[path] = _POOL.submit(_refresh, path, missing, symbols, priority, now, start, end, finnhub_key)
    if job and wait_seconds > 0:
        try:
            job.result(timeout=min(wait_seconds, 0.15))
        except (TimeoutError, OSError, ValueError):
            return snapshot
        latest = _now().astimezone(_NY)
        return _snapshot(path, symbols, start, end, latest if now <= latest <= now + timedelta(seconds=1) else now)
    return snapshot
