"""Quota-bounded Alpha Vantage earnings forecasts with an observed-as-of cutoff."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from time import monotonic, time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from zoneinfo import ZoneInfo

from src.services.us_earnings_calendar import _NoRedirect, _notice_reason
from src.services.us_filing_source import _cache_path, _ticker
from src.services.us_public_earnings import claim_earnings_refresh, read_earnings_observations, write_earnings_observations
from src.services.us_quarterly_earnings import _date, _instant

_API = "https://www.alphavantage.co/query"
_SOURCE = "https://www.alphavantage.co/documentation/#earnings-estimates"
_HISTORY_SOURCE = "https://www.alphavantage.co/documentation/#earnings"
_NY = ZoneInfo("America/New_York")
_METRICS = ("eps", "revenue")
_MAX_FORECAST_HORIZON = timedelta(days=185)
_MAX_FORWARD_AGE = timedelta(days=7)
_MAX_BODY = 192 * 1024
_DAILY_CALLS = 6
_DAY = 86_400
_ARCHIVE_TTL = 4 * 366 * _DAY
_RETRY_TTL = _DAY // 2
_PACE_KEY = "lease:alpha-estimates:v1:pace"
_BACKOFF_KEY = "alpha-estimates:v1:backoff"
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="alpha-earnings-estimates")
_LOCK = Lock()
_JOBS: dict[tuple[Path, str], Future] = {}
_MONEY = re.compile(r"[+-]?\d{1,15}(?:\.\d{1,10})?", re.ASCII)
_CURRENCY = re.compile(r"[A-Z]{3}")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _amount(value):
    text = str(value)
    if not _MONEY.fullmatch(text):
        return None
    try:
        amount = Decimal(text)
        return int(amount) if amount == amount.to_integral_value() else float(amount)
    except (InvalidOperation, ValueError, OverflowError):
        return None


def _count(value) -> int | None:
    count = _amount(value)
    return count if type(count) is int and 0 <= count <= 10_000 else None


def _metric(raw: dict, metric: str) -> dict | None:
    prefix = f"{metric}_estimate_"
    average = _amount(raw.get(prefix + "average"))
    if average is None or (metric == "revenue" and average <= 0):
        return None
    result = {"metric": metric, "estimate": average}
    count = _count(raw.get(prefix + "analyst_count"))
    if count is not None:
        result["analyst_count"] = count
    high, low = (_amount(raw.get(prefix + name)) for name in ("high", "low"))
    if high is not None and low is not None and low <= average <= high and (metric != "revenue" or low > 0):
        result.update(estimate_low=low, estimate_high=high)
    if metric == "eps":
        revisions = {}
        for days in (7, 30):
            counts = {direction: count for direction in ("up", "down") if
                      (count := _count(raw.get(f"{prefix}revision_{direction}_trailing_{days}_days"))) is not None}
            if counts:
                revisions[str(days)] = counts
        if revisions:
            result["revision_counts"] = revisions
        averages = {str(days): value for days in (7, 30, 60, 90) if
                    (value := _amount(raw.get(f"{prefix}average_{days}_days_ago"))) is not None}
        if averages:
            result["prior_estimates"] = averages
    return result


def _parse(document: dict, symbol: str, observed: datetime) -> list[dict]:
    rows = document.get("estimates")
    if _ticker(document.get("symbol")) != symbol or not isinstance(rows, list) or len(rows) > 100:
        return []
    day = observed.astimezone(_NY).date()
    known_by = observed.isoformat()
    source_currency = document.get("currency")
    candidates = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("horizon") != "fiscal quarter":
            continue
        end = _date(row.get("date"))
        # Older quarters returned by the endpoint do not carry an observation date.
        if end is None or not day <= end <= day + _MAX_FORECAST_HORIZON:
            continue
        currency = row.get("currency") or source_currency
        if currency is not None and (not isinstance(currency, str) or not _CURRENCY.fullmatch(currency)
                                     or source_currency not in (None, currency)):
            continue
        for metric in _METRICS:
            values = _metric(row, metric)
            if values is None:
                continue
            key = end, metric
            observation = {**values, "period_end": end.isoformat(), "currency": currency, "known_by": known_by}
            if candidates.setdefault(key, observation) != observation:
                candidates[key] = None
    return [observation for observation in candidates.values() if observation is not None]


def _parse_pairs(document: dict, symbol: str, observed: datetime) -> list[dict]:
    rows = document.get("quarterlyEarnings")
    if _ticker(document.get("symbol")) != symbol or not isinstance(rows, list) or len(rows) > 200:
        return []
    candidates = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        end, report = _date(row.get("fiscalDateEnding")), _date(row.get("reportedDate"))
        actual, estimate = _amount(row.get("reportedEPS")), _amount(row.get("estimatedEPS"))
        if (not end or not report or not 0 < (report - end).days <= 120
                or report >= observed.astimezone(_NY).date() or actual is None or estimate is None):
            continue
        values = {"period_end": end.isoformat(), "metric": "eps", "report_date": report.isoformat(),
                  "actual": actual, "estimate": estimate, "known_by": observed.isoformat()}
        if candidates.setdefault(end, values) != values:
            candidates[end] = None
    return [row for _, row in sorted(candidates.items(), reverse=True)[:24] if row is not None]


def _request(symbol: str, api_key: str, *, history: bool = False) -> tuple[list[dict], str | None]:
    function = "EARNINGS" if history else "EARNINGS_ESTIMATES"
    query = urlencode({"function": function, "symbol": symbol, "apikey": api_key})
    request = Request(f"{_API}?{query}", headers={"Accept": "application/json", "Accept-Encoding": "identity"})
    deadline = monotonic() + 7
    try:
        with build_opener(_NoRedirect()).open(request, timeout=3.0) as response:
            if response.status != 200:
                return [], "transport"
            body = bytearray()
            while monotonic() < deadline:
                chunk = response.read1(16_384)
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > _MAX_BODY:
                    return [], "invalid_response"
            else:
                return [], "transport"
        payload = json.loads(body)
        if not isinstance(payload, dict):
            return [], "invalid_response"
        if any(field in payload for field in ("Note", "Information", "Error Message")):
            return [], _notice_reason(body.decode("utf-8"))
        parser = _parse_pairs if history else _parse
        return parser(payload, symbol, _now()), None
    except HTTPError as exc:
        exc.close()
        return [], {429: "quota", 401: "authorization", 403: "authorization"}.get(exc.code, "transport")
    except (HTTPException, URLError, OSError, ValueError, RecursionError):
        return [], "transport"


def _keys(symbol: str, *, history: bool = False) -> tuple[str, str]:
    kind = "history" if history else "forecast"
    return f"alpha-estimates:v1:{kind}:{symbol}", f"alpha-estimates:v1:attempt:{kind}:{symbol}"


def _editions(old: list[dict], new: list[dict]) -> list[dict]:
    grouped = defaultdict(list)
    for row in sorted(old + new, key=lambda value: value["known_by"]):
        history = grouped[row["period_end"], row["metric"]]
        fields = {key: value for key, value in row.items() if key != "known_by"}
        if not history or fields != {key: value for key, value in history[-1].items() if key != "known_by"}:
            history.append(row)
    keys = sorted(grouped, reverse=True)[:48]
    return [row for key in keys for row in [grouped[key][0], *grouped[key][1:][-3:]]]


def _collect(path: Path, symbol: str, api_key: str, history: bool) -> None:
    key, attempt = _keys(symbol, history=history)
    old = read_earnings_observations(path, [key]).get(key, (None, {}))[1].get("rows", [])
    rows, reason = _request(symbol, api_key, history=history)
    now = time()
    updates = {attempt: (now + _RETRY_TTL, {})}
    if reason in {"quota", "authorization"}:
        updates[_BACKOFF_KEY] = (now + _RETRY_TTL, {})
    if rows:
        updates[key] = (now + _ARCHIVE_TTL, {"rows": _editions(old, rows)})
    write_earnings_observations(path, updates)


def _schedule(path: Path, symbol: str, api_key: str, local_day: str, *, history: bool = False) -> Future | None:
    key, attempt = _keys(symbol, history=history)
    scope = path, key
    with _LOCK:
        for done in [item for item, job in _JOBS.items() if job.done()]:
            del _JOBS[done]
        if scope in _JOBS:
            return _JOBS[scope]
        if _JOBS or read_earnings_observations(path, [attempt, _BACKOFF_KEY]):
            return None
        if claim_earnings_refresh(path, _PACE_KEY, 180) is None:
            return None
        if not any(claim_earnings_refresh(path, f"lease:alpha-estimates:v1:{local_day}:{slot}", 2 * _DAY)
                   for slot in range(_DAILY_CALLS)):
            return None
        _JOBS[scope] = _POOL.submit(_collect, path, symbol, api_key, history)
        return _JOBS[scope]


def _anchors(quarters, cutoff: datetime) -> dict:
    result = {}
    for quarter in quarters:
        if not isinstance(quarter, dict) or not (end := _date(quarter.get("period_end"))):
            continue
        currency, filing = quarter.get("currency"), quarter.get("filing")
        if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency) or not isinstance(filing, dict):
            continue
        form, url, filed = filing.get("form"), filing.get("url"), _date(filing.get("filed"))
        known = _instant(filing.get("known_by") or filing.get("accepted_at"))
        if (form not in ("10-Q", "10-Q/A", "10-K", "10-K/A", "20-F", "20-F/A", "6-K")
                or not isinstance(url, str) or not url.startswith("https://www.sec.gov/Archives/edgar/data/")
                or not filed or not known or not end <= filed <= cutoff.astimezone(_NY).date() or known > cutoff):
            continue
        domestic_usd = currency == "USD" and form.startswith("10-") and quarter.get("accounting_basis") == "us_gaap"
        value = currency, domestic_usd, filed
        if result.setdefault(end, value) != value:
            result[end] = None
    return {end: proof for end, proof in result.items() if proof is not None}


def _visible(rows: list[dict], symbol: str, anchors: dict, cutoff: datetime) -> list[dict]:
    today = cutoff.astimezone(_NY).date()
    latest = max(anchors)
    visible = {}
    for row in rows:
        end, known = _date(row.get("period_end")), _instant(row.get("known_by"))
        if end is None or known is None or known > cutoff:
            continue
        pair = row.get("actual") is not None
        is_upcoming = not pair and end not in anchors
        if is_upcoming and (not latest < end or not today <= end <= today + _MAX_FORECAST_HORIZON
                            or not 45 <= (end - latest).days <= _MAX_FORECAST_HORIZON.days
                            or cutoff - known > _MAX_FORWARD_AGE):
            continue
        anchor = anchors.get(latest if is_upcoming else end)
        if anchor is None:
            continue
        currency, domestic_usd, filed = anchor
        if pair:
            report = _date(row.get("report_date"))
            if not domestic_usd or not report or not -30 <= (report - filed).days <= 14:
                continue
        elif (known.astimezone(_NY).date() > end
              or not (row.get("currency") == currency or (row.get("currency") is None and domestic_usd))):
            continue
        key = end, row["metric"], pair
        previous = visible.get(key)
        if previous is None or known > _instant(previous["known_by"]):
            visible[key] = {**row, "currency": currency, "symbol": symbol, "basis": "provider_comparable",
                            "source": "Alpha Vantage", "source_url": _HISTORY_SOURCE if pair else _SOURCE,
                            "actual": row.get("actual"), "is_upcoming": is_upcoming}
    upcoming = sorted({end for (end, _, _), row in visible.items() if row["is_upcoming"]})[:2]
    return [row for (end, _, _), row in sorted(visible.items(), reverse=True) if not row["is_upcoming"] or end in upcoming]


def read_alpha_vantage_earnings_estimates(
    symbol: str, *, as_of: datetime, db_manager=None, quarters=(), live: bool = False, config=None, missing_metrics=None,
    refresh_forward: bool = True,
) -> tuple[list[dict], set[str]]:
    """Return cached forecasts and a forward pending marker for an actual queued refresh.

    There is no provider observation timestamp for historical rows. Only our
    own observations made by the quarter-end qualify after a company reports.
    """
    code, cutoff, now = _ticker(symbol), _instant(as_of), _now()
    if not code or cutoff is None or cutoff > now:
        return [], set()
    anchors = _anchors(quarters, now if live else cutoff)
    if not anchors:
        return [], set()
    db_path = _cache_path(db_manager)
    if db_path is None:
        return [], set()
    path = db_path.with_name(db_path.name.removesuffix(".us-edgar.sqlite3") + ".us-alpha-earnings-estimates.sqlite3")
    keys = [_keys(code, history=history)[0] for history in (False, True)]
    rows = [row for _, snapshot in read_earnings_observations(path, keys).values() for row in snapshot.get("rows", [])]
    visible = _visible(rows, code, anchors, now if live else cutoff)
    local_day = now.astimezone(_NY).date()
    missing_forward = refresh_forward and (missing_metrics is None or "forward" in missing_metrics or any(
        isinstance(item, tuple) and len(item) == 2 and item[0] == "forward" for item in missing_metrics or ()
    ))
    paired_periods = {row["period_end"] for row in visible if row.get("actual") is not None}
    missing_history = {item[0] for item in missing_metrics or () if isinstance(item, tuple) and len(item) == 2
                       and item[1] == "eps" and item[0] not in paired_periods
                       and anchors.get(_date(item[0]), (None, False))[1]}
    latest = max(anchors)
    if (not live or not (missing_forward or missing_history) or not anchors[latest][1]
            or not 0 <= (local_day - latest).days <= 185):
        return visible, set()
    if config is None:
        from src.config import get_config

        config = get_config()
    api_key = (getattr(config, "alphavantage_api_key", None) or "").strip()
    if not api_key:
        return visible, set()
    job = _schedule(path, code, api_key, local_day.isoformat()) if missing_forward else None
    pending = {"forward"}
    if job is None and missing_history:
        job = _schedule(path, code, api_key, local_day.isoformat(), history=True)
        pending = missing_history
    if job is None:
        return visible, set()
    if not job.done():
        return visible, pending
    rows = [row for _, snapshot in read_earnings_observations(path, keys).values() for row in snapshot.get("rows", [])]
    return _visible(rows, code, anchors, _now()), set()
