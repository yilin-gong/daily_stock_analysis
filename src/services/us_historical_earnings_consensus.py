"""Dated earnings outcomes and consensus from publicly visible MarketBeat tables."""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import monotonic, time
from typing import Any
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx
from lxml import etree, html

from src.services.us_filing_source import _Observation, _cache_path, _cached, _read_cache, _ticker

_LOG = logging.getLogger(__name__)
_BUNDLED = Path(__file__).with_name("us_historical_earnings_consensus.json")
_BASE = "https://www.marketbeat.com"
_ET = ZoneInfo("America/New_York")
_EXCHANGES = frozenset({"NASDAQ", "NYSE", "NYSEAMERICAN"})
_HEADING = ("Date", "Quarter", "Consensus Estimate", "Reported EPS", "Beat/Miss", "GAAP EPS",
            "Revenue Estimate", "Actual Revenue", "Details")
_QUARTER = re.compile(r"Q([1-4]) (20[0-9]{2})")
_CASH = re.compile(r"(-?)\$([0-9]{1,5}(?:,[0-9]{3})*(?:\.[0-9]{1,5})?)\s*([TKMB]?)")
_MISSING_ACTUAL = frozenset({"", "-", "–", "—", "n/a"})
_REPORT = re.compile(r"/earnings/reports/(20[0-9]{2})-([0-9]{1,2})-([0-9]{1,2})-[a-z0-9][a-z0-9-]{2,100}/")
_HEADERS = {"User-Agent": "DailyStockAnalysis Source Reader (https://github.com/ZhuLinsen/daily_stock_analysis)",
            "Accept": "text/html", "Accept-Encoding": "identity"}
_MAX_BYTES = 1_250_000
_LIMIT = 24
_TTL = 12 * 3600
_EDITION_LIMIT = 4
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="marketbeat-earnings")
_LOCK = Lock()
_JOBS: dict[tuple, Future] = {}


def _text(node) -> str:
    return " ".join(" ".join(node.itertext()).split())


def _instant(value: object) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
        return stamp.astimezone(timezone.utc) if isinstance(stamp, datetime) and stamp.utcoffset() is not None else None
    except (OverflowError, ValueError):
        return None


def _date(value: object) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _amount(text: str, *, revenue: bool) -> int | float | None:
    match = _CASH.fullmatch(text)
    if not match or bool(match[3]) != revenue:
        return None
    try:
        amount = Decimal(match[1] + match[2].replace(",", "")) * {
            "": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000, "T": 1_000_000_000_000,
        }[match[3]]
        if revenue and amount <= 0:
            return None
        return int(amount) if amount == int(amount) else float(amount)
    except (InvalidOperation, ValueError, OverflowError):
        return None


def _marketbeat_report_url(value: str, report_day: date) -> str | None:
    try:
        parsed = urlsplit(urljoin(_BASE, value))
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.netloc != "www.marketbeat.com" or parsed.query or parsed.fragment:
        return None
    match = _REPORT.fullmatch(parsed.path)
    if not match or tuple(map(int, match.groups())) != (report_day.year, report_day.month, report_day.day):
        return None
    return _BASE + parsed.path


def _marketbeat_rows(document, symbol: str, exchange: str, observed_at: datetime) -> list[dict]:
    label = symbol.replace(".", "-")
    page = f"{_BASE}/stocks/{exchange}/{label}/earnings/"
    canonical = document.xpath('//link[@rel="canonical"]/@href')
    headings = [_text(node) for node in document.xpath("//h1")]
    if canonical != [page] or len(headings) != 1 or not re.search(rf"\({re.escape(label)}\) Earnings Date", headings[0]):
        return []
    tables = [table for table in document.xpath("//table")[:25]
              if tuple(_text(cell) for cell in table.xpath("./thead/tr/th")) == _HEADING]
    if len(tables) != 1:
        return []
    candidates: dict[tuple[int, int], dict | None] = {}
    for row in tables[0].xpath("./tbody/tr")[:_LIMIT]:
        cells = row.xpath("./td")
        if len(cells) != len(_HEADING) or not (quarter := _QUARTER.fullmatch(_text(cells[1]))):
            continue
        try:
            reported = datetime.strptime(_text(cells[0]), "%m/%d/%Y").date()
        except ValueError:
            continue
        if reported > observed_at.astimezone(_ET).date():
            continue
        links = cells[8].xpath(".//a/@href")
        if len(links) != 1 or not (report_url := _marketbeat_report_url(links[0], reported)):
            continue
        estimates = {}
        for metric, estimate_index, actual_index in (("eps", 2, 3), ("revenue", 6, 7)):
            actual_text = _text(cells[actual_index])
            actual = _amount(actual_text, revenue=metric == "revenue")
            estimate = _amount(_text(cells[estimate_index]), revenue=metric == "revenue")
            if estimate is not None and (actual is not None or actual_text.casefold() in _MISSING_ACTUAL):
                estimates[metric] = {"actual": actual, "estimate": estimate}
        if not estimates:
            continue
        number, year = map(int, quarter.groups())
        values = {"symbol": symbol, "fiscal_year": year, "fiscal_quarter": number, "report_date": reported.isoformat(),
                  "known_by": observed_at.isoformat(), "pairs": estimates, "source_url": page, "provider_report_url": report_url}
        if candidates.setdefault((year, number), values) != values:
            candidates[(year, number)] = None
    return [item for item in candidates.values() if item is not None]


