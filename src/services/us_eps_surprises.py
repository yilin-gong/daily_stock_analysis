"""Historical EPS consensus and actuals paired by a single provider."""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, time as day_time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from src.services import us_filing_source as cache
from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.services.us_earnings_calendar import _CalendarFetchError, _cache_path as _calendar_path, _fetch_calendar_json, earnings_symbol
from src.services.us_public_earnings import read_earnings_observations

_ET = ZoneInfo("America/New_York")
_COMPANY = "https://api.nasdaq.com/api/company/{}/earnings-surprise"
_CALENDAR = "https://api.nasdaq.com/api/calendar/earnings"
_PAGE = "https://www.nasdaq.com/market-activity/stocks/{}/earnings"
_HEADERS = {"Accept": "application/json", "User-Agent": "DailyStockAnalysis (https://github.com/ZhuLinsen/daily_stock_analysis)"}
_SEED = Path(__file__).with_name("us_eps_surprise_snapshots.json")
_TTL = 24 * 3600
_MAX_ROWS = 12
_MAX_STORED_PERIODS = 24
_MAX_PERIOD_EDITIONS = 4
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="us-eps-surprises")
_LOCK = Lock()
_JOBS: dict[tuple[Path, str], Future] = {}
_NUMERIC = re.compile(r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)")
_CURRENCY = re.compile(r"[A-Z]{3}")
_US_FORMS = {"10-Q", "10-Q/A", "10-K", "10-K/A"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _date(value: object) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else None
    except ValueError:
        return None


def _stamp(value: object) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
        return stamp.astimezone(timezone.utc) if isinstance(stamp, datetime) and stamp.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    raw = str(value).strip().replace("−", "-")
    if len(raw) > 32 or not _NUMERIC.fullmatch(raw):
        return None
    try:
        number = Decimal(raw)
        return number if number.is_finite() and abs(number) <= 1_000_000 else None
    except InvalidOperation:
        return None


def _currency(value: object) -> str | None:
    return value if isinstance(value, str) and _CURRENCY.fullmatch(value) else None


def _nasdaq_rows(symbol: str, payload: dict) -> list[dict]:
    data = payload.get("data")
    table = data.get("earningsSurpriseTable") if isinstance(data, dict) else None
    rows = table.get("rows") if isinstance(table, dict) else None
    if not isinstance(rows, list) or len(rows) > 16 or not isinstance(raw_symbol := data.get("symbol"), str):
        return []
    if earnings_symbol(raw_symbol) != symbol:
        return []
    by_period = {}
    duplicates = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        actual, estimate = _decimal(row.get("eps")), _decimal(row.get("consensusForecast"))
        if actual is None or estimate is None:
            continue
        try:
            reported = datetime.strptime(row["dateReported"], "%m/%d/%Y").date()
            period = datetime.strptime(row["fiscalQtrEnd"], "%b %Y").date().strftime("%Y-%m")
        except (KeyError, TypeError, ValueError):
            continue
        if period > reported.isoformat()[:7]:
            continue
        pct = _decimal(row.get("percentageSurprise"))
        item = {"symbol": symbol, "reported_date": reported.isoformat(), "provider_period_month": period,
                "eps_actual": float(actual), "eps_estimate": float(estimate), "eps_difference": float(actual - estimate),
                "eps_surprise_pct": float(pct) if pct is not None and estimate != 0 else None,
                "currency": _currency(row.get("currency") or data.get("currency")), "accounting_basis": "provider_unspecified"}
        if period in by_period and by_period[period] != item:
            duplicates.add(period)
        by_period[period] = item
    return sorted((item for period, item in by_period.items() if period not in duplicates),
                  key=lambda item: item["reported_date"], reverse=True)[:_MAX_ROWS]


def _day_currency(item: dict, rows: list) -> tuple[str | None, bool]:
    matches = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(symbol := row.get("symbol"), str):
            continue
        if earnings_symbol(symbol) != item["symbol"]:
            continue
        try:
            month = datetime.strptime(row["fiscalQuarterEnding"], "%b/%Y").date().strftime("%Y-%m")
        except (KeyError, TypeError, ValueError):
            continue
        if month != item["provider_period_month"]:
            continue
        raw = (row.get("eps"), row.get("epsForecast"))
        both_dollars = all(isinstance(value, str) and value.strip().startswith("$") for value in raw)
        numbers = tuple(_decimal(value.strip().removeprefix("$") if isinstance(value, str) else value) for value in raw)
        if numbers == (Decimal(str(item["eps_actual"])), Decimal(str(item["eps_estimate"]))):
            matches.add((_currency(row.get("currency") or row.get("currencyCode")), both_dollars))
    return next(iter(matches)) if len(matches) == 1 else (None, False)


def _path(db_manager) -> Path | None:
    path = cache._cache_path(db_manager)
    return path.with_name(path.name.removesuffix(".us-edgar.sqlite3") + ".us-eps-surprises.sqlite3") if path else None


def _day_rows(path: Path | None, day: str) -> list:
    def fetch():
        data = _fetch_calendar_json(_CALENDAR, {"date": day}, _HEADERS).get("data")
        raw = data.get("rows") if isinstance(data, dict) else None
        if not isinstance(raw, list) or len(raw) > 2_000:
            return cache._Observation(reason="provider_unavailable")
        fields = ("symbol", "fiscalQuarterEnding", "eps", "epsForecast", "currency", "currencyCode")
        return cache._Observation({"rows": [{f: row.get(f) for f in fields} for row in raw if isinstance(row, dict)]})

    found = cache._cached(path, f"nasdaq-day:{day}", 7 * _TTL, fetch)
    return (found.data or {}).get("rows", [])


def collect_nasdaq_eps_pairs(symbol: str, *, path: Path | None = None) -> list[dict]:
    """Fetch the provider's own pairs and verify ambiguous dollar values on its U.S. calendar."""
    started = time.monotonic()
    raw = _fetch_calendar_json(_COMPANY.format(symbol.replace(".", "-")), {}, _HEADERS)
    result = []
    for item in _nasdaq_rows(symbol, raw):
        day = date.fromisoformat(item["reported_date"])
        if day >= _now().astimezone(_ET).date() or time.monotonic() - started > 6:
            continue
        try:
            currency, dollar = _day_currency(item, _day_rows(path, item["reported_date"])) if not item["currency"] else (None, False)
        except (_CalendarFetchError, ValueError, OSError):
            currency, dollar = None, False
        if item["currency"] or currency or dollar:
            result.append({**item, "currency": item["currency"] or currency, "nasdaq_dollar_pair": dollar,
                           "observed_at": _now().isoformat(), "published_at": None,
                           "source": "nasdaq", "source_url": _PAGE.format(symbol.lower().replace(".", "-"))})
    return result


@lru_cache(maxsize=1)
def _bundled() -> dict:
    try:
        if _SEED.stat().st_size <= 256_000:
            payload = json.loads(_SEED.read_text(encoding="utf-8"))
            return payload.get("symbols", {}) if isinstance(payload, dict) else {}
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _identity(item: dict) -> tuple:
    return tuple(item.get(k) for k in ("symbol", "source", "provider_period_month", "reported_date", "currency",
                                      "nasdaq_dollar_pair", "eps_actual", "eps_estimate", "eps_surprise_pct"))


def _retain_editions(rows: list[dict]) -> list[dict]:
    by_period = defaultdict(list)
    observed = [(stamp, row) for row in rows if (stamp := _stamp(row.get("observed_at"))) is not None]
    for _, row in sorted(observed, key=lambda entry: entry[0]):
        history = by_period[row["provider_period_month"], row["source"]]
        if not history or _identity(history[-1]) != _identity(row):
            history.append(row)
    retained = []
    for period in sorted(by_period, reverse=True)[:_MAX_STORED_PERIODS]:
        history = by_period[period]
        retained.append(history[0])
        retained.extend(history[1:][-(_MAX_PERIOD_EDITIONS - 1):])
    return retained


def _refresh(path: Path, symbol: str) -> None:
    key = f"nasdaq-company:{symbol}"

    def collect():
        previous = cache._read_cache(path, key)
        old = (previous.observation.data or {}).get("items", []) if previous else []
        try:
            fresh = collect_nasdaq_eps_pairs(symbol, path=path)
        except Exception:
            return cache._Observation(reason="provider_unavailable")
        if not fresh:
            return cache._Observation(reason="provider_unavailable")
        # One revised recent forecast should not evict earlier fiscal quarters.
        rows = _retain_editions([*old, *_bundled().get(symbol, []), *fresh])
        return cache._Observation({"items": rows})

    cache._cached(path, key, _TTL, collect)


def _schedule(path: Path, symbol: str) -> bool:
    with _LOCK:
        for finished in [key for key, future in _JOBS.items() if future.done()]:
            del _JOBS[finished]
        key = path, symbol
        if key not in _JOBS and len(_JOBS) < 2:
            _JOBS[key] = _POOL.submit(_refresh, path, symbol)
        future = _JOBS.get(key)
        return future is not None and not future.done()


def _matches(item: dict, symbol: str, quarters: dict[str, list[dict]], as_of: datetime, now: datetime) -> dict | None:
    if not isinstance(item, dict) or item.get("symbol") != symbol or item.get("source") not in {"nasdaq", "finnhub"}:
        return None
    reported = _date(item.get("reported_date"))
    observed = _stamp(item.get("observed_at"))
    pair_month = item.get("provider_period_month")
    matches = quarters.get(pair_month, []) if isinstance(pair_month, str) else []
    if reported is None or observed is None or observed > as_of or observed > now or len(matches) != 1:
        return None
    q = matches[0]
    end = _date(q.get("period_end"))
    filing = q.get("filing") or {}
    if end is None or not end <= reported <= end + timedelta(days=120):
        return None
    if item.get("source") == "finnhub" and item.get("fiscal_period_end") != end.isoformat():
        return None
    filed = _date(filing.get("filed"))
    if filing.get("source_kind") == "issuer_release" and filed != reported:
        return None
    if filing.get("form") in _US_FORMS and filed is not None and not reported - timedelta(days=1) <= filed <= reported + timedelta(days=14):
        return None
    currency = _currency(item.get("currency"))
    if currency is None and item.get("nasdaq_dollar_pair") is True and q.get("verified_domestic_usd"):
        currency = "USD"
    if currency is None or currency != q.get("currency"):
        return None
    known = max(observed, datetime.combine(reported + timedelta(days=1), day_time.min, tzinfo=_ET))
    if known > as_of:
        return None
    if _decimal(item.get("eps_actual")) is None or _decimal(item.get("eps_estimate")) is None:
        return None
    return {k: item[k] for k in ("symbol", "reported_date", "published_at", "eps_actual", "eps_estimate", "eps_difference",
                                 "eps_surprise_pct", "accounting_basis", "source", "source_url")} | {
        "currency": currency, "period_end": end.isoformat(), "known_by": known.isoformat(),
    }


def _existing_finnhub_pairs(symbol: str, db_manager) -> list[dict]:
    """Reuse original same-provider pairs already saved by the holdings calendar."""
    if db_manager is None:
        return []
    location = cache._cache_path(db_manager)
    if location is None:
        return []
    holdings_path = _calendar_path(SimpleNamespace(database_path=location.with_name(location.name.removesuffix(".us-edgar.sqlite3"))))
    saved = read_earnings_observations(holdings_path, [f"holding-results:{symbol}"], stale_for=7 * _TTL)
    payload = saved.get(f"holding-results:{symbol}", (0, {}))[1]
    observed_at = _stamp(payload.get("checked_at"))
    if observed_at is None:
        return []
    result = []
    for row in payload.get("rows", []):
        if row.get("source") != "finnhub" or row.get("symbol") != symbol or not _currency(row.get("currency")):
            continue
        actual, estimate = _decimal(row.get("eps_actual")), _decimal(row.get("eps_consensus"))
        reported, end = _date(row.get("report_date")), _date(row.get("fiscal_period_end"))
        if actual is None or estimate is None or reported is None or end is None:
            continue
        surprise = (actual - estimate) / abs(estimate) * 100 if estimate else None
        if surprise is not None and abs(surprise) > 1_000_000:
            surprise = None
        result.append({"symbol": symbol, "source": "finnhub", "source_url": "https://finnhub.io/docs/api/earnings-calendar",
                       "reported_date": row["report_date"], "published_at": None,
                       "observed_at": observed_at.isoformat(), "fiscal_period_end": end.isoformat(),
                       "provider_period_month": end.isoformat()[:7], "eps_actual": float(actual), "eps_estimate": float(estimate),
                       "eps_difference": float(actual - estimate), "eps_surprise_pct": float(surprise) if surprise is not None else None,
                       "currency": row["currency"], "accounting_basis": "adjusted"})
    return result


def get_us_eps_surprises(
    symbol: str, *, as_of: datetime, quarters: list[dict], db_manager=None, exclude_periods=(), live: bool = False,
) -> dict:
    """Return verified pairs for previously established exact issuer fiscal periods."""
    code = alpaca_volume_symbol(symbol)
    now = _now()
    cutoff = _stamp(as_of)
    result = {"symbol": code or symbol, "status": "unavailable", "reason": "no_verified_pairs", "items": [],
              "source_fetched_at": None, "pending_periods": []}
    if not code or cutoff is None or cutoff > now or not quarters:
        return result
    domestic_usd = any(q.get("currency") == "USD" and q.get("accounting_basis") == "us_gaap"
                       and (q.get("filing") or {}).get("form") in _US_FORMS for q in quarters)
    candidates: dict[str, list[dict]] = {}
    excluded = set(exclude_periods)
    for q in quarters[:_MAX_ROWS]:
        if (end := _date(q.get("period_end"))) is None:
            continue
        # Include excluded periods so they cannot hide an ambiguous same-month match.
        candidates.setdefault(end.isoformat()[:7], []).append({**q, "verified_domestic_usd": domestic_usd})
    if not any(q["period_end"] not in excluded for month in candidates.values() for q in month):
        return result
    path = _path(db_manager)
    saved = cache._read_cache(path, f"nasdaq-company:{code}")
    cached = (saved.observation.data or {}).get("items", []) if saved else []
    fallbacks = _existing_finnhub_pairs(code, db_manager)
    evaluation_time = _now()
    if live:
        cutoff = evaluation_time
    paired = {}
    for item in (*_bundled().get(code, []), *cached, *fallbacks):
        match = _matches(item, code, candidates, cutoff, evaluation_time)
        if not match or match["period_end"] in excluded:
            continue
        end, observed = match["period_end"], _stamp(item["observed_at"])
        if end not in paired or (match["source"] == paired[end][1]["source"] and observed >= paired[end][0]):
            paired[end] = observed, match
    items = [row for _, row in sorted(paired.values(), key=lambda pair: pair[1]["period_end"], reverse=True)]
    unambiguous = {month[0]["period_end"] for month in candidates.values()
                   if len(month) == 1 and _currency(month[0].get("currency"))}
    recent_needed = ({q.get("period_end") for q in quarters[:4]} & unambiguous) - set(paired) - excluded
    pending = bool(live and path and recent_needed and (saved is None or saved.expires <= time.time()) and _schedule(path, code))
    if pending:
        result["pending_periods"] = sorted(recent_needed)
    if not items:
        return {**result, "status": "pending", "reason": "source_pending"} if pending else result
    return {**result, "items": items, "status": "available", "reason": None,
            "source_fetched_at": min(observed for observed, _ in paired.values()).isoformat()}
