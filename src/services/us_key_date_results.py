"""Period-matched, publicly reported macro data from BLS time series."""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from threading import Lock

import requests

from src.services.us_earnings_calendar import _cache_path
from src.services.us_public_earnings import (
    claim_earnings_refresh, read_earnings_observations, write_earnings_observations,
)

logger = logging.getLogger(__name__)
_SERIES = {
    "employment": ("CES0000000001", "LNS14000000"),
    "cpi": ("CUSR0000SA0", "CUUR0000SA0"),
}
_API = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bls-results")
_LOCK = Lock()
_JOBS: dict[Path, Future] = {}


@dataclass
class BlsResults:
    by_period: dict[tuple[str, str], list[dict]] = field(default_factory=dict)
    refresh_pending: bool = False


def _period(period: str, back: int) -> str:
    month = date.fromisoformat(period + "-01")
    year, m = divmod(month.year * 12 + month.month - 1 - back, 12)
    return f"{year:04d}-{m+1:02d}"


def _series(series_id: str, month: str) -> dict[str, Decimal]:
    years = {"startyear": _period(month, 13)[:4], "endyear": month[:4]}
    response = requests.get(_API + series_id, params=years, timeout=(2, 4))
    response.raise_for_status()
    body = response.json()
    if body.get("status") != "REQUEST_SUCCEEDED":
        raise ValueError("BLS series unavailable")
    values = {}
    for series in body.get("Results", {}).get("series", []):
        if series.get("seriesID") != series_id:
            continue
        for row in series.get("data", []):
            period = str(row.get("period", ""))
            if not re.fullmatch(r"M(?:0[1-9]|1[0-2])", period) or not re.fullmatch(r"\d{4}", str(row.get("year", ""))):
                continue
            try:
                number = Decimal(str(row.get("value")))
            except InvalidOperation:
                continue
            if number.is_finite() and number >= 0:
                values[f"{row['year']}-{period[1:]}"] = number
    return values


def _number(key: str, series: dict[str, Decimal], month: str):
    current = series.get(month)
    if current is None:
        return None
    if key == "unemployment_rate":
        return float(current)
    compare = series.get(_period(month, 12 if key == "cpi_yoy" else 1))
    if compare is None:
        return None
    if key == "nonfarm_payroll_change":
        return int(1000 * (current - compare))  # CES levels are in thousands of jobs.
    if compare == 0:
        return None
    change = (current / compare - 1) * 100
    return float(change.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _fetch(kind: str, month: str) -> list[dict]:
    keys = ("nonfarm_payroll_change", "unemployment_rate") if kind == "employment" else ("cpi_mom", "cpi_yoy")
    prior_month = _period(month, 1)
    metrics = []
    for key, series_id in zip(keys, _SERIES[kind]):
        try:
            series = _series(series_id, month)
        except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
            logger.debug("BLS series %s unavailable (%s)", series_id, type(exc).__name__)
            continue
        value = _number(key, series, month)
        if value is not None:
            metrics.append({
                "key": key, "actual": value, "previous": _number(key, series, prior_month),
                "unit": "jobs" if key == "nonfarm_payroll_change" else "percent",
                "reference_period": month, "previous_reference_period": prior_month,
                "source_url": "https://data.bls.gov/timeseries/" + series_id,
            })
    return metrics


def _key(kind: str, month: str) -> str:
    return f"bls-results-v1:{kind}:{month}"


def _refresh(path: Path, periods: list[tuple[str, str]]) -> None:
    for kind, month in periods:
        key = _key(kind, month)
        lease_key = "lease:" + key
        token = claim_earnings_refresh(path, lease_key, 60)
        if token is None:
            continue
        try:
            # Another process may have refreshed while this task was queued.
            if read_earnings_observations(path, [key, "retry:" + key]):
                continue
            metrics = _fetch(kind, month)
            rows = {}
            if metrics:
                # Preserve individually verified observations if one series is temporarily down.
                stored = read_earnings_observations(path, [key], stale_for=7 * 86400)
                old = stored.get(key, (0, {}))[1].get("metrics", [])
                merged = {row["key"]: row for row in [*old, *metrics]}
                ttl = 6 * 3600 if len(metrics) == 2 else 900
                rows[key] = (time.time() + ttl, {"metrics": list(merged.values())})
            else:
                rows["retry:" + key] = (time.time() + 900, {})
            write_earnings_observations(path, rows, release=(lease_key, token))
        finally:
            write_earnings_observations(path, {}, release=(lease_key, token))


def get_bls_release_results(reference_periods, *, config, now: datetime, cache_only: bool = False) -> BlsResults:
    """Called only with releases whose verified scheduled time has already elapsed."""
    periods = list(dict.fromkeys(
        (kind, month) for kind, month in reference_periods if kind in _SERIES
        and isinstance(month, str) and re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", month)
        and month <= now.strftime("%Y-%m")
    ))[:8]
    if not periods:
        return BlsResults()
    path = _cache_path(config)
    keys = [_key(*period) for period in periods]
    cached = read_earnings_observations(path, keys, stale_for=7 * 86400)
    retry = read_earnings_observations(path, ["retry:" + key for key in keys])
    result = BlsResults()
    missing = []
    stamp = time.time()
    for period, key in zip(periods, keys):
        expires, payload = cached.get(key, (0, {}))
        if isinstance(payload.get("metrics"), list):
            result.by_period[period] = payload["metrics"]
        if expires <= stamp and "retry:" + key not in retry:
            missing.append(period)
    if missing and not cache_only:
        with _LOCK:
            for db in [db for db, future in _JOBS.items() if future.done()]:
                del _JOBS[db]
            if path not in _JOBS and len(_JOBS) < 2:
                _JOBS[path] = _POOL.submit(_refresh, path, missing)
            result.refresh_pending = path in _JOBS
    return result
