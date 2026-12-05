"""Shared, daily Alpha Vantage earnings calendar for tracked US equities."""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import sqlite3
import time
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

from data_provider.us_index_mapping import is_us_stock_code
from src.services.us_public_earnings import (
    claim_earnings_refresh,
    get_public_us_earnings,
    read_earnings_observations,
    write_earnings_observations,
)

if TYPE_CHECKING:
    from src.config import Config

logger = logging.getLogger(__name__)
_MARKET_TZ = ZoneInfo("America/New_York")
_ENDPOINT = "https://www.alphavantage.co/query"
_BODY_LIMIT = 2 * 1024 * 1024
_ROW_LIMIT = 25_000
_SOCKET_TIMEOUT = 3.0
_READ_BUDGET = 8.0
_SYMBOL = re.compile(r"[A-Z][A-Z0-9]{0,4}(?:\.[A-Z]|-[A-Z0-9]{1,4})?")
_ESTIMATE = re.compile(r"[+-]?(?:[0-9]{1,8}(?:\.[0-9]{1,8})?|\.[0-9]{1,8})")
_CURRENCY = re.compile(r"[A-Z]{3}")
_TIME_OF_DAY = {
    "pre-market": "before_open", "before-market-open": "before_open", "bmo": "before_open",
    "post-market": "after_close", "after-hours": "after_close", "amc": "after_close",
    "during-market-hours": "during_session", "dmh": "during_session",
}
_NASDAQ_API = "https://api.nasdaq.com/api/calendar/earnings"
_NASDAQ_PAGE = "https://www.nasdaq.com/market-activity/earnings"
_FINNHUB_API = "https://finnhub.io/api/v1/calendar/earnings"
_NASDAQ_HEADERS = {
    "Accept": "application/json", "Referer": "https://www.nasdaq.com/",
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36",
}
_DAY = 86400
_NEAR_HORIZON = timedelta(days=9)
_MAX_TRACKED = 250
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tracked-earnings")
_NASDAQ_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="nasdaq-earnings")
_JOBS: dict[Path, Future] = {}
_JOB_LOCK = Lock()


@dataclass(frozen=True)
class EarningsCalendarEvent:
    symbol: str
    name: str | None
    report_date: date
    fiscal_date_ending: date | None
    estimate: float | None
    currency: str | None
    time_of_day: Literal["before_open", "during_session", "after_close", "unknown"]


@dataclass(frozen=True)
class EarningsCalendarSnapshot:
    status: Literal["ready", "stale", "unconfigured", "unavailable"]
    reason: str | None = None
    fetched_at: datetime | None = None
    events: tuple[EarningsCalendarEvent, ...] = ()
    attempted_on: date | None = None


@dataclass
class TrackedEarnings:
    events: list[dict[str, Any]] = field(default_factory=list)
    non_earnings: set[str] = field(default_factory=set)
    pending: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)
    fetched_at: datetime | None = None
    refresh_needed: bool = False


class _CalendarFetchError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The provider credential is part of the query string.
        return None


def _fetch_csv(api_key: str) -> bytes:
    query = urlencode({"function": "EARNINGS_CALENDAR", "horizon": "3month", "apikey": api_key})
    request = Request(f"{_ENDPOINT}?{query}", headers={"Accept-Encoding": "identity"})
    deadline = time.monotonic() + _READ_BUDGET
    try:
        with build_opener(_NoRedirect()).open(request, timeout=_SOCKET_TIMEOUT) as response:
            if response.status != 200:
                raise _CalendarFetchError("transport")
            length = response.headers.get("Content-Length")
            expected_size = int(length) if length is not None else None
            if expected_size is not None and expected_size > _BODY_LIMIT:
                raise _CalendarFetchError("invalid_response")
            body = bytearray()
            while True:
                if time.monotonic() >= deadline:
                    raise _CalendarFetchError("transport")
                chunk = response.read1(16_384)
                if not chunk:
                    if expected_size is not None and expected_size != len(body):
                        raise _CalendarFetchError("transport")
                    return bytes(body)
                body.extend(chunk)
                if len(body) > _BODY_LIMIT:
                    raise _CalendarFetchError("invalid_response")
    except HTTPError as exc:
        exc.close()
        reason = {429: "quota", 401: "authorization", 403: "authorization"}.get(exc.code, "transport")
        raise _CalendarFetchError(reason) from None
    except (URLError, OSError, ValueError, HTTPException):
        raise _CalendarFetchError("transport") from None


