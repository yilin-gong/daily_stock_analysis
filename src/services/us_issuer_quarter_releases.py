"""Verified U.S. GAAP quarter figures from public earnings releases."""

from __future__ import annotations

import json
import re
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import time as wall_time
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests
from lxml import etree, html

from src.services.us_filing_source import _MAX_STALE_AGE, _Observation, _cache_path, _cached, _read_cache
from src.services.us_public_call_materials import _Q4_REPORTS, _download, _q4_rows
from src.services.us_quarterly_earnings import _ROWS, _quarter_index

_ET = ZoneInfo("America/New_York")
_ARCHIVES = {"NVDA": "https://investor.nvidia.com", "AAPL": "https://investor.apple.com"}
_SOURCE = {"NVDA": "NVIDIA Newsroom", "AAPL": "Apple Newsroom"}
_QUARTER = ("first", "second", "third", "fourth")
_TYPES = "|".join(f"{quarter.title()} Quarter" for quarter in _QUARTER)
_MONTHS = "January February March April May June July August September October November December".split()
_MONTH_DAY = rf"(?:{'|'.join(_MONTHS)})\s+[0-9]{{1,2}}"
_DATED = rf"{_MONTH_DAY},?\s+[0-9]{{4}}"
_YEAR = r"20[0-9]{2}"
_NUM = r"\d+(?:\.\d+)?"
_ARCHIVE_YEARS = 5  # Includes date adjacency and later releases filtered from historical views.
_MAX_ARTICLES = _ARCHIVE_YEARS * 4
_TTL = 6 * 3600
_WAIT = 3.5
_BUNDLED = Path(__file__).with_name("us_issuer_quarter_releases.json")
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="issuer-earnings-releases")
_LOCK = Lock()
_JOBS: dict[tuple, Future] = {}
_ADJUSTED = re.compile(r"\b(?:adjusted|non.GAAP|excluding|excludes)\b", re.I)
_ADJUSTED_GROWTH_ONLY = re.compile(
    rf",\s*(?:up|down) {_NUM} percent year over year on an adjusted basis[.]?(?:\s+[1-9])?\s*$", re.I,
)
# The SEC acceptance clock establishes when each original Item 2.02 earnings
# exhibit was available on EDGAR, independently of the issuer website.
_SAME_DAY_EXHIBITS = {
    "NVDA": {
        "cik": "0001045810", "accession": "0001045810-26-000088",
        "fiscal_year": 2027, "fiscal_quarter": 3, "period_start": "2026-07-27", "period_end": "2026-10-25",
        "accepted_at": "2026-11-17T21:20:51+00:00", "exhibit": "q3fy27pr.htm",
        "metrics": {"revenue": 115_844_000_000, "net_income": 65_287_000_000, "diluted_eps": 2.70},
        "comparison_eps": {"2025-10-26": 1.30},
    },
    "CRDO": {
        "cik": "0001807794", "accession": "0001628280-26-076473",
        "fiscal_year": 2027, "fiscal_quarter": 2, "period_start": "2026-08-02", "period_end": "2026-10-31",
        "accepted_at": "2026-12-01T21:11:31+00:00", "exhibit": "credoq22027ex-991.htm",
        "metrics": {"revenue": 540_189_000, "net_income": 156_977_000, "diluted_eps": .80, "gross_profit": 345_018_000},
        "comparison_metrics": {
            "2026-08-01": {"revenue": 479_003_000, "net_income": 129_425_000, "diluted_eps": .67,
                           "gross_profit": 309_080_000, "gross_margin_pct": 100 * 309_080 / 479_003},
            "2025-11-01": {"revenue": 268_027_000, "net_income": 82_636_000, "diluted_eps": .44,
                           "gross_profit": 181_046_000, "gross_margin_pct": 100 * 181_046 / 268_027},
        },
    },
    "AAPL": {
        "cik": "0000320193", "accession": "0000320193-26-000024",
        "fiscal_year": 2026, "fiscal_quarter": 4, "period_start": "2026-06-28", "period_end": "2026-09-26",
        "accepted_at": "2026-11-02T21:30:23+00:00", "exhibit": "a8-kex991q4202609262026.htm",
        "metrics": {"revenue": 114_477_000_000, "net_income": 30_711_000_000, "diluted_eps": 2.10},
        "comparison_eps": {"2025-09-27": 1.85},
    },
}
_NEE_EXHIBITS = (
    {
        "cik": "0000753308", "accession": "0000753308-26-000007",
        "fiscal_year": 2025, "fiscal_quarter": 4, "period_start": "2025-10-01", "period_end": "2025-12-31",
        "accepted_at": "2026-01-27T12:39:36+00:00", "exhibit": "neeq42025exhibit99.htm", "exhibit_number": "99",
        "metrics": {"revenue": 6_500_000_000, "diluted_eps": 0.73},
        "comparison_eps": {"2024-12-31": 0.58},
    },
    {
        "cik": "0000753308", "accession": "0000753308-25-000003",
        "fiscal_year": 2024, "fiscal_quarter": 4, "period_start": "2024-10-01", "period_end": "2024-12-31",
        "accepted_at": "2025-01-24T12:34:21+00:00", "exhibit": "neeq42024exhibit99.htm", "exhibit_number": "99",
        "metrics": {"revenue": 5_385_000_000, "diluted_eps": 0.58},
        "comparison_eps": {"2023-12-31": 0.59},
    },
)


