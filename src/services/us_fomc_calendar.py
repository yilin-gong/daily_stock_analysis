"""Bounded, read-through cache for the Federal Reserve's public FOMC calendar."""

from __future__ import annotations

import calendar
import logging
import re
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from threading import Lock
from time import monotonic
from typing import Literal
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests
from lxml import etree, html

_BASE = "https://www.federalreserve.gov"
_CALENDAR = f"{_BASE}/monetarypolicy/fomccalendars.htm"
_NY = ZoneInfo("America/New_York")
_MAX_RESPONSE = 512 * 1024
_TTL = timedelta(hours=6)
_MEETING_TTL = timedelta(minutes=10)
_FAILURE_BACKOFF = timedelta(minutes=20)
_STALE_TTL = timedelta(days=7)
_LOCK = Lock()
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fomc-calendar")
_LOG = logging.getLogger(__name__)
_MONTHS = {
    name.lower(): month
    for month in range(1, 13)
    for name in (calendar.month_name[month], calendar.month_abbr[month])
}
_DAY_RANGE = re.compile(r"(\d{1,2})(?:\s*[-–]\s*(\d{1,2}))?\s*\*?")
_RATE = r"(?:\d+-\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)"
_TARGET = re.compile(
    rf"target range for the federal funds rate\s+(?:(?:at|to|of)|by\s+{_RATE}\s+percentage points?\s+to)"
    rf"\s+({_RATE})\s+(?:to|[–−])\s+({_RATE})\s+percent\b",
    re.I,
)


@dataclass(frozen=True)
class FomcPolicyDecision:
    published_on: date
    target_low: float
    target_high: float
    source_url: str
    released_at: datetime | None = None
    previous_target_low: float | None = None
    previous_target_high: float | None = None
    previous_source_url: str | None = None


@dataclass(frozen=True)
class FomcCalendarEvent:
    event_id: str
    title: str
    starts_on: date
    ends_on: date
    source_url: str
    status: Literal["scheduled", "tentative"] = "tentative"
    statement_url: str | None = None
    scheduled_at: datetime | None = None
    decision: FomcPolicyDecision | None = None


@dataclass(frozen=True)
class FomcCalendarSnapshot:
    events: tuple[FomcCalendarEvent, ...] = ()
    status: Literal["ready", "pending", "stale", "unavailable"] = "unavailable"
    fetched_at: datetime | None = None
    refresh_pending: bool = False


@dataclass(frozen=True)
class _Meeting:
    event: FomcCalendarEvent
    minutes_url: str | None


@dataclass(frozen=True)
class _Calendar:
    events: tuple[FomcCalendarEvent, ...]
    covered_years: frozenset[int]
    fetched_at: datetime


_CACHE: _Calendar | None = None
_JOB: Future[_Calendar] | None = None
_RETRY_AT: datetime | None = None


