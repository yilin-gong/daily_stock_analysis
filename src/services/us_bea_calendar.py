"""Official BEA release dates for national GDP and Personal Income and Outlays."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, replace
from datetime import date, datetime, time, timedelta
from http.client import HTTPException
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.error import URLError
from urllib.parse import urljoin, urlsplit

from lxml import html

from src.services.us_macro_calendar import (
    _ET,
    _FRESH,
    _MAX_STALE,
    _MONTHS,
    _RELEASE_TIME,
    _ScheduleError,
    _cached_sources,
    _fetch_schedule_html,
    _now,
    UsMacroCalendarSnapshot,
    UsMacroEvent,
    UsMacroMetric,
)

if TYPE_CHECKING:
    from src.config import Config

_BEA = "https://www.bea.gov"
_CURRENT = f"{_BEA}/news/schedule/full"
_NEXT = f"{_BEA}/news/schedule/next-year"
_YEAR = re.compile(r"Year ([0-9]{4})")
_DATED = re.compile(r"([a-z]+) ([0-9]{1,2})", re.I)
_MONTH = re.compile(r"([a-z]+) ([0-9]{4})$", re.I)
_QUARTER = re.compile(r"\b([1-4])(?:st|nd|rd|th) Quarter(?: and Year)? ([0-9]{4})\b", re.I)
_ESTIMATE = re.compile(r"\b(advance|second|third|updated|initial) estimate\b", re.I)
_NEWS_PATH = re.compile(r"^/news/[0-9]{4}/[a-z0-9-]+/?$")
_PUBLISHED_DATE = re.compile(r", ([a-z]+) ([0-9]{1,2}), ([0-9]{4})$", re.I)
_VALUE = re.compile(r"[+-]?[0-9]{1,6}(?:\.[0-9]{1,5})?")
_ORDINALS = {"1": "first", "2": "second", "3": "third", "4": "fourth"}
_MAX_RECENT_ARTICLES = 2
logger = logging.getLogger(__name__)


def _text(nodes, *, direct: bool = False) -> str:
    parts = nodes[0].xpath("./text()") if nodes and direct else nodes[0].itertext() if nodes else ()
    return " ".join(" ".join(parts).split())


def _source_link(href: str, page_url: str) -> str:
    candidate = urljoin(_BEA, href)
    target = urlsplit(candidate)
    if target.scheme == "https" and target.netloc in {"www.bea.gov", "bea.gov"} and _NEWS_PATH.fullmatch(target.path):
        return f"{_BEA}{target.path}"
    return page_url


def _release_identity(title: str) -> tuple[str, str, str] | None:
    if title.casefold().startswith("personal income and outlays,"):
        month = _MONTH.search(title)
        if month and month[1].lower() in _MONTHS:
            period = f"{month[2]}-{_MONTHS[month[1].lower()]:02}"
            return "pce", period, period
    elif title.casefold().startswith(("gdp (", "gross domestic product,")):
        quarter, estimate = _QUARTER.search(title), _ESTIMATE.search(title)
        if quarter and estimate:
            period = f"{quarter[2]}-Q{quarter[1]}"
            return "gdp", period, f"{period}:{estimate[1].lower()}"
    return None


def _parse_bea_schedule(body: bytes, *, year: int, source_url: str) -> tuple[UsMacroEvent, ...]:
    try:
        root = html.fromstring(body)
    except (ValueError, html.etree.ParserError) as exc:
        raise _ScheduleError("unrecognized_schedule") from exc
    tables = root.xpath("//table[@id='release-schedule-table']")
    if len(tables) != 1:
        raise _ScheduleError("unrecognized_schedule")
    table = tables[0]
    heading = _YEAR.fullmatch(_text(table.xpath("./thead/tr/th[1]")))
    if not heading or int(heading[1]) != year:
        raise _ScheduleError("unexpected_schedule_year")
    rows = table.xpath("./tbody/tr")
    if not 1 <= len(rows) <= 200:
        raise _ScheduleError("schedule_size")

    events = {}
    for row in rows:
        title = _text(row.xpath("./td[contains(concat(' ',normalize-space(@class),' '),' release-title ')]"))
        identity = _release_identity(title)
        if identity is None:
            continue
        kind, period, edition = identity
        date_cells = row.xpath("./td[contains(concat(' ',normalize-space(@class),' '),' scheduled-date ')]")
        if len(date_cells) != 1:
            raise _ScheduleError("unrecognized_release")
        release = _DATED.fullmatch(_text(date_cells[0].xpath("./div"), direct=True))
        time_label = _text(date_cells[0].xpath("./small"))
        clock = _RELEASE_TIME.fullmatch(time_label)
        if not release or not clock or not 1 <= int(clock[1]) <= 12:
            raise _ScheduleError("unrecognized_release")
        try:
            day = date(year, _MONTHS[release[1].lower()], int(release[2]))
            exact_time = time(int(clock[1]) % 12 + (12 if clock[3].lower() == "p" else 0), int(clock[2]))
        except (ValueError, KeyError) as exc:
            raise _ScheduleError("unrecognized_release") from exc
        links = row.xpath("./td[contains(@class,'field-scheduled-release-url')]//a/@href")
        official_url = _source_link(links[0], source_url) if links else source_url
        event_id = f"bea:{kind}:{edition}"
        event = UsMacroEvent(event_id, kind, day, datetime.combine(day, exact_time, tzinfo=_ET), title, "bea", official_url, period)
        old = events.setdefault(event_id, event)
        if old.scheduled_at != event.scheduled_at:
            raise _ScheduleError("duplicate_reference_period")
    if not events:
        raise _ScheduleError("empty_schedule")
    return tuple(sorted(events.values(), key=lambda event: (event.scheduled_at, event.kind)))


def _encode(events: tuple[UsMacroEvent, ...]) -> str:
    return json.dumps([
        [event.id, event.kind, event.scheduled_at.isoformat(), event.title, event.source_url, event.reference_period,
         [asdict(metric) for metric in event.metrics]]
        for event in events
    ])


def _decode(year: str, raw: str) -> tuple[UsMacroEvent, ...]:
    events = []
    for event_id, kind, stamp, title, url, period, *optional in json.loads(raw):
        time = datetime.fromisoformat(stamp)
        identity = _release_identity(title)
        if (
            time.utcoffset() is None or str(time.astimezone(_ET).year) != year
            or not identity or identity[:2] != (kind, period) or event_id != f"bea:{kind}:{identity[2]}"
        ):
            raise ValueError
        eastern = time.astimezone(_ET)
        source_url = url if url in {_CURRENT, _NEXT} else _source_link(url, _CURRENT)
        metrics = tuple(UsMacroMetric(**metric) for metric in optional[0]) if optional else ()
        events.append(UsMacroEvent(event_id, kind, eastern.date(), eastern, title, "bea", source_url, period, metrics))
    return tuple(events)


def _number(value: str) -> float | None:
    value = value.replace("−", "-")
    return float(value) if _VALUE.fullmatch(value) else None


def _metric(event: UsMacroEvent, key: str, actual: float, previous: float | None, prior: str) -> UsMacroMetric:
    return UsMacroMetric(
        key, actual, previous, "percent", event.reference_period, prior if previous is not None else None,
        event.source_url, event.source_url if previous is not None else None,
    )


def _table_rows(node) -> list[list[str]]:
    return [[_text([cell]) for cell in row.xpath("./th|./td")] for row in node.xpath(".//tr")]


def _pce_metric(event: UsMacroEvent, rows: list[list[str]]) -> UsMacroMetric | None:
    if len(rows) < 3 or rows[0] != ["Personal Income and Related Measures [Percent change from preceding month]"]:
        return None
    latest_day = date.fromisoformat(event.reference_period + "-01")
    previous_day = latest_day - timedelta(days=1)
    months = [_MONTHS.get(value.casefold()) for value in rows[1][1:]]
    if len(months) < 2 or months[-2:] != [previous_day.month, latest_day.month]:
        return None
    for row in rows[2:]:
        if row and row[0] == "PCE price index" and len(row) == len(rows[1]) and (actual := _number(row[-1])) is not None:
            return _metric(event, "pce_mom", actual, _number(row[-2]), previous_day.isoformat()[:7])
    return None


def _gdp_metric(event: UsMacroEvent, rows: list[list[str]], notes: str) -> UsMacroMetric | None:
    if len(rows) < 3 or len(rows[0]) != 1 or not rows[0][0].startswith("Real GDP and Related Measures"):
        return None
    current_year, quarter = event.reference_period.split("-Q")
    previous_year = str(int(current_year) - 1) if quarter == "1" else current_year
    previous_quarter = str(int(quarter) - 1 or 4)
    if f"from {previous_year}:Q{previous_quarter} to {current_year}:Q{quarter}" not in rows[0][0]:
        return None
    edition = event.id.rsplit(":", 1)[1]
    headings = [column.casefold() for column in rows[1]]
    expected = f"{edition} estimate"
    if expected not in headings:
        return None
    position = headings.index(expected)
    prior = re.search(
        rf"\bIn the {_ORDINALS[previous_quarter]} quarter(?: of {previous_year})?, real GDP "
        r"(increased|decreased)(?: at an annual rate of)? ([0-9]+(?:\.[0-9]+)?) percent\b", notes, re.I,
    )
    previous = float(prior[2]) * (-1 if prior[1].casefold() == "decreased" else 1) if prior else None
    for row in rows[2:]:
        if row and row[0] == "Real GDP" and position < len(row) and (actual := _number(row[position])) is not None:
            return _metric(event, "gdp_growth", actual, previous, f"{previous_year}-Q{previous_quarter}")
    return None


def _published_metric(event: UsMacroEvent, body: bytes) -> UsMacroMetric | None:
    root = html.fromstring(body)
    titles = [_release_identity(_text([node])) for node in root.xpath("//h1")]
    if _release_identity(event.title) not in titles:
        return None
    stamp = _PUBLISHED_DATE.search(_text(root.xpath("//*[contains(@class,'field--name-field-release-date')]")))
    if stamp is None or f"{stamp[3]}-{_MONTHS.get(stamp[1].lower(), 0):02}-{int(stamp[2]):02}" != event.date.isoformat():
        return None
    notes = " ".join(_text([node]) for node in root.xpath("//div[@id='home']//p")[:8])
    for table in root.xpath("//table"):
        rows = _table_rows(table)
        metric = _pce_metric(event, rows) if event.kind == "pce" else _gdp_metric(event, rows, notes)
        if metric is not None:
            return metric
    return None


def _published_recent_events(
    events: tuple[UsMacroEvent, ...], *, start: date, end: date, now: datetime,
) -> tuple[UsMacroEvent, ...]:
    eligible = [
        event for event in events if start <= event.date <= end and event.scheduled_at <= now
        and _NEWS_PATH.fullmatch(urlsplit(event.source_url).path)
    ][-_MAX_RECENT_ARTICLES:]
    metrics = {}
    for event in eligible:
        try:
            metric = _published_metric(event, _fetch_schedule_html(event.source_url))
        except (URLError, OSError, HTTPException, ValueError, html.etree.ParserError) as exc:
            logger.debug("BEA published result unavailable (%s)", type(exc).__name__)
            continue
        if metric is not None:
            metrics[event.id] = metric
    return tuple(replace(event, metrics=(metrics[event.id],)) if event.id in metrics else event for event in events)


def get_us_bea_calendar(
    *, start: date | None = None, end: date | None = None, now: datetime | None = None,
    config: Config | None = None, cache_only: bool = False,
) -> UsMacroCalendarSnapshot:
    """Read official schedules for the requested years without waiting for network."""
    if config is None:
        from src.config import get_config
        config = get_config()
    stamp = now or _now()
    if stamp.utcoffset() is None:
        stamp = stamp.replace(tzinfo=_ET)
    today = stamp.astimezone(_ET).date()
    start = start or today - timedelta(days=7)
    end = end or today + timedelta(days=30)
    if end < start or end - start > timedelta(days=370):
        raise ValueError("invalid calendar date range")

    requested = tuple(str(year) for year in range(start.year, end.year + 1))
    active_pages = {str(today.year): _CURRENT, str(today.year + 1): _NEXT}

    def fetch(year: str) -> tuple[UsMacroEvent, ...]:
        url = active_pages[year]
        events = _parse_bea_schedule(_fetch_schedule_html(url), year=int(year), source_url=url)
        return _published_recent_events(events, start=today - timedelta(days=7), end=today, now=stamp)

    db_path = Path(config.database_path).expanduser().resolve()
    path = db_path.with_name(f"{db_path.name}.us-bea-calendar.sqlite3")
    cached, pending = _cached_sources(
        path, stamp, source_ids=requested, refresh_sources=[year for year in requested if year in active_pages],
        cache_only=cache_only, fetch=fetch, decode=_decode, encode=_encode,
    )
    usable = [
        source for source in cached.values()
        if source.fetched_at and timedelta(0) <= stamp - source.fetched_at <= _MAX_STALE and source.events
    ]
    fresh = [source for source in usable if stamp - source.fetched_at < _FRESH]
    if len(fresh) == len(requested):
        status, reason = "ready", None
    elif not usable:
        status, reason = "unavailable", "refresh_pending" if pending else "schedule_unavailable"
    elif not fresh:
        status, reason = "stale", "cached_schedule_stale"
    else:
        status, reason = "partial", "refresh_pending" if pending else "source_partial"
    return UsMacroCalendarSnapshot(
        status, reason, min((source.fetched_at for source in usable), default=None),
        tuple(sorted(
            (event for source in usable for event in source.events if start <= event.date <= end),
            key=lambda event: (event.scheduled_at, event.kind),
        )),
        pending,
    )