@dataclass(frozen=True)
class _Link:
    year: int
    quarter: int
    url: str


def _clean(value: str) -> str:
    return " ".join(value.split())


def _date(value: str) -> date | None:
    if not re.fullmatch(_DATED, value, re.I):
        return None
    try:
        return datetime.strptime(value.replace(",", ""), "%B %d %Y").date()
    except ValueError:
        return None


def _url(value: object, symbol: str, quarter: int, year: int) -> str | None:
    if not isinstance(value, str) or len(value) > 300:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.query or parsed.fragment:
        return None
    word = _QUARTER[quarter - 1]
    if symbol == "NVDA" and parsed.netloc == "nvidianews.nvidia.com" and re.fullmatch(
        rf"/news/nvidia-announces-financial-results-for-{word}-quarter-(?:and-)?fiscal-{year}/?", parsed.path,
    ):
        return value
    if symbol == "AAPL" and parsed.netloc in ("www.apple.com", "images.apple.com") and re.fullmatch(
        rf"/newsroom/{year}/(?:0[1-9]|1[012])/apple-reports-{word}-quarter-results/?", parsed.path,
    ):
        return value
    return None


def _directory(symbol: str, year: int, get) -> list[_Link] | None:
    try:
        rows = _q4_rows(get, _ARCHIVES[symbol], _Q4_REPORTS, "GetFinancialReportListResult", year, reportTypes=_TYPES)
    except (OSError, TypeError, ValueError, requests.RequestException):
        return None
    links: dict[int, set[str]] = {}
    for row in rows[:20]:
        if not isinstance(row, dict) or str(row.get("ReportYear")) != str(year) or not isinstance(row.get("Documents"), list):
            continue
        subtype = row.get("ReportSubType")
        quarters = [i for i, word in enumerate(_QUARTER, start=1) if subtype == f"{word.title()} Quarter"]
        if not quarters:
            continue
        quarter = quarters[0]
        for document in row["Documents"][:25]:
            if (
                isinstance(document, dict) and document.get("DocumentCategory") == "news"
                and document.get("DocumentTitle") == "Press Release"
                and (link := _url(document.get("DocumentPath"), symbol, quarter, year))
            ):
                links.setdefault(quarter, set()).add(link)
    return [_Link(year, quarter, urls.pop()) for quarter, urls in links.items() if len(urls) == 1]


def _text(node) -> str:
    return _clean(" ".join(node.itertext()))


def _class(name: str) -> str:
    return f'contains(concat(" ", normalize-space(@class), " "), " {name} ")'


def _cells(table) -> list[list[str]]:
    return [values for row in table.xpath("./tbody/tr|./thead/tr|./tr")
            if (values := [part for cell in row.xpath("./td|./th") if (part := _text(cell))])]


