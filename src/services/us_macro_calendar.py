"""Cached official US employment and CPI release dates from the BLS."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time as clock_time, timedelta, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Literal
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from src.config import Config

logger = logging.getLogger(__name__)

MacroKind = Literal["employment", "cpi"]
ReleaseKind = Literal["employment", "cpi", "gdp", "pce"]
_ET = ZoneInfo("America/New_York")
_RELEASES: dict[MacroKind, tuple[str, str]] = {
    "employment": ("Employment Situation", "https://www.bls.gov/schedule/news_release/empsit.htm"),
    "cpi": ("Consumer Price Index", "https://www.bls.gov/schedule/news_release/cpi.htm"),
}
_HEADER = ("reference month", "release date", "release time")
_MONTHS = dict(zip(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"),
    range(1, 13),
    strict=True,
))
_MONTHS.update({name[:3]: number for name, number in _MONTHS.items()})
_MONTHS["sept"] = 9
_REF_MONTH = re.compile(r"([a-z]+)\.? ([0-9]{4})", re.I)
_RELEASE_DATE = re.compile(r"([a-z]+)\.? ([0-9]{1,2}), ([0-9]{4})", re.I)
_RELEASE_TIME = re.compile(r"([0-9]{1,2}):([0-9]{2}) ([ap])\.?m\.?", re.I)
_PENDING_DATE = frozenset({"", "tbd", "to be announced", "not scheduled", "not available", "n/a", "—", "-"})
_BODY_LIMIT = 256 * 1024
_SOCKET_TIMEOUT = 3.0
_READ_DEADLINE = 7.0
_FRESH = timedelta(hours=12)
_MAX_STALE = timedelta(days=7)
_LEASE = timedelta(minutes=1)
_RETRY = timedelta(minutes=30)
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bls-macro")
_LOCK = Lock()
_JOBS: dict[Path, Future[None]] = {}


@dataclass(frozen=True)
class UsMacroMetric:
    key: str
    actual: float
    previous: float | None
    unit: str
    reference_period: str
    previous_reference_period: str | None
    source_url: str
    previous_source_url: str | None


@dataclass(frozen=True)
class UsMacroEvent:
    id: str
    kind: ReleaseKind
    date: date
    scheduled_at: datetime
    title: str
    source: Literal["bls", "bea"]
    source_url: str
    reference_period: str
    metrics: tuple[UsMacroMetric, ...] = ()


@dataclass(frozen=True)
class UsMacroCalendarSnapshot:
    status: Literal["ready", "partial", "stale", "unavailable"]
    reason: str | None = None
    fetched_at: datetime | None = None
    events: tuple[UsMacroEvent, ...] = ()
    refresh_pending: bool = False


@dataclass(frozen=True)
class _CachedSource:
    fetched_at: datetime | None
    events: tuple[UsMacroEvent, ...]
    retry_at: float
    refreshing: bool


class _ScheduleError(ValueError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _ReleaseList(HTMLParser):
    """Read only rows from the official three-column release schedule."""
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[tuple[str, ...]] = []
        self._table = False
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs) -> None:
        if tag == "table":
            self._table = "release-list" in (dict(attrs).get("class") or "").split()
        elif self._table and tag == "tr":
            self._row = []
        elif self._row is not None and tag in {"th", "td"}:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"th", "td"} and self._row is not None and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(tuple(self._row))
            self._row, self._cell = None, None
        elif tag == "table":
            self._table, self._row, self._cell = False, None, None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _event(kind: MacroKind, reference: str, scheduled: datetime) -> UsMacroEvent:
    title, url = _RELEASES[kind]
    eastern = scheduled.astimezone(_ET)
    return UsMacroEvent(f"bls:{kind}:{reference}", kind, eastern.date(), eastern, title, "bls", url, reference)


def _parse_schedule(kind: MacroKind, body: bytes) -> tuple[UsMacroEvent, ...]:
    table = _ReleaseList()
    table.feed(body.decode("utf-8", errors="replace"))
    if not table.rows or tuple(value.casefold() for value in table.rows[0]) != _HEADER:
        raise _ScheduleError("unrecognized_schedule")
    if len(table.rows) > 32:
        raise _ScheduleError("schedule_size")
    scheduled_by_month = {}
    for row in table.rows[1:]:
        if len(row) != 3:
            raise _ScheduleError("unrecognized_schedule")
        reference, release_date, release_time = row
        if release_date.casefold() in _PENDING_DATE or release_time.casefold() in _PENDING_DATE:
            continue
        reference_match = _REF_MONTH.fullmatch(reference)
        date_match = _RELEASE_DATE.fullmatch(release_date)
        time_match = _RELEASE_TIME.fullmatch(release_time)
        if not reference_match or not date_match or not time_match:
            raise _ScheduleError("unrecognized_release")
        ref_name, ref_year = reference_match.groups()
        month_name, day, year = date_match.groups()
        hour, minute, half = time_match.groups()
        try:
            month = date(int(ref_year), _MONTHS[ref_name.lower()], 1)
            release_day = date(int(year), _MONTHS[month_name.lower()], int(day))
            if not 1 <= int(hour) <= 12 or release_day < month:
                raise ValueError
            scheduled = datetime.combine(
                release_day, clock_time(int(hour) % 12 + (12 if half.lower() == "p" else 0), int(minute)), tzinfo=_ET,
            )
        except (ValueError, KeyError) as exc:
            raise _ScheduleError("unrecognized_release") from exc
        period = month.isoformat()[:7]
        event = _event(kind, period, scheduled)
        old = scheduled_by_month.setdefault(period, event)
        if old.scheduled_at != event.scheduled_at:
            raise _ScheduleError("duplicate_reference_month")
    if not scheduled_by_month:
        raise _ScheduleError("empty_schedule")
    return tuple(sorted(scheduled_by_month.values(), key=lambda event: event.scheduled_at))


def _fetch_schedule_html(url: str) -> bytes:
    request = Request(url, headers={
        "Accept": "text/html",
        "Accept-Encoding": "identity",
        "User-Agent": "DailyStockAnalysis/3.35 (public release calendar)",
    })
    cutoff = time.monotonic() + _READ_DEADLINE
    with build_opener(_NoRedirect()).open(request, timeout=_SOCKET_TIMEOUT) as response:
        body = bytearray()
        while True:
            if time.monotonic() > cutoff:
                raise _ScheduleError("provider_timeout")
            chunk = response.read1(min(65536, _BODY_LIMIT - len(body) + 1))
            if not chunk:
                break
            body.extend(chunk)
            if len(body) > _BODY_LIMIT:
                raise _ScheduleError("schedule_size")
    return bytes(body)


def _fetch_schedule(kind: MacroKind) -> tuple[UsMacroEvent, ...]:
    return _parse_schedule(kind, _fetch_schedule_html(_RELEASES[kind][1]))


def _decode_bls(kind: MacroKind, payload: str) -> tuple[UsMacroEvent, ...]:
    events = []
    for reference, raw_time in json.loads(payload):
        scheduled = datetime.fromisoformat(raw_time)
        if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", reference) or scheduled.utcoffset() is None:
            raise ValueError
        events.append(_event(kind, reference, scheduled))
    return tuple(events)


def _read_cache(
    path: Path, source_ids: Iterable[str] = _RELEASES,
    decode: Callable[[str, str], tuple[UsMacroEvent, ...]] = _decode_bls,
) -> dict[str, _CachedSource]:
    if not path.is_file():
        return {}
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as connection:
            rows = connection.execute("SELECT kind, fetched_at, events, retry_at, token FROM sources").fetchall()
    except (OSError, sqlite3.Error):
        return {}
    result = {}
    wanted = set(source_ids)
    for kind, stamp, encoded, retry_at, token in rows:
        if kind not in wanted:
            continue
        try:
            fetched_at = datetime.fromtimestamp(stamp, timezone.utc) if stamp is not None else None
            events = decode(kind, encoded) if encoded else ()
            result[kind] = _CachedSource(fetched_at, events, float(retry_at), bool(token))
        except (TypeError, ValueError, OverflowError, OSError):
            continue
    return result


def _claim(connection: sqlite3.Connection, kind: str, stamp: datetime) -> str | None:
    token = uuid4().hex
    with connection:
        result = connection.execute(
            "INSERT INTO sources (kind, retry_at, token) VALUES (?, ?, ?) "
            "ON CONFLICT(kind) DO UPDATE SET retry_at=excluded.retry_at, token=excluded.token "
            "WHERE sources.retry_at <= ? AND (sources.fetched_at IS NULL OR sources.fetched_at <= ?)",
            (kind, (stamp + _LEASE).timestamp(), token, stamp.timestamp(), (stamp - _FRESH).timestamp()),
        )
    return token if result.rowcount == 1 else None


def _encode_bls(events: tuple[UsMacroEvent, ...]) -> str:
    return json.dumps([(event.reference_period, event.scheduled_at.isoformat()) for event in events])


def _refresh(
    path: Path, source_ids: Iterable[str] = _RELEASES,
    fetch: Callable[[str], tuple[UsMacroEvent, ...]] | None = None,
    encode: Callable[[tuple[UsMacroEvent, ...]], str] = _encode_bls,
) -> None:
    fetch = fetch or _fetch_schedule
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=0.4)) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS sources (kind TEXT PRIMARY KEY, fetched_at REAL, events TEXT, "
                "retry_at REAL NOT NULL, token TEXT)"
            )
            for kind in source_ids:
                token = _claim(connection, kind, _now())
                if not token:
                    continue
                try:
                    events = fetch(kind)
                except (URLError, OSError, HTTPException, _ScheduleError) as err:
                    logger.debug("Public %s schedule unavailable (%s)", kind, type(err).__name__)
                    with connection:
                        connection.execute(
                            "UPDATE sources SET retry_at=?, token=NULL WHERE kind=? AND token=?",
                            ((_now() + _RETRY).timestamp(), kind, token),
                        )
                    continue
                fetched = _now()
                payload = encode(events)
                with connection:
                    connection.execute(
                        "UPDATE sources SET fetched_at=?, events=?, retry_at=?, token=NULL WHERE kind=? AND token=?",
                        (fetched.timestamp(), payload, (fetched + _FRESH).timestamp(), kind, token),
                    )
    except (OSError, sqlite3.Error) as err:
        logger.debug("Public release schedule cache unavailable (%s)", type(err).__name__)


def _queue(path: Path, job: Callable[[], None]) -> bool:
    with _LOCK:
        for key in [key for key, job in _JOBS.items() if job.done()]:
            _JOBS.pop(key)
        if path in _JOBS:
            return True
        if len(_JOBS) >= 2:
            return False
        _JOBS[path] = _POOL.submit(job)
        return True


def _cached_sources(
    path: Path, stamp: datetime, *, source_ids: Iterable[str], refresh_sources: Iterable[str],
    cache_only: bool, fetch: Callable[[str], tuple[UsMacroEvent, ...]] | None = None,
    decode: Callable[[str, str], tuple[UsMacroEvent, ...]] = _decode_bls,
    encode: Callable[[tuple[UsMacroEvent, ...]], str] = _encode_bls,
) -> tuple[dict[str, _CachedSource], bool]:
    cached = _read_cache(path, source_ids, decode)
    as_of = stamp.timestamp()
    pending = any(source.refreshing and source.retry_at > as_of for source in cached.values())
    due = tuple(kind for kind in refresh_sources if kind not in cached or cached[kind].retry_at <= as_of)
    if not cache_only and due:
        pending = _queue(path, lambda: _refresh(path, due, fetch, encode)) or pending
    return cached, pending


def _snapshot(
    sources: dict[str, _CachedSource], stamp: datetime, start: date, end: date, pending: bool,
) -> UsMacroCalendarSnapshot:
    usable = [
        source for source in sources.values()
        if source.fetched_at and timedelta(0) <= stamp - source.fetched_at <= _MAX_STALE and source.events
    ]
    fresh = [source for source in usable if stamp - source.fetched_at < _FRESH]
    fully_published = [source for source in fresh if source.events[0].date <= start <= end <= source.events[-1].date]
    if len(fully_published) == len(_RELEASES):
        status, reason = "ready", None
    elif not usable:
        status, reason = "unavailable", "refresh_pending" if pending else "schedule_unavailable"
    elif not fresh:
        status, reason = "stale", "cached_schedule_stale"
    else:
        status = "partial"
        reason = "refresh_pending" if pending else "source_partial" if len(fresh) < len(_RELEASES) else "outside_published_range"
    return UsMacroCalendarSnapshot(
        status=status, reason=reason, fetched_at=min((source.fetched_at for source in usable), default=None),
        events=tuple(sorted(
            (event for source in usable for event in source.events if start <= event.date <= end),
            key=lambda event: (event.scheduled_at, event.kind),
        )),
        refresh_pending=pending,
    )


def get_us_macro_calendar(
    *, start: date | None = None, end: date | None = None, now: datetime | None = None,
    config: Config | None = None, cache_only: bool = False,
) -> UsMacroCalendarSnapshot:
    """Read a durable schedule and, when due, queue a nonblocking refresh.

    Dates are inclusive US Eastern dates. Omitted bounds include trailing seven
    days and the next 30 days, including any releases earlier on today's date.
    """
    if config is None:
        from src.config import get_config
        config = get_config()
    stamp = now or _now()
    if stamp.utcoffset() is None:
        stamp = stamp.replace(tzinfo=_ET)
    today = stamp.astimezone(_ET).date()
    start = start or today - timedelta(days=7)
    end = end or today + timedelta(days=30)
    if end < start:
        raise ValueError("end must not precede start")
    database = Path(config.database_path).expanduser().resolve()
    path = database.with_name(f"{database.name}.us-macro-calendar.sqlite3")
    cached, fetching = _cached_sources(path, stamp, source_ids=_RELEASES, refresh_sources=_RELEASES, cache_only=cache_only)
    return _snapshot(cached, stamp, start, end, fetching)