def _notice_reason(text: str) -> str:
    try:
        notice = json.loads(text)
    except (ValueError, RecursionError):
        return "invalid_response"
    if not isinstance(notice, dict):
        return "invalid_response"
    message = " ".join(str(notice.get(key, "")) for key in ("Note", "Information", "Error Message")).lower()
    if any(marker in message for marker in ("rate limit", "frequency", "25 requests", "25 calls")):
        return "quota"
    if any(marker in message for marker in ("invalid api key", "premium", "entitlement", "apikey", "api key")):
        return "authorization"
    return "invalid_response"


def _parse_date(value: str) -> date | None:
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _parse_csv(body: bytes, market_date: date) -> tuple[EarningsCalendarEvent, ...]:
    try:
        payload = body.decode("utf-8-sig")
    except UnicodeError:
        raise _CalendarFetchError("invalid_response") from None
    if payload.lstrip().startswith("{"):
        raise _CalendarFetchError(_notice_reason(payload))

    rows: dict[tuple[str, date], EarningsCalendarEvent] = {}
    earliest = market_date - timedelta(days=1)
    latest = market_date + timedelta(days=95)
    try:
        reader = csv.DictReader(io.StringIO(payload, newline=""), strict=True)
        fields = reader.fieldnames or []
        required_fields = {"symbol", "name", "reportDate", "fiscalDateEnding", "estimate", "currency"}
        if not required_fields.issubset(fields) or len(set(fields)) != len(fields):
            raise _CalendarFetchError("invalid_response")
        for index, row in enumerate(reader, start=1):
            if index > _ROW_LIMIT:
                raise _CalendarFetchError("invalid_response")
            raw_symbol = (row.get("symbol") or "").strip()
            symbol = raw_symbol.upper()
            report_date = _parse_date((row.get("reportDate") or "").strip())
            if (
                None in row or None in row.values() or not raw_symbol.isascii() or not _SYMBOL.fullmatch(symbol)
                or report_date is None or not earliest <= report_date <= latest
            ):
                continue
            name = (row.get("name") or "").strip()
            estimate = (row.get("estimate") or "").strip()
            currency = (row.get("currency") or "").strip().upper()
            reported_session = (row.get("timeOfTheDay") or "").strip().lower()
            rows.setdefault((symbol, report_date), EarningsCalendarEvent(
                symbol=symbol,
                name=name if name and len(name) <= 200 and name.isprintable() else None,
                report_date=report_date,
                fiscal_date_ending=_parse_date((row.get("fiscalDateEnding") or "").strip()),
                estimate=float(estimate) if _ESTIMATE.fullmatch(estimate) else None,
                currency=currency if _CURRENCY.fullmatch(currency) else None,
                time_of_day=_TIME_OF_DAY.get(reported_session, "unknown"),
            ))
    except csv.Error:
        raise _CalendarFetchError("invalid_response") from None
    if not rows:
        raise _CalendarFetchError("invalid_response")
    return tuple(sorted(rows.values(), key=lambda event: (event.report_date, event.symbol)))


def _cached_snapshot(row: tuple | None, market_date: date, has_key: bool) -> EarningsCalendarSnapshot:
    attempt_date, reason, raw_timestamp, raw_events = row or (None, None, None, None)
    attempted_on = _parse_date(attempt_date) if isinstance(attempt_date, str) else None
    reason = "missing_key" if not has_key else (reason if attempt_date == market_date.isoformat() else None)
    if not raw_timestamp or not raw_events:
        return EarningsCalendarSnapshot("unavailable" if has_key else "unconfigured", reason, attempted_on=attempted_on)

    timestamp = datetime.fromisoformat(raw_timestamp)
    events = tuple(EarningsCalendarEvent(
        symbol=entry["symbol"], name=entry["name"], report_date=date.fromisoformat(entry["report_date"]),
        fiscal_date_ending=_parse_date(entry["fiscal_date_ending"] or ""), estimate=entry["estimate"],
        currency=entry["currency"], time_of_day=entry["time_of_day"],
    ) for entry in json.loads(raw_events))
    current = timestamp.astimezone(_MARKET_TZ).date() == market_date
    return EarningsCalendarSnapshot("ready" if current else "stale", reason, timestamp, events, attempted_on)