def _number(value: str, scale: int = 1) -> int | float | None:
    value = value.strip().removeprefix("$").strip().removesuffix("%").strip()
    if not re.fullmatch(r"-?\d[\d,]*(?:\.\d+)?|\(\d[\d,]*(?:\.\d+)?\)", value):
        return None
    try:
        amount = Decimal(value.replace(",", "").replace("(", "-").replace(")", "")) * scale
        return int(amount) if amount == int(amount) else float(amount)
    except (InvalidOperation, OverflowError):
        return None


def _money(match: re.Match) -> int | float | None:
    return _number(match[1], 1_000_000_000 if match[2].lower() == "billion" else 1_000_000)


def _nvidia_gaap(rows: list[list[str]], link: _Link) -> dict:
    if not rows or rows[0] != ["GAAP"] or len(rows) < 3 or len(rows[1]) < 3:
        return {}
    heading = rows[1]
    key = heading[1]
    if key not in {f"Q{link.quarter} FY{link.year % 100:02}", f"Q{link.quarter} FY{link.year}"}:
        return {}
    if "in billions" in heading[0].lower():
        scale = 1_000_000_000
    elif "in millions" in heading[0].lower():
        scale = 1_000_000
    else:
        return {}
    names = {"revenue": "revenue", "net income": "net_income", "gross margin": "gross_margin_pct",
             "diluted earnings per share": "diluted_eps", "diluted eps": "diluted_eps"}
    metrics = {}
    for row in rows[2:14]:
        if len(row) == len(heading) and (name := names.get(row[0].lower().rstrip("*†‡ "))):
            if (value := _number(row[1], scale if name in ("revenue", "net_income") else 1)) is not None:
                metrics[name] = value
    return metrics


def _period_columns(rows: list[list[str]], period_end: date) -> list[date]:
    """Admit only tables where the first explicitly dated column is the quarter."""
    for index, row in enumerate(rows[:12]):
        if not row or not re.fullmatch(r"(?:Three Months|Quarter) Ended", row[0], re.I):
            continue
        if len(rows) <= index + 1:
            continue
        heading = rows[index + 1]
        if heading and all(re.fullmatch(_MONTH_DAY + ",?", token, re.I) for token in heading):
            years = rows[index + 2] if len(rows) > index + 2 else []
            if len(years) == len(heading) and all(re.fullmatch(_YEAR, year) for year in years):
                heading = [f"{label} {year}" for label, year in zip(heading, years, strict=True)]
        dates = [day for token in heading if (day := _date(token)) is not None]
        if dates and len(dates) == len(heading) and dates[0] == period_end:
            return dates
    return []


def _metric_values(values: list[str], scales: int, columns: int) -> list[int | float | None]:
    tokens: list[str] = []
    for item in values:
        if item == "$":
            continue
        if item == ")" and tokens and tokens[-1].startswith("("):
            tokens[-1] += item
        else:
            tokens.append(item)
    if len(tokens) != columns:
        return []
    return [_number(token, scales) for token in tokens]


def _nvidia_financials(tables: list[list[list[str]]], end: date) -> tuple[dict, dict]:
    metrics, comparison = {}, {}
    for table in tables:
        if len(table) < 3 or table[0] != ["NVIDIA CORPORATION"] or not table[1] or not table[2]:
            continue
        title, units = table[1][0].upper(), table[2][0].lower()
        kind = "income" if title.endswith("STATEMENTS OF INCOME") else "cash" if title.endswith("STATEMENTS OF CASH FLOWS") else None
        if kind is None or "in millions" not in units or not (columns := _period_columns(table, end)):
            continue
        amounts = ({"revenue": "revenue", "net income": "net_income", "gross profit": "gross_profit"} if kind == "income"
                   else {"net cash provided by operating activities": "operating_cash_flow",
                         "net cash provided by (used in) operating activities": "operating_cash_flow"})
        eps = False
        for row in table:
            if not row:
                continue
            label = row[0].lower()
            if "net income per share" in label or "earnings per share" in label:
                eps = kind == "income"
            elif "weighted average shares" in label or "shares used" in label:
                eps = False
            name = "diluted_eps" if eps and label == "diluted" else amounts.get(label)
            if name and (values := _metric_values(row[1:], 1 if name == "diluted_eps" else 1_000_000, len(columns))) and values[0] is not None:
                metrics[name] = values[0]
                if name == "diluted_eps" and len(columns) >= 2 and 350 <= (end - columns[1]).days <= 380 and values[1] is not None:
                    comparison[columns[1].isoformat()] = values[1]
    return metrics, comparison