def _periods(quarters: Sequence[Mapping]) -> dict[tuple[int, int], dict | None]:
    """Normalize independently authenticated filing periods from the same stock."""
    result: dict[tuple[int, int], dict | None] = {}
    for row in quarters:
        if not isinstance(row, Mapping):
            continue
        year, number = row.get("fiscal_year"), row.get("fiscal_quarter")
        end = _date(row.get("period_end"))
        filing = row.get("filing")
        if not (
            type(year) is int and type(number) is int and number in range(1, 5) and end and abs(year - end.year) <= 1
            and row.get("currency") == "USD" and isinstance(filing, Mapping) and isinstance(filing.get("url"), str)
        ):
            continue
        when = _date(filing.get("filed"))
        if not when or not end <= when or not filing["url"].startswith("https://"):
            continue
        item = {"period_end": end.isoformat(), "filed": when.isoformat(), "period_source_url": filing["url"]}
        key = (year, number)
        previous = result.setdefault(key, item)
        if previous is not None and previous["period_end"] != item["period_end"]:
            result[key] = None
    return result


def _bind(rows: list[dict], quarters: Sequence[Mapping]) -> list[dict]:
    anchors = _periods(quarters)
    results = []
    for row in rows:
        if not (proof := anchors.get((row["fiscal_year"], row["fiscal_quarter"]))):
            continue
        end, issued, reported = (_date(value) for value in (proof["period_end"], proof["filed"], row["report_date"]))
        if not (end and issued and reported and 1 <= (reported - end).days <= 120 and -30 <= (reported - issued).days <= 14):
            continue
        for metric, values in row["pairs"].items():
            results.append({
                **values, "symbol": row["symbol"], "period_end": proof["period_end"],
                "fiscal_year": row["fiscal_year"], "fiscal_quarter": row["fiscal_quarter"], "report_date": row["report_date"],
                "known_by": row["known_by"], "currency": "USD", "source": "marketbeat", "source_url": row["source_url"],
                "provider_report_url": row["provider_report_url"], "period_source_url": proof["period_source_url"],
                "metric": metric, "basis": "provider_comparable" if metric == "eps" else "reported",
            })
    return results


def _download(symbol: str, exchange: str) -> _Observation:
    if exchange not in _EXCHANGES or _ticker(symbol) != symbol:
        return _Observation(reason="unsupported_symbol")
    url = f"{_BASE}/stocks/{exchange}/{symbol.replace('.', '-')}/earnings/"
    try:
        deadline = monotonic() + 4
        with httpx.stream("GET", url, headers=_HEADERS, timeout=2.5, follow_redirects=False) as response:
            if response.status_code != 200 or "text/html" not in response.headers.get("Content-Type", ""):
                return _Observation(reason="not_found" if response.status_code == 404 else "source_unavailable")
            body = bytearray()
            for chunk in response.iter_bytes(32_768):
                if len(body) + len(chunk) > _MAX_BYTES or monotonic() > deadline:
                    return _Observation(reason="source_unavailable")
                body.extend(chunk)
        observed = datetime.now(timezone.utc)
        rows = _marketbeat_rows(html.fromstring(bytes(body)), symbol, exchange, observed)
        return _Observation({"rows": rows}) if rows else _Observation(reason="no_verified_pairs")
    except (httpx.HTTPError, OSError, ValueError, etree.LxmlError) as error:
        _LOG.debug("Public earnings consensus unavailable (%s)", type(error).__name__)
        return _Observation(reason="source_unavailable")