def _cache_path(config: Config) -> Path:
    database = Path(config.database_path).expanduser().resolve()
    return database.with_name(f"{database.name}.us-earnings-calendar.sqlite3")


def get_us_earnings_calendar(
    *, config: Config | None = None, now: datetime | None = None, cache_only: bool = False,
) -> EarningsCalendarSnapshot:
    """Retrieve the public calendar once per New York day across server processes.

    Refresh attempts are committed before contacting Alpha Vantage; successes
    replace the snapshot transactionally. Quota errors and interrupted refreshes
    leave the previous result available. A cache-only caller never starts a
    refresh or opens a new database. Call from a synchronous worker.
    """
    if config is None:
        from src.config import get_config
        config = get_config()
    key = (config.alphavantage_api_key or "").strip()
    path = _cache_path(config)
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    market_date = now.astimezone(_MARKET_TZ).date()
    today = market_date.isoformat()
    if cache_only:
        if not path.is_file():
            return EarningsCalendarSnapshot("unavailable", "cache_missing")
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as connection:
                row = connection.execute(
                    "SELECT attempt_date, reason, fetched_at, events FROM calendar_state WHERE id = 1"
                ).fetchone()
            return _cached_snapshot(row, market_date, bool(key))
        except (OSError, sqlite3.Error, KeyError, TypeError, ValueError):
            return EarningsCalendarSnapshot("unavailable", "cache_error")
    if not key and not path.is_file():
        return EarningsCalendarSnapshot("unconfigured", "missing_key")

    cached = EarningsCalendarSnapshot("unavailable", "cache_error")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=1.0)) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS calendar_state ("
                "id INTEGER PRIMARY KEY CHECK (id = 1), attempt_date TEXT NOT NULL, "
                "reason TEXT, fetched_at TEXT, events TEXT)"
            )
            with connection:
                claim = bool(key) and connection.execute(
                    "INSERT INTO calendar_state (id, attempt_date, reason) VALUES (1, ?, 'refresh_incomplete') "
                    "ON CONFLICT (id) DO UPDATE SET attempt_date = excluded.attempt_date, reason = excluded.reason "
                    "WHERE calendar_state.attempt_date < excluded.attempt_date", (today,),
                ).rowcount == 1
                previous = connection.execute(
                    "SELECT attempt_date, reason, fetched_at, events FROM calendar_state WHERE id = 1"
                ).fetchone()
            try:
                cached = _cached_snapshot(previous, market_date, bool(key))
            except (KeyError, TypeError, ValueError):
                pass
            if not claim:
                return cached

            try:
                events = _parse_csv(_fetch_csv(key), market_date)
            except _CalendarFetchError as exc:
                with connection:
                    connection.execute(
                        "UPDATE calendar_state SET reason = ? WHERE id = 1 AND attempt_date = ?", (exc.reason, today),
                    )
                return EarningsCalendarSnapshot(cached.status, exc.reason, cached.fetched_at, cached.events, market_date)

            encoded = json.dumps([asdict(event) for event in events], default=date.isoformat, separators=(",", ":"))
            with connection:
                connection.execute(
                    "UPDATE calendar_state SET reason = NULL, fetched_at = ?, events = ? "
                    "WHERE id = 1 AND attempt_date = ?", (now.isoformat(), encoded, today),
                )
            return EarningsCalendarSnapshot("ready", None, now, events, market_date)
    except (OSError, sqlite3.Error):
        logger.debug("US earnings calendar cache unavailable")
        return EarningsCalendarSnapshot(cached.status, "cache_error", cached.fetched_at, cached.events)


def earnings_symbol(raw: str) -> str:
    return raw.strip().upper().removesuffix(".US").replace("-", ".").replace("_", ".")