def _nvda(document, link: _Link) -> tuple[date, date, dict, dict] | None:
    titles = [_text(heading) for heading in document.xpath("//h1")]
    name = _QUARTER[link.quarter - 1].title()
    title = rf"NVIDIA Announces Financial Results for {name} Quarter(?: and)? Fiscal {link.year}"
    if not any(re.fullmatch(title, item, re.I) for item in titles):
        return None
    dates = document.xpath(f'//*[{_class("article-date")}]')
    bodies = document.xpath(f'//*[{_class("article-body")}]')
    if len(dates) != 1 or len(bodies) != 1 or not (published := _date(_text(dates[0]))):
        return None
    paragraphs = [_text(node) for node in bodies[0].xpath(".//p")[:16]]
    dated = [match[1] for line in paragraphs if (match := re.search(
        rf"NVIDIA\s*\(NASDAQ\s*:\s*NVDA\).*?{name} quarter ended\s+({_DATED})", line, re.I,
    ))]
    if len(dated) != 1 or not (end := _date(dated[0])):
        return None
    tables = [_cells(table) for table in bodies[0].xpath(".//table")[:10]]
    gaap = [metrics for table in tables if (metrics := _nvidia_gaap(table, link))]
    exact, comparison = _nvidia_financials(tables, end)
    metrics = (gaap[0] if len(gaap) == 1 else {}) | exact
    return end, published, metrics, comparison


def _apple(document, link: _Link) -> tuple[date, date, dict, dict] | None:
    word = _QUARTER[link.quarter - 1]
    titles = [_text(heading) for heading in document.xpath("//h1")]
    if not any(re.fullmatch(rf"Apple reports {word} quarter results", title, re.I) for title in titles):
        return None
    dates = document.xpath(f'//*[{_class("category-eyebrow__date")}]')
    sections = document.xpath(f'//*[{_class("pagebody-copy")}]')
    if len(dates) != 1 or not sections or not (published := _date(_text(dates[0]))):
        return None
    lead = _text(sections[0])
    dated = re.search(rf"\bfiscal {link.year} {word} quarter ended ({_DATED})", lead, re.I)
    if not dated or not (end := _date(dated[1])):
        return None
    metrics = {}
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", lead):
        if not _ADJUSTED.search(sentence):
            if revenue := re.search(rf"\bquarterly revenue (?:of|was) \$({_NUM}) (billion|million)\b", sentence, re.I):
                metrics.setdefault("revenue", _money(revenue))
            if margin := re.match(rf"(?:Company |Quarterly )?gross margin was ({_NUM}) percent\b", sentence, re.I):
                metrics.setdefault("gross_margin_pct", _number(margin[1]))
        if eps := re.search(
            rf"\b(quarterly )?(?:diluted earnings per share|earnings per diluted share) (?:of|was|were) \$({_NUM})(?=[\s.,;]|$)",
            sentence, re.I,
        ):
            before, after = sentence[:eps.start()], sentence[eps.end():]
            if _ADJUSTED.search(before) or (_ADJUSTED.search(after) and not _ADJUSTED_GROWTH_ONLY.fullmatch(after)):
                continue
            if eps[1] or not re.search(r"\b(?:full.year|annual|fiscal year|last year|prior.year quarter)\b", before, re.I):
                metrics.setdefault("diluted_eps", _number(eps[2]))
    return end, published, {name: value for name, value in metrics.items() if value is not None}, {}