@lru_cache(maxsize=1)
def _bundled() -> dict:
    try:
        if _BUNDLED.stat().st_size > 1_000_000:
            return {}
        document = json.loads(_BUNDLED.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return document.get("symbols", {}) if isinstance(document, dict) and document.get("version") == 1 else {}


def _collect(symbol: str, exchange: str | None) -> _Observation:
    if exchange in _EXCHANGES:
        return _download(symbol, exchange)
    # An unknown exchange is tried only for a known stock in a user-opened
    # report. Do not guess a symbol from arbitrary search results.
    first = _download(symbol, "NASDAQ")
    return _download(symbol, "NYSE") if first.reason == "not_found" else first


def _retain_editions(current: list[dict], new: list[dict]) -> list[dict]:
    editions: dict[tuple[int, int], dict[tuple[str, bool], list[dict]]] = defaultdict(lambda: defaultdict(list))
    fields = ("pairs", "report_date", "source_url", "provider_report_url")
    for row in sorted([*current, *new], key=lambda value: value["known_by"]):
        quarter = editions[row["fiscal_year"], row["fiscal_quarter"]]
        for metric, values in row["pairs"].items():
            observation = {**row, "pairs": {metric: values}}
            history = quarter[metric, values["actual"] is None]
            if not history or any(history[-1][field] != observation[field] for field in fields):
                history.append(observation)
    quarters = sorted(editions.keys(), reverse=True)[:_LIMIT]
    # Preserve the earliest observed version separately from the latest revisions.
    retained = []
    for quarter in quarters:
        for history in editions[quarter].values():
            retained.append(history[0])
            retained.extend(history[1:][-(_EDITION_LIMIT - 1):])
    return retained


def _refresh(symbol: str, exchange: str | None, previous: list[dict]) -> _Observation:
    result = _collect(symbol, exchange)
    if result.data is None:
        return result
    return _Observation({"rows": _retain_editions(previous, result.data["rows"])})


def _cached_rows(symbol: str, exchange: str | None, db_manager, *, refresh: bool, wait: bool) -> tuple[list[dict], bool]:
    path = _cache_path(db_manager)
    if path is None:
        return [], False
    path = path.with_name(path.name.removesuffix(".us-edgar.sqlite3") + ".us-earnings-consensus.sqlite3")
    key = f"marketbeat-earnings-v1:{symbol}"
    cached = _read_cache(path, key)
    current = (cached.observation.data or {}).get("rows", []) if cached else []
    if not refresh or (cached and cached.expires > time()):
        return current, False
    scope = path, key
    with _LOCK:
        for finished in [item for item, future in _JOBS.items() if future.done()]:
            del _JOBS[finished]
        task = _JOBS.get(scope)
        if task is None and len(_JOBS) < 2:
            task = _JOBS[scope] = _POOL.submit(_cached, path, key, _TTL, lambda: _refresh(symbol, exchange, current))
    if task is None:
        return current, False
    try:
        result = task.result(timeout=0.75 if wait else 0)
    except TimeoutError:
        return current, True
    return (result.data or {}).get("rows", []), False


def get_historical_earnings_consensus(
    symbol: str, *, as_of: datetime, db_manager=None, quarters: Sequence[Mapping] | None = None, live: bool = False,
) -> list[dict[str, Any]]:
    """Return only complete same-source pairs visible by the requested report cutoff."""
    rows, _ = read_historical_earnings_consensus(symbol, as_of=as_of, db_manager=db_manager, quarters=quarters, live=live)
    return [row for row in rows if row["actual"] is not None][:2 * _LIMIT]


def read_historical_earnings_consensus(
    symbol: str, *, as_of: datetime, db_manager=None, quarters: Sequence[Mapping] | None = None, live: bool = False,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Return complete pairs, standalone estimates, and periods an in-flight request may fill."""
    code, cutoff = _ticker(symbol), _instant(as_of)
    if not code or cutoff is None or cutoff > datetime.now(timezone.utc):
        return [], set()
    bundle = _bundled().get(code, {})
    snapshot = bundle.get("items", [])
    matched = _periods(quarters) if quarters is not None else None
    if matched is not None:
        snapshot = [row for row in snapshot if (anchor := matched.get((row["fiscal_year"], row["fiscal_quarter"])))
                    and anchor["period_end"] == row["period_end"]]
    active = []
    pending_periods = set()
    # A report with a frozen historical observation cannot see a new website
    # read. A live view with independently known quarter dates can refresh.
    if matched and (eligible_periods := {anchor["period_end"] for anchor in matched.values() if anchor}):
        rows, pending = _cached_rows(code, bundle.get("exchange"), db_manager, refresh=live, wait=not snapshot)
        active = _bind(rows, quarters)
        if live and pending:
            pending_periods = eligible_periods
    if live:
        cutoff = datetime.now(timezone.utc)
    verified = {}
    for item in active + snapshot:
        if (stamp := _instant(item.get("known_by"))) is not None and stamp <= cutoff:
            identity = item["period_end"], item["metric"], item["actual"] is None
            previous = verified.get(identity)
            if previous is None or stamp > _instant(previous["known_by"]):
                verified[identity] = item
    observations = sorted(verified.values(), key=lambda row: (row["period_end"], row["metric"]), reverse=True)
    return observations, pending_periods