def _fetch_calendar_json(url: str, params: dict, headers: dict) -> dict:
    deadline = time.monotonic() + 5
    request = Request(f"{url}?{urlencode(params)}", headers={**headers, "Accept-Encoding": "identity"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=2.5) as response:
            if response.status != 200:
                raise _CalendarFetchError("transport")
            body = bytearray()
            while time.monotonic() < deadline:
                chunk = response.read1(16_384)
                if not chunk:
                    payload = json.loads(body)
                    if isinstance(payload, dict):
                        return payload
                    break
                body.extend(chunk)
                if len(body) > _BODY_LIMIT:
                    break
    except HTTPError as exc:
        exc.close()
        raise _CalendarFetchError({429: "quota", 401: "authorization", 403: "authorization"}.get(exc.code, "transport")) from None
    except (ValueError, RecursionError) as exc:
        raise _CalendarFetchError("invalid_response") from exc
    except (OSError, HTTPException):
        raise _CalendarFetchError("transport") from None
    raise _CalendarFetchError("invalid_response")


def _as_event(row: dict, source: str, day: date) -> dict | None:
    raw = row.get("symbol")
    if not isinstance(raw, str) or not raw.isascii() or not is_us_stock_code(code := earnings_symbol(raw)):
        return None
    name = row.get("name")
    label = row.get("time") if source == "nasdaq" else row.get("hour")
    estimate = row.get("epsForecast") if source == "nasdaq" else row.get("epsEstimate")
    estimate = str(estimate).removeprefix("$").replace(",", "")
    event = {
        "symbol": code, "source": source, "report_date": day.isoformat(), "report_date_end": None,
        "name": name.strip() if isinstance(name, str) and name.strip() and len(name) <= 200 and name.isprintable() else None,
        "estimate": float(estimate) if _ESTIMATE.fullmatch(estimate) else None,
        "time_of_day": _TIME_OF_DAY.get(label.removeprefix("time-").lower(), "unknown") if isinstance(label, str) else "unknown",
        # These calendar endpoints do not supply an issuer confirmation flag.
        "date_certainty": "estimated",
    }
    if source == "nasdaq":
        event["source_url"] = f"{_NASDAQ_PAGE}?date={day.isoformat()}"
    return event


def _fetch_nasdaq(day: date) -> list[dict]:
    payload = _fetch_calendar_json(_NASDAQ_API, {"date": day.isoformat()}, _NASDAQ_HEADERS)
    data = payload.get("data")
    status = payload.get("status")
    if not isinstance(data, dict) or (isinstance(status, dict) and status.get("rCode") != 200):
        raise _CalendarFetchError("invalid_response")
    as_of = data.get("asOf")
    if not isinstance(as_of, str):
        raise _CalendarFetchError("invalid_response")
    observed = _parse_date(as_of)
    if observed is None:
        try:
            observed = datetime.strptime(as_of, "%a, %b %d, %Y").date()
        except ValueError:
            raise _CalendarFetchError("invalid_response") from None
    if observed != day:
        raise _CalendarFetchError("invalid_response")
    rows = data.get("rows")
    if rows is None:
        return []
    if not isinstance(rows, list) or len(rows) > _ROW_LIMIT:
        raise _CalendarFetchError("invalid_response")
    return [event for row in rows if isinstance(row, dict) and (event := _as_event(row, "nasdaq", day))]


def _fetch_finnhub(key: str, start: date) -> list[dict]:
    end = start + timedelta(days=14)
    payload = _fetch_calendar_json(
        _FINNHUB_API, {"from": start.isoformat(), "to": end.isoformat(), "international": "false"},
        {"Accept": "application/json", "X-Finnhub-Token": key},
    )
    rows = payload.get("earningsCalendar")
    if payload.get("error") or not isinstance(rows, list) or len(rows) > _ROW_LIMIT:
        raise _CalendarFetchError("invalid_response")
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("date"), str):
            continue
        day = _parse_date(row["date"])
        if day is not None and start <= day <= end and (event := _as_event(row, "finnhub", day)):
            result.append(event)
    return result


def _calendar_days(today: date, end: date) -> list[date]:
    return [today + timedelta(days=offset) for offset in range((min(end, today + _NEAR_HORIZON) - today).days + 1)]


def _day_cache_key(source: str, day: date) -> str:
    return f"{source}:{day.isoformat()}"