def _article(symbol: str, link: _Link, get) -> dict | None:
    try:
        document = html.fromstring(_download(get, link.url))
        parsed = (_nvda if symbol == "NVDA" else _apple)(document, link)
    except (OSError, TypeError, ValueError, etree.LxmlError, requests.RequestException):
        return None
    if not parsed:
        return None
    end, published, metrics, comparison = parsed
    if not 1 <= (published - end).days <= 120:
        return None
    # Issuers publish dates on these pages, but neither provides a trustworthy
    # time in the release. A same-day report must not receive the new figures.
    known_by = datetime.combine(published + timedelta(days=1), time.min, tzinfo=_ET)
    return {"symbol": symbol, "fiscal_year": link.year, "fiscal_quarter": link.quarter, "period_end": end.isoformat(),
            "published_date": published.isoformat(), "published_at": None, "known_by": known_by.isoformat(),
            "source_url": link.url, "source_label": _SOURCE[symbol], "accounting_basis": "us_gaap", "currency": "USD",
            "metrics": metrics, "comparison_eps": comparison}


def _collect(symbol: str, year: int, get) -> _Observation:
    top = year + int(symbol == "NVDA")
    years = range(top, top - _ARCHIVE_YEARS, -1)
    with ThreadPoolExecutor(max_workers=4) as fetch:
        directories = list(fetch.map(lambda current: _directory(symbol, current, get), years))
        links = sorted((link for directory in directories if directory for link in directory),
                       key=lambda item: (item.year, item.quarter), reverse=True)[:_MAX_ARTICLES]
        candidates = list(fetch.map(lambda link: _article(symbol, link, get), links))
    parsed = {(row["fiscal_year"], row["fiscal_quarter"]): row for row in candidates if row is not None}
    result = []
    for (fiscal_year, quarter), item in parsed.items():
        previous = (fiscal_year, quarter - 1) if quarter > 1 else (fiscal_year - 1, 4)
        prior = parsed.get(previous)
        if not prior or not item["metrics"]:
            continue
        start = date.fromisoformat(prior["period_end"]) + timedelta(days=1)
        end = date.fromisoformat(item["period_end"])
        if 75 <= (end - start).days + 1 <= 112:
            result.append({**item, "period_start": start.isoformat()})
    if not result:
        return _Observation(reason="issuer_release_unavailable")
    return _Observation({"items": result})


@lru_cache(maxsize=1)
def _bundled_releases() -> dict[str, _Observation]:
    try:
        if _BUNDLED.stat().st_size > 200_000:
            return {}
        payload = json.loads(_BUNDLED.read_text(encoding="utf-8"))
        observed = datetime.fromisoformat(payload["retrieved_at"])
        if observed.utcoffset() is None:
            return {}
        return {
            symbol: _Observation({"items": [row for row in items if row.get("symbol") == symbol and _url(
                row.get("source_url"), symbol, row["fiscal_quarter"], row["fiscal_year"],
            )]}, "stale_source", observed.timestamp())
            for symbol, items in payload["releases"].items() if symbol in _ARCHIVES and isinstance(items, list)
        }
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return {}


def _visible(symbol: str, observation: _Observation, as_of: datetime) -> list[dict]:
    items = [item for item in (observation.data or {}).get("items", ()) if datetime.fromisoformat(item["known_by"]) <= as_of]
    exhibits = _NEE_EXHIBITS if symbol == "NEE" else (_SAME_DAY_EXHIBITS.get(symbol),)
    for exhibit in exhibits:
        if not exhibit or any((item["fiscal_year"], item["fiscal_quarter"]) == (
            exhibit["fiscal_year"], exhibit["fiscal_quarter"],
        ) for item in items):
            continue
        accepted = datetime.fromisoformat(exhibit["accepted_at"])
        if accepted <= as_of:
            row = deepcopy(exhibit)
            filename = row.pop("exhibit")
            exhibit_number = row.pop("exhibit_number", "99.1")
            accession = row["accession"].replace("-", "")
            items.append({
                **row, "symbol": symbol, "form": "8-K", "source_kind": "sec_filing",
                "source_url": f"https://www.sec.gov/Archives/edgar/data/{int(row['cik'])}/{accession}/{filename}",
                "source_label": f"SEC EDGAR · Form 8-K Exhibit {exhibit_number}", "accounting_basis": "us_gaap", "currency": "USD",
                "published_date": accepted.astimezone(_ET).date().isoformat(), "published_at": None, "known_by": row["accepted_at"],
            })
    ordered = sorted(items, key=lambda item: item["period_end"], reverse=True)
    if not ordered:
        return []
    newest = ordered[0]
    latest_index = _quarter_index(newest["fiscal_year"], newest["fiscal_quarter"])
    return [row for row in ordered if 0 <= latest_index - _quarter_index(row["fiscal_year"], row["fiscal_quarter"]) < _ROWS][:_ROWS]


