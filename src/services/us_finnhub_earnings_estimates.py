"""Point-in-time EPS and revenue estimates from Finnhub's free earnings calendar."""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, time as clock, timedelta, timezone
from pathlib import Path
import re
from threading import Lock
from time import time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from data_provider.us_index_mapping import is_us_stock_code
from src.core.trading_calendar import get_trading_session_close, get_trading_session_open
from src.services.us_earnings_calendar import _cache_path as calendar_path
from src.services.us_earnings_calendar import _fetch_calendar_json, earnings_symbol, get_us_earnings_calendar
from src.services.us_earnings_results import _FINNHUB, _FINNHUB_SOURCE, _finnhub_rows
from src.services.us_filing_source import _cache_path as filing_path
from src.services.us_public_earnings import claim_earnings_refresh, read_earnings_observations, write_earnings_observations
from src.services.us_quarterly_earnings import _date, _instant, _number

_NY = ZoneInfo("America/New_York")
_DAY = 86400
_WINDOW = timedelta(days=29)
_ARCHIVE_DAYS = 32
_ARCHIVE_TTL = 33 * _DAY
_NAMESPACE = "finnhub-analyst:v1"
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="finnhub-analyst")
_LOCK = Lock()
_JOBS: dict[Path, Future] = {}
_CURRENCY = re.compile(r"[A-Z]{3}")
_FISCAL_LABEL = re.compile(r"FY(\d{4}) Q([1-4])")
_METRICS = ("eps", "revenue")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _slot(local: datetime) -> int:
    # Take one common edition during the day and one after U.S. earnings often settle.
    return local.date().toordinal() * 2 + int(local.time() >= clock(20, 30))


def _row_key(code: str, slot: int) -> str:
    return f"{_NAMESPACE}:{code}:{slot}"


def _attempt_key(slot: int) -> str:
    return f"{_NAMESPACE}:attempt:{slot}"


def _read(path: Path, code: str, cutoff: datetime) -> list[tuple[datetime, list]]:
    day = cutoff.date()
    slot = _slot(cutoff)
    keys = [_row_key(code, item) for item in range(slot - 2 * _ARCHIVE_DAYS + 1, slot + 1)]
    keys.append(f"holding-results:{code}")
    snapshots = read_earnings_observations(path, keys, stale_for=7 * _DAY)
    editions = []
    for _, payload in snapshots.values():
        if not isinstance(payload, dict):
            continue
        observed = _instant(payload.get("checked_at"))
        rows = payload.get("rows")
        if (observed and day - timedelta(days=_ARCHIVE_DAYS) <= observed.astimezone(_NY).date()
                and observed <= cutoff and isinstance(rows, list)):
            editions.append((observed.astimezone(_NY), rows))
    return sorted(editions, key=lambda edition: edition[0], reverse=True)


def _fetch(key: str, market_date: date) -> dict[str, list[dict]] | None:
    start, end = market_date - _WINDOW, market_date + _WINDOW
    payload = _fetch_calendar_json(
        _FINNHUB, {"from": start.isoformat(), "to": end.isoformat(), "international": "false"},
        {"Accept": "application/json", "X-Finnhub-Token": key},
    )
    raw = payload.get("earningsCalendar")
    if not isinstance(raw, list) or len(raw) > 5000:
        return None
    symbols = {
        code for item in raw if isinstance(item, dict) and isinstance(item.get("symbol"), str)
        and is_us_stock_code(code := earnings_symbol(item["symbol"]))
    }
    return _finnhub_rows(payload, symbols, start, end)


def _refresh(path: Path, key: str, market_date: date, slot: int) -> None:
    attempt = _attempt_key(slot)
    lease_key = f"lease:{attempt}"
    lease = claim_earnings_refresh(path, lease_key, 90)
    if lease is None or attempt in read_earnings_observations(path, [attempt]):
        return
    try:
        result = _fetch(key, market_date)
    except Exception:
        # Provider errors can wrap confidential request headers. Do not log them.
        result = None
    stamp = _now().isoformat()
    expires = time() + _ARCHIVE_TTL
    observations = {attempt: (time() + 2 * _DAY, {"checked_at": stamp, "available": result is not None})}
    for code, rows in (result or {}).items():
        forecasts = [row for row in rows if any(row.get(f"{metric}_consensus") is not None for metric in _METRICS)]
        if forecasts:
            observations[_row_key(code, slot)] = (expires, {"checked_at": stamp, "rows": forecasts})
    write_earnings_observations(path, observations, release=(lease_key, lease))


def _schedule(path: Path, key: str, cutoff: datetime) -> bool:
    slot = _slot(cutoff)
    if _attempt_key(slot) in read_earnings_observations(path, [_attempt_key(slot)]):
        return False
    with _LOCK:
        for completed in [location for location, job in _JOBS.items() if job.done()]:
            del _JOBS[completed]
        if path not in _JOBS and not _JOBS:
            _JOBS[path] = _POOL.submit(_refresh, path, key, cutoff.date(), slot)
        return path in _JOBS