def _refresh_snapshot(path: Path, key: str, ttl: float, fetch) -> None:
    lease_key = f"lease:{key}"
    if claim_earnings_refresh(path, lease_key, ttl) is None:
        return
    now = time.time()
    try:
        events = fetch()
        payload = {"events": events, "checked_at": datetime.now(timezone.utc).isoformat()}
        rows = {key: (now + ttl, payload)}
    except _CalendarFetchError as exc:
        logger.info("Tracked US %s earnings calendar unavailable (%s)", key.split(":", 1)[0], exc.reason)
        # Separate attempt state from last good data so errors cannot erase events.
        rows = {f"failure:{key}": (now + ttl, {"reason": exc.reason})}
    write_earnings_observations(path, rows)


def _read_tracked(
    config: Config, path: Path, symbols: list[str], now: datetime, end: date,
) -> TrackedEarnings:
    today = now.date()
    public = get_public_us_earnings(symbols, now=now, cache_path=path, wait_seconds=0)
    result = TrackedEarnings(
        events=list(public["events"]), non_earnings=set(public.get("non_earnings_codes", [])),
        pending=set(public.get("pending_codes", [])), failed=set(public.get("failed_codes", [])),
    )
    observations = []
    if public.get("checked_at") and (result.events or result.non_earnings):
        observations.append(datetime.fromisoformat(public["checked_at"]))
    tracked = set(symbols) - result.non_earnings
    if not tracked:
        result.fetched_at = min(observations, default=None)
        return result

    nasdaq_keys = [_day_cache_key("nasdaq", day) for day in _calendar_days(today, end)]
    finnhub_key = _day_cache_key("finnhub", today)
    provider_keys = [*nasdaq_keys, finnhub_key]
    keys = [*provider_keys, *(_day_cache_key("finnhub", today - timedelta(days=i)) for i in (1, 2))]
    cached = read_earnings_observations(path, keys, stale_for=2 * _DAY)
    recent_attempts = read_earnings_observations(path, [f"failure:{key}" for key in provider_keys])
    now_wall = time.time()
    for expires, payload in cached.values():
        matches = [dict(row, stale=expires <= now_wall) for row in payload.get("events", []) if (
            row["symbol"] in tracked and row["report_date"] >= today.isoformat()
        )]
        if matches:
            observations.append(datetime.fromisoformat(payload["checked_at"]))
            result.events.extend(matches)

    alpha = get_us_earnings_calendar(config=config, now=now, cache_only=True)
    if alpha.fetched_at and (now - alpha.fetched_at) <= timedelta(days=3):
        for row in alpha.events:
            if earnings_symbol(row.symbol) in tracked and row.report_date >= today:
                result.events.append(dict(
                    asdict(row), symbol=earnings_symbol(row.symbol), source="alpha_vantage", report_date_end=None,
                    report_date=row.report_date.isoformat(), date_certainty="estimated", stale=alpha.status == "stale",
                ))
                observations.append(alpha.fetched_at)
    result.fetched_at = min(observations, default=None)
    unresolved = _unresolved_symbols(tracked, result.events, end)
    pending_providers = any(
        (key not in cached or cached[key][0] <= now_wall) and f"failure:{key}" not in recent_attempts
        for key in nasdaq_keys + ([finnhub_key] if getattr(config, "finnhub_api_key", None) else [])
    ) or (bool(getattr(config, "alphavantage_api_key", None)) and alpha.attempted_on != today)
    result.refresh_needed = bool(result.pending or (unresolved and pending_providers))
    if pending_providers:
        result.pending.update(unresolved)
    return result


def _unresolved_symbols(symbols: set[str], events: list[dict], end: date) -> set[str]:
    return symbols - {
        row["symbol"] for row in events if not row.get("stale") and (
            row["report_date"] <= end.isoformat() or row.get("date_certainty") == "confirmed"
        )
    }