def _view(result: dict, observation: _Observation, as_of: datetime) -> dict:
    items = _visible(result["symbol"], observation, as_of)
    if observation.data is None and not items:
        if observation.reason == "provider_pending":
            return {**result, "status": "pending", "reason": "source_pending"}
        return {**result, "reason": observation.reason}
    reason = "stale_source" if observation.reason == "stale_source" else "limited_quarter_coverage" if len(items) < _ROWS else None
    fetched = datetime.fromtimestamp(observation.observed_at, tz=timezone.utc).isoformat() if observation.observed_at is not None else None
    return {**result, "status": "partial" if items and reason else "available" if items else "unavailable",
            "reason": reason if items else "no_verified_releases_before_cutoff", "items": items, "source_fetched_at": fetched,
            "source_quality": "stale" if observation.reason == "stale_source" else "fresh"}


def _with_archived_rows(symbol: str, observation: _Observation, archive: _Observation | None, as_of: datetime) -> _Observation:
    if observation.data is None or archive is None:
        return observation
    editions = {(row["fiscal_year"], row["fiscal_quarter"]) for row in _visible(symbol, observation, as_of)}
    older = [row for row in _visible(symbol, archive, as_of) if (row["fiscal_year"], row["fiscal_quarter"]) not in editions]
    if not older:
        return observation
    return _Observation({**observation.data, "items": [*observation.data.get("items", ()), *older]},
                        observation.reason, observation.observed_at)


def get_issuer_quarter_releases(
    symbol: str, *, as_of: datetime, db_manager=None, request_get=None,
) -> dict[str, Any]:
    """Return recent official releases whose existence is proved by the cutoff."""
    code = symbol.strip().upper().removesuffix(".US") if isinstance(symbol, str) else ""
    result = {"symbol": code, "status": "unavailable", "reason": "unsupported_symbol", "source": "issuer_press_release",
              "source_fetched_at": None, "source_quality": "unavailable", "items": []}
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        return result
    if code in ("NEE", "CRDO"):
        return _view(result, _Observation({"items": []}), as_of)
    if code not in _ARCHIVES:
        return result
    year = as_of.astimezone(_ET).year
    path = _cache_path(db_manager)
    if path is not None:
        path = path.with_name(path.name.removesuffix(".us-edgar.sqlite3") + ".us-issuer-earnings.sqlite3")
    key = f"issuer-releases-v2:{code}:{year}"
    archive = _bundled_releases().get(code)
    cached = _read_cache(path, key)
    if cached and cached.observation.data is not None and cached.expires > wall_time():
        return _view(result, _with_archived_rows(code, cached.observation, archive, as_of), as_of)
    fallback = archive
    if cached and cached.observation.data is not None and cached.observed_at >= wall_time() - _MAX_STALE_AGE:
        stale_cache = _Observation(cached.observation.data, "stale_source", cached.observed_at)
        fallback = _with_archived_rows(code, stale_cache, archive, as_of)
    scope = (path, key)
    get = request_get or requests.get
    with _LOCK:
        for completed in [running for running, future in _JOBS.items() if future.done()]:
            del _JOBS[completed]
        future = _JOBS.get(scope)
        if future is None and len(_JOBS) < 2:
            future = _JOBS[scope] = _POOL.submit(_cached, path, key, _TTL, lambda: _collect(code, year, get))
    if fallback and _visible(code, fallback, as_of):
        return _view(result, fallback, as_of)
    try:
        observation = future.result(timeout=_WAIT) if future else _Observation(reason="provider_pending")
    except TimeoutError:
        observation = _Observation(reason="provider_pending")
    return _view(result, _with_archived_rows(code, observation, archive, as_of), as_of)