def _label(row: dict) -> tuple[int, int] | None:
    label = row.get("reference_period")
    match = _FISCAL_LABEL.fullmatch(label) if isinstance(label, str) else None
    return tuple(map(int, match.groups())) if match else None


def _quarter_key(quarter: dict) -> tuple[int | None, int | None]:
    return quarter.get("fiscal_year"), quarter.get("fiscal_quarter")


def _alpha_schedule(config, code: str, cutoff: datetime) -> dict:
    alpha = get_us_earnings_calendar(config=config, now=cutoff, cache_only=True)
    observed = _instant(alpha.fetched_at)
    if observed is None or not timedelta() <= cutoff - observed <= timedelta(days=3):
        return {}
    return {
        event.report_date: (event.fiscal_date_ending, event.currency, observed)
        for event in alpha.events if earnings_symbol(event.symbol) == code and event.fiscal_date_ending
    }


def _period(
    row: dict, day: date, quarters: list[dict], latest: date | None, alpha: dict,
) -> tuple[date, dict, str, datetime | None] | None:
    supplied_end = _date(row.get("fiscal_period_end"))
    label = _label(row)
    exact = [quarter for quarter in quarters if (end := _date(quarter.get("period_end")))
             and end <= day <= end + timedelta(days=120)
             and (end == supplied_end if supplied_end else label and _quarter_key(quarter) == label)]
    if exact:
        if len(exact) != 1 or (label and all(_quarter_key(exact[0])) and _quarter_key(exact[0]) != label):
            return None
        return _date(exact[0]["period_end"]), exact[0], "verified", None
    # Do not interpret the provider's fiscal quarter number as a calendar month.
    # Alpha's exact issuer and report date can supply its own documented period end.
    fallback, _, observed = alpha.get(day, (None, None, None))
    end = supplied_end or fallback
    if end is None or not end <= day <= end + timedelta(days=120):
        return None
    if latest and end <= latest:
        return None
    return end, {}, "provider", observed if supplied_end is None else None


def _currency(value) -> str | None:
    return value if isinstance(value, str) and _CURRENCY.fullmatch(value) else None


def _amount(row: dict, metric: str, field: str) -> int | float | None:
    amount = _number(row.get(f"{metric}_{field}"))
    if amount is None or (metric == "revenue" and amount < 0):
        return None
    return amount


def _quarter_known(quarter: dict) -> datetime | None:
    filing = quarter.get("filing") or {}
    issued = _instant(filing.get("known_by")) or _instant(filing.get("published_at")) or _instant(filing.get("accepted_at"))
    day = _date(filing.get("filed"))
    return issued or (datetime.combine(day + timedelta(days=1), clock(), tzinfo=_NY) if day else None)


def _released(day: date, phase: str, observed: datetime, quarter: dict) -> bool:
    if day != observed.date():
        return day < observed.date()
    filing = quarter.get("filing") or {}
    published = _instant(filing.get("published_at")) or _instant(filing.get("accepted_at"))
    if published and published.astimezone(_NY).date() == day and published <= observed:
        return True
    if phase == "after_close":
        boundary = get_trading_session_close("us", day)
    elif phase in ("before_open", "during_session"):
        boundary = get_trading_session_open("us", day)
    else:
        boundary = None
    return boundary is not None and observed >= boundary