def _refresh_tracked_providers(config: Config, path: Path, symbols: list[str], now: datetime, end: date) -> None:
    today = now.date()
    public = get_public_us_earnings(symbols, now=now, cache_path=path)
    settled = set(symbols) - set(public.get("pending_codes", [])) - set(public.get("non_earnings_codes", []))
    if not settled or not _unresolved_symbols(settled, public["events"], end):
        return
    days = _calendar_days(today, end)
    jobs = [_NASDAQ_POOL.submit(
        _refresh_snapshot, path, _day_cache_key("nasdaq", day), 12 * 3600, lambda day=day: _fetch_nasdaq(day),
    ) for day in days]
    for job in jobs:
        job.result()
    observations = _read_tracked(config, path, symbols, now, end)
    if not _unresolved_symbols(settled, observations.events, end):
        return
    key = (getattr(config, "finnhub_api_key", None) or "").strip()
    if key:
        _refresh_snapshot(path, _day_cache_key("finnhub", today), _DAY, lambda: _fetch_finnhub(key, today))
        observations = _read_tracked(config, path, symbols, now, end)
    if getattr(config, "alphavantage_api_key", None) and _unresolved_symbols(settled, observations.events, end):
        get_us_earnings_calendar(config=config, now=now)


def _run_tracked_refresh(config: Config, path: Path, symbols: list[str], now: datetime, end: date) -> None:
    key = "lease:tracked-refresh"
    lease = claim_earnings_refresh(path, key, 60)
    if lease is None:
        return
    try:
        _refresh_tracked_providers(config, path, symbols, now, end)
    finally:
        write_earnings_observations(path, {}, release=(key, lease))


def get_tracked_us_earnings(
    stock_codes: list[str], *, config: Config, now: datetime, end: date, wait_seconds: float = 0.15,
) -> TrackedEarnings:
    """Read cached observations and coalesce a bounded refresh for genuine gaps."""
    symbols = list(dict.fromkeys(code for raw in stock_codes if is_us_stock_code(code := earnings_symbol(raw))))[:_MAX_TRACKED]
    if not symbols:
        return TrackedEarnings()
    now = now.astimezone(_MARKET_TZ)
    path = _cache_path(config)
    cached = _read_tracked(config, path, symbols, now, end)
    if not cached.refresh_needed:
        return cached
    with _JOB_LOCK:
        for completed in [key for key, job in _JOBS.items() if job.done()]:
            _JOBS.pop(completed, None)
        job = _JOBS.get(path)
        if job is None and not _JOBS:
            job = _JOBS[path] = _POOL.submit(_run_tracked_refresh, config, path, symbols, now, end)
    if job is None:
        return cached
    try:
        job.result(timeout=wait_seconds)
    except TimeoutError:
        return cached
    except Exception as exc:
        logger.info("Tracked US earnings refresh unavailable (%s)", type(exc).__name__)
    return _read_tracked(config, path, symbols, now, end)


def summarize_tracked_earnings(
    result: TrackedEarnings, codes: set[str], *, start: date, end: date,
) -> tuple[list[dict], dict[str, int]]:
    """Classify outcomes for the exact visible interval without assuming full vendor coverage."""
    today, through = start.isoformat(), end.isoformat()
    grouped: dict[str, list[dict]] = {}
    for row in result.events:
        grouped.setdefault(row["symbol"], []).append(row)
    selected, counts = [], {}
    for code in sorted(codes):
        rows = grouped.get(code, [])
        confirmed = [row for row in rows if row.get("date_certainty") == "confirmed" and not row.get("stale")]
        # Confirmed next dates take priority over conflicting estimates, and past
        # dates cannot provide evidence for an event-free later interval.
        candidates = confirmed or rows
        visible = [row for row in candidates if row["report_date"] <= through and (row["report_date_end"] or row["report_date"]) >= today]
        if code in result.non_earnings:
            status = "not_applicable"
        elif visible:
            picked = min(visible, key=lambda row: (
                bool(row.get("stale")), row["report_date"], row.get("time_of_day") == "unknown",
            ))
            selected.append(picked)
            status = "stale" if picked.get("stale") else "confirmed_date" if confirmed else "estimated_date"
        elif confirmed and min(row["report_date"] for row in confirmed) > through:
            status = "confirmed_no_event"
        elif any(row["report_date"] > through and not row.get("stale") for row in rows):
            # A known estimate after this interval is evidence, but cannot rule
            # out an announcement in this interval.
            status = "estimated_date"
        elif code in result.pending:
            status = "pending"
        elif code in result.failed:
            status = "provider_unavailable"
        else:
            status = "unverified"
        counts[status] = counts.get(status, 0) + 1
    return sorted(selected, key=lambda row: (row["report_date"], row["symbol"])), counts
