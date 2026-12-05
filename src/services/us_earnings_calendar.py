"""Shared, daily Alpha Vantage earnings calendar for tracked US equities."""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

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
    reason = "missing_key" if not has_key else (reason if attempt_date == market_date.isoformat() else None)
    if not raw_timestamp or not raw_events:
        return EarningsCalendarSnapshot("unavailable" if has_key else "unconfigured", reason)

    timestamp = datetime.fromisoformat(raw_timestamp)
    events = tuple(EarningsCalendarEvent(
        symbol=entry["symbol"], name=entry["name"], report_date=date.fromisoformat(entry["report_date"]),
        fiscal_date_ending=_parse_date(entry["fiscal_date_ending"] or ""), estimate=entry["estimate"],
        currency=entry["currency"], time_of_day=entry["time_of_day"],
    ) for entry in json.loads(raw_events))
    current = timestamp.astimezone(_MARKET_TZ).date() == market_date
    return EarningsCalendarSnapshot("ready" if current else "stale", reason, timestamp, events)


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
    database = Path(config.database_path).expanduser()
    path = database.with_name(f"{database.name}.us-earnings-calendar.sqlite3")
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
                return EarningsCalendarSnapshot(cached.status, exc.reason, cached.fetched_at, cached.events)

            encoded = json.dumps([asdict(event) for event in events], default=date.isoformat, separators=(",", ":"))
            with connection:
                connection.execute(
                    "UPDATE calendar_state SET reason = NULL, fetched_at = ?, events = ? "
                    "WHERE id = 1 AND attempt_date = ?", (now.isoformat(), encoded, today),
                )
            return EarningsCalendarSnapshot("ready", None, now, events)
    except (OSError, sqlite3.Error):
        logger.debug("US earnings calendar cache unavailable")
        return EarningsCalendarSnapshot(cached.status, "cache_error", cached.fetched_at, cached.events)