def _read_page(url: str) -> bytes:
    deadline = monotonic() + 7
    with requests.get(url, timeout=(3, 4), stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("Federal Reserve page unavailable")
        body = bytearray()
        for block in response.iter_content(chunk_size=16_384):
            body.extend(block)
            if len(body) > _MAX_RESPONSE or monotonic() > deadline:
                raise ValueError("Federal Reserve page exceeded request bounds")
    return bytes(body)


def _text(element: html.HtmlElement) -> str:
    return " ".join(element.text_content().split())


def _document(content: bytes) -> html.HtmlElement:
    return html.fromstring(content, parser=html.HTMLParser(no_network=True, encoding="utf-8"))


def _matched_url(row: html.HtmlElement, path: str) -> str | None:
    for href in row.xpath(".//a/@href"):
        url = urlsplit(urljoin(f"{_BASE}/", href))
        if url.scheme == "https" and url.netloc == "www.federalreserve.gov" and url.path == path:
            return f"{_BASE}{path}"
    return None


def _meeting_dates(year: int, months: str, days: str) -> tuple[date, date]:
    span = [_MONTHS[name.strip().lower()] for name in months.split("/")]
    match = _DAY_RANGE.fullmatch(days)
    if not match or len(span) not in (1, 2):
        raise ValueError("Unrecognized FOMC meeting dates")
    start = date(year, span[0], int(match[1]))
    end = date(year + int(span[-1] < span[0]), span[-1], int(match[2] or match[1]))
    if not 0 <= (end - start).days <= 2:
        raise ValueError("Unrecognized FOMC meeting duration")
    return start, end


def _parse_calendar(content: bytes, today: date) -> tuple[list[_Meeting], frozenset[int]]:
    meetings: dict[date, _Meeting] = {}
    complete_years: set[int] = set()
    for panel in _document(content).find_class("panel"):
        headers = panel.xpath("./div[@class='panel-heading']/h4/a")
        heading = re.fullmatch(r"(\d{4}) FOMC Meetings", _text(headers[0])) if headers else None
        rows = panel.find_class("fomc-meeting")
        if not heading or not rows:
            continue
        year = int(heading[1])
        anchor = headers[0].get("id", "")
        source_url = f"{_CALENDAR}#{anchor}" if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", anchor) else _CALENDAR
        valid = 0
        skipped = False
        for row in rows:
            try:
                month_nodes = row.find_class("fomc-meeting__month")
                day_nodes = row.find_class("fomc-meeting__date")
                days = _text(day_nodes[0])
                if "(notation vote)" in days.lower():
                    continue
                start, end = _meeting_dates(year, _text(month_nodes[0]), days)
            except (IndexError, KeyError, ValueError):
                skipped = True
                continue
            stamp = end.strftime("%Y%m%d")
            statement_url = _matched_url(row, f"/newsevents/pressreleases/monetary{stamp}a.htm") if end <= today else None
            minutes_url = _matched_url(row, f"/monetarypolicy/fomcminutes{stamp}.htm") if end < today else None
            meetings[start] = _Meeting(
                FomcCalendarEvent(
                    f"fomc:{start.isoformat()}", "FOMC meeting", start, end, source_url,
                    "scheduled" if end < today or statement_url else "tentative",
                    statement_url,
                ),
                minutes_url,
            )
            valid += 1
        if valid and not skipped:
            complete_years.add(year)
    if not meetings:
        raise ValueError("No FOMC meeting rows found on the Federal Reserve calendar")
    return sorted(meetings.values(), key=lambda item: item.event.starts_on), frozenset(complete_years)


def _policy_rate(value: str) -> float:
    whole, separator, fraction = value.partition("-")
    return float(Fraction(whole) + Fraction(fraction)) if separator else float(Fraction(whole))


def _parse_statement(content: bytes, published_on: date, source_url: str) -> FomcPolicyDecision:
    articles = _document(content).xpath("//div[@id='article']")
    if len(articles) != 1:
        raise ValueError("FOMC statement body missing")
    article = articles[0]
    dates = article.find_class("article__time")
    titles = article.find_class("title")
    if (
        not dates or datetime.strptime(_text(dates[0]), "%B %d, %Y").date() != published_on
        or not titles or _text(titles[0]).casefold() != "federal reserve issues fomc statement"
    ):
        raise ValueError("FOMC statement identity mismatch")
    for paragraph in article.xpath(".//p"):
        text = _text(paragraph)
        if not re.search(r"\b(?:the committee (?:decided|voted)|in support of its goals)\b", text, re.I):
            continue
        match = _TARGET.search(text)
        if match:
            low, high = map(_policy_rate, match.groups())
            if 0 <= low <= high <= 25:
                break
    else:
        raise ValueError("Official target range missing from FOMC statement")
    released_at = None
    stamps = article.find_class("releaseTime")
    if stamps:
        match = re.match(r"For release at (\d{1,2}:\d{2}) (a\.m\.|p\.m\.) (EST|EDT)\b", _text(stamps[0]))
        if match:
            hour = datetime.strptime(f"{match[1]} {match[2].replace('.', '')}", "%I:%M %p").time()
            local = datetime.combine(published_on, hour, tzinfo=_NY)
            if local.tzname() == match[3]:
                released_at = local
    return FomcPolicyDecision(published_on, low, high, source_url, released_at)


def _read_statement(event: FomcCalendarEvent) -> FomcPolicyDecision | None:
    if event.statement_url is None:
        return None
    try:
        return _parse_statement(_read_page(event.statement_url), event.ends_on, event.statement_url)
    except (requests.RequestException, etree.LxmlError, ValueError, ZeroDivisionError):
        _LOG.info("Official FOMC decision unavailable for %s", event.ends_on)
        return None


def _minutes_confirm_next(content: bytes, meeting: FomcCalendarEvent) -> bool:
    month = calendar.month_name[meeting.starts_on.month]
    end_month = calendar.month_name[meeting.ends_on.month] if meeting.ends_on.month != meeting.starts_on.month else ""
    days = rf"{month}\s+{meeting.starts_on.day}"
    if meeting.starts_on != meeting.ends_on:
        days += rf"\s*[-–]\s*{end_month + ' ' if end_month else ''}{meeting.ends_on.day}"
    pattern = rf"next meeting of the Committee (?:would|will) be held on [^.]*?{days},\s+{meeting.ends_on.year}\b"
    return any(re.search(pattern, _text(paragraph), re.I) for paragraph in _document(content).xpath("//p"))


def _fetch_calendar(now: datetime) -> _Calendar:
    today = now.astimezone(_NY).date()
    meetings, complete = _parse_calendar(_read_page(_CALENDAR), today)
    events = [meeting.event for meeting in meetings]
    latest = next((i for i in range(len(events) - 1, -1, -1) if events[i].statement_url), None)
    if latest is not None and events[latest].ends_on >= today - timedelta(days=6):
        event = events[latest]
        decision = _read_statement(event)
        if decision and (decision.released_at is None or decision.released_at <= now):
            previous = _read_statement(events[latest - 1]) if latest else None
            if previous:
                decision = replace(
                    decision,
                    previous_target_low=previous.target_low,
                    previous_target_high=previous.target_high,
                    previous_source_url=previous.source_url,
                )
            events[latest] = replace(event, decision=decision)
    next_index = next((i for i, event in enumerate(events) if event.ends_on >= today), None)
    if next_index and events[next_index].status == "tentative" and (url := meetings[next_index - 1].minutes_url):
        try:
            if _minutes_confirm_next(_read_page(url), events[next_index]):
                events[next_index] = replace(events[next_index], status="scheduled")
        except (requests.RequestException, etree.LxmlError, ValueError):
            _LOG.info("Could not verify the next FOMC meeting against preceding minutes")
    return _Calendar(tuple(events), complete, now)


def _calendar_ttl(cache: _Calendar, now: datetime) -> timedelta:
    today = now.astimezone(_NY).date()
    if any(event.ends_on == today and event.decision is None for event in cache.events):
        return _MEETING_TTL
    return _TTL


def get_us_fomc_calendar(
    start: date,
    end: date,
    *,
    allow_network: bool = True,
    now: datetime | None = None,
) -> FomcCalendarSnapshot:
    """Read the bounded date range and coalesce optional official-source background refresh."""
    global _CACHE, _JOB, _RETRY_AT
    if start > end:
        return FomcCalendarSnapshot()
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("FOMC lookup requires a timezone-aware clock")
    with _LOCK:
        if _JOB is not None and _JOB.done():
            try:
                _CACHE = _JOB.result()
                _RETRY_AT = None
            except (requests.RequestException, etree.LxmlError, ValueError):
                _RETRY_AT = now + _FAILURE_BACKOFF
                _LOG.info("Official FOMC calendar refresh failed")
            finally:
                _JOB = None
        cache = _CACHE
        age = now - cache.fetched_at if cache else None
        expired = cache is None or age >= _calendar_ttl(cache, now)
        if allow_network and expired and _JOB is None and (_RETRY_AT is None or now >= _RETRY_AT):
            _JOB = _POOL.submit(_fetch_calendar, now)
        pending = _JOB is not None
    if cache is None or not timedelta(0) <= age < _STALE_TTL:
        return FomcCalendarSnapshot(status="pending" if pending else "unavailable", refresh_pending=pending)
    events = tuple(event for event in cache.events if event.starts_on <= end and event.ends_on >= start)
    complete = all(year in cache.covered_years for year in range(start.year, end.year + 1))
    if not complete and not events:
        return FomcCalendarSnapshot(
            status="pending" if pending else "unavailable", fetched_at=cache.fetched_at, refresh_pending=pending,
        )
    return FomcCalendarSnapshot(events, "stale" if expired or not complete else "ready", cache.fetched_at, pending)