def _estimates(code: str, editions: list, cutoff: datetime, quarters: list[dict], alpha: dict, excluded: set) -> list[dict]:
    results = defaultdict(list)
    quarters = [row for row in quarters if (_quarter_known(row) or cutoff) <= cutoff]
    latest = max((end for item in quarters if (end := _date(item.get("period_end")))), default=None)
    usd_evidence = min((known for quarter in quarters if quarter.get("currency") == "USD"
                        and quarter.get("accounting_basis") == "us_gaap" and (known := _quarter_known(quarter))
                        and (quarter.get("filing") or {}).get("form") in {"10-Q", "10-K", "10-Q/A", "10-K/A"}), default=None)
    for observed, rows in editions:
        for row in rows:
            if not isinstance(row, dict) or row.get("symbol") != code or row.get("source") != "finnhub":
                continue
            day = _date(row.get("report_date"))
            if not day or not cutoff.date() - _WINDOW <= day <= cutoff.date() + _WINDOW:
                continue
            fiscal_period = _period(row, day, quarters, latest, alpha)
            if not fiscal_period:
                continue
            end, quarter, period_basis, proof_at = fiscal_period
            if end.isoformat() in excluded:
                continue
            currency = _currency(row.get("currency"))
            alpha_currency = alpha.get(day, (None, None, None))[1]
            currency_proof = None
            if currency is None and usd_evidence and alpha_currency in (None, "USD") and quarter.get("currency") in (None, "USD"):
                currency = "USD"
                currency_proof = usd_evidence
            if currency is None:
                continue
            phase = row.get("time_of_day", "unknown")
            has_actual = any(_amount(row, metric, "actual") is not None for metric in _METRICS)
            released = _released(day, phase, observed, quarter) if has_actual else False
            upcoming = (latest is None or end > latest) and day >= cutoff.date() and not released
            if day > cutoff.date() and not upcoming:
                continue
            known = max(stamp for stamp in (observed, proof_at, _quarter_known(quarter), currency_proof) if stamp)
            for metric in _METRICS:
                estimate = _amount(row, metric, "consensus")
                if estimate is None or (metric == "revenue" and estimate == 0):
                    continue
                record = {
                    "symbol": code, "period_end": end.isoformat(), "period_end_basis": period_basis,
                    "report_date": day.isoformat(), "known_by": known.astimezone(timezone.utc).isoformat(),
                    "currency": currency, "metric": metric, "basis": "adjusted", "source": "finnhub",
                    "source_url": _FINNHUB_SOURCE, "estimate": estimate, "is_upcoming": upcoming,
                }
                if period_basis == "verified":
                    record.update(fiscal_year=quarter.get("fiscal_year"), fiscal_quarter=quarter.get("fiscal_quarter"))
                if released and (actual := _amount(row, metric, "actual")) is not None:
                    record["actual"] = actual
                count = row.get(f"{metric}_count")
                if type(count) is int and 0 < count <= 10_000:
                    record["analyst_count"] = count
                results[(end, metric)].append((observed, record))
    output = []
    for choices in results.values():
        newest = max(observed for observed, _ in choices)
        edition = [record for observed, record in choices if observed == newest]
        if all(record == edition[0] for record in edition):
            selected = edition[0]
            output.append(selected)
            if selected["is_upcoming"] or "actual" in selected:
                continue
            earlier_pairs = [(observed, record) for observed, record in choices if "actual" in record
                             and all(record[key] == selected[key] for key in ("estimate", "currency", "report_date"))]
            if earlier_pairs:
                last_pair = max(observed for observed, _ in earlier_pairs)
                pairs = [record for observed, record in earlier_pairs if observed == last_pair]
                if all(record == pairs[0] for record in pairs):
                    output.append(pairs[0])
    return sorted(output, key=lambda row: (row["period_end"], row["metric"]))


def _missing_quarters(rows: list[dict], quarters: list[dict], market_date: date, excluded: set) -> set[str]:
    pairs = defaultdict(set)
    for row in rows:
        if "actual" in row:
            pairs[row["period_end"]].add(row["metric"])
    pending = set()
    for quarter in quarters:
        end = quarter.get("period_end")
        day = _date((quarter.get("filing") or {}).get("filed"))
        if _date(end) and end not in excluded and day and market_date - _WINDOW <= day <= market_date:
            if not all(metric in pairs[end] for metric in _METRICS):
                pending.add(end)
    return pending


def get_finnhub_earnings_estimates(
    symbol: str, *, as_of: datetime, quarters: list[dict], db_manager=None, live: bool = False,
    exclude_periods=(), config=None,
) -> tuple[list[dict], set[str]]:
    """Read dated provider editions, optionally queueing a shared calendar request."""
    code = earnings_symbol(symbol) if isinstance(symbol, str) else ""
    cutoff = _instant(as_of)
    if cutoff is None or not is_us_stock_code(code):
        return [], set()
    if config is None:
        from src.config import get_config
        config = get_config()
    if db_manager is not None:
        location = filing_path(db_manager)
        if location is None:
            return [], set()
        database = location.with_name(location.name.removesuffix(".us-edgar.sqlite3"))
        calendar_config = SimpleNamespace(database_path=database, alphavantage_api_key=getattr(config, "alphavantage_api_key", None))
    else:
        calendar_config = config
    cutoff = cutoff.astimezone(_NY)
    path = calendar_path(calendar_config)
    editions = _read(path, code, cutoff)
    alpha = _alpha_schedule(calendar_config, code, cutoff) if editions else {}
    excluded = set(exclude_periods)
    rows = _estimates(code, editions, cutoff, quarters, alpha, excluded)
    key = (getattr(config, "finnhub_api_key", None) or "").strip()
    if not live or not key or _slot(cutoff) != _slot(_now().astimezone(_NY)):
        return rows, set()
    upcoming = defaultdict(set)
    for row in rows:
        if row["is_upcoming"]:
            upcoming[row["period_end"]].add(row["metric"])
    pending = _missing_quarters(rows, quarters, cutoff.date(), excluded)
    if not any(all(metric in metrics for metric in _METRICS) for metrics in upcoming.values()):
        pending.add("forward")
    if pending and _schedule(path, key, cutoff):
        return rows, pending
    return rows, set()
