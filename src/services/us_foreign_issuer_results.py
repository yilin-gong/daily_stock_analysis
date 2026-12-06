"""Official standalone quarterly results from Arm and Nokia investor relations."""
from __future__ import annotations

import calendar
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as day_time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from io import BytesIO
from math import isfinite
from pathlib import Path
from threading import Lock
from time import monotonic, time
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

import requests
from lxml import etree, html
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from src.services.us_filing_source import _cache_path
from src.services.us_public_earnings import (
    claim_earnings_refresh, read_earnings_observations, write_earnings_observations,
)
from src.services.us_quarterly_earnings import _ROWS, _quarter_index

_LOG = logging.getLogger(__name__)
_ARM_INDEX = "https://investors.arm.com/financials/quarterly-annual-results"
_ARM_HOST = "https://investors.arm.com"
_NOK_HOST = "https://www.nokia.com/newsroom/"
_NOK_NEWS = _NOK_HOST + "stock-exchange-releases/"
_ET = ZoneInfo("America/New_York")
_HELSINKI = ZoneInfo("Europe/Helsinki")
_COLLECTION_QUARTERS = _ROWS + 4  # Year-scoped caches also serve earlier reports from the same year.
_LEASE = 75
_TTL = 6 * 3600
_RETRY = 15 * 60
_STALE_FOR = 30 * 86400
_WEB_BYTES = 1_250_000
_XLSX_BYTES = 350_000
_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_REFRESH_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="issuer-quarter")
_REFRESH_LOCK = Lock()
_SNAPSHOTS = Path(__file__).with_name("us_foreign_issuer_quarter_snapshots.json")
_JOBS: set = set()
_MEMORY: dict[tuple, tuple[float, dict]] = {}
_ARM_FILE = re.compile(r"/static-files/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", re.I)
_NOK_RELEASE = re.compile(r"Nokia Corporation (?:Financial |Interim )?Report for Q([1-4])\b", re.I)
_NOK_RELEASE_PATH = re.compile(r"https://www\.nokia\.com/newsroom/nokia-corporation-[a-z0-9-]+/")
_NOK_CLOCK = re.compile(
    r"\b(\d{1,2} [A-Za-z]+ \d{4}) at (\d{1,2}[:.]\d{2})\s*\(?(EEST|EET)\b",
)
_NOK_VARIANTS = {
    (2025, 3): "nokia-corporation-interim-report-for-q3-2025-789295",
    (2025, 4): "nokia-corporation-financial-report-for-q4-2025-and-full-year-2025",
}


def _download(url: str, *, xlsx: bool = False) -> bytes:
    ceiling = _XLSX_BYTES if xlsx else _WEB_BYTES
    deadline = monotonic() + 6
    with requests.get(url, stream=True, timeout=(2, 2.5), allow_redirects=False) as response:
        response.raise_for_status()
        mime = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
        if response.status_code != 200 or mime not in (
            {_XLSX_MIME, "application/octet-stream"} if xlsx else {"text/html", "application/xhtml+xml"}
        ):
            raise ValueError("Unexpected issuer response")
        if int(response.headers.get("Content-Length", "0")) > ceiling:
            raise ValueError("Issuer response exceeds size limit")
        body = bytearray()
        for chunk in response.iter_content(16384):
            if len(body) + len(chunk) > ceiling or monotonic() > deadline:
                raise ValueError("Issuer response exceeds download limit")
            body.extend(chunk)
    return bytes(body)


def _text(element) -> str:
    return " ".join(element.text_content().split())


def _number(value) -> int | float | None:
    return value if type(value) in (int, float) and isfinite(value) else None


def _quarter(year: int, quarter: int, symbol: str) -> tuple[date, date]:
    if symbol == "ARM":
        year, quarter = (year, 1) if quarter == 4 else (year - 1, quarter + 1)
    last_month = quarter * 3
    return date(year, last_month - 2, 1), date(year, last_month, calendar.monthrange(year, last_month)[1])


def _published_no_clock(day: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(day + timedelta(days=1), day_time.min, zone)


def _item(
    symbol: str, year: int, quarter: int, day: date, at: datetime | None,
    url: str, metrics: dict, *, comparison_metrics: dict | None = None, methods: dict | None = None,
) -> dict | None:
    start, end = _quarter(year, quarter, symbol)
    if not (end < day <= end + timedelta(days=130)) or "revenue" not in metrics:
        return None
    zone = _ET if symbol == "ARM" else _HELSINKI
    known_by = at or _published_no_clock(day, zone)
    comparators = comparison_metrics or {}
    return {
        "symbol": symbol, "fiscal_year": year, "fiscal_quarter": quarter,
        "period_start": start.isoformat(), "period_end": end.isoformat(),
        "published_date": day.isoformat(), "published_at": at.isoformat() if at else None,
        "known_by": known_by.astimezone(timezone.utc).isoformat(),
        "source_url": url, "source_label": "Arm Investor Relations" if symbol == "ARM" else "Nokia Stock Exchange Release",
        "accounting_basis": "us_gaap" if symbol == "ARM" else "ifrs",
        "currency": "USD" if symbol == "ARM" else "EUR", "metrics": metrics,
        "comparison_metrics": comparators,
        "comparison_eps": {period: values["diluted_eps"] for period, values in comparators.items() if "diluted_eps" in values},
        "metric_methods": methods or {},
    }


def _load_xlsx(data: bytes):
    if not data.startswith(b"PK\x03\x04"):
        raise ValueError("Unrecognized workbook")
    with ZipFile(BytesIO(data)) as archive:
        files = archive.infolist()
        if len(files) > 64 or sum(file.file_size for file in files) > 5_000_000 or any(
            file.file_size > 2_000_000 for file in files
        ):
            raise ValueError("Unexpected issuer workbook dimensions")
    return load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)


def _arm_book_rows(workbook, title, year, quarter, end, published):
    if title not in workbook.sheetnames:
        return []
    sheet = workbook[title]
    rows = list(sheet.iter_rows(max_row=115, max_col=58))
    headings = [str(row[0].value or "").strip() for row in rows[:9]]
    published_label = f"{published.strftime('%B')} {published.day}, {published.year}".casefold()
    if "Arm Holdings plc" not in headings or not any(
        line.casefold() in {f"published on {published_label}", f"as of {published_label}"} for line in headings
    ):
        return []
    columns = []
    for index, row in enumerate(rows[1:12], 1):
        for col, cell in enumerate(row[2:], 2):
            if (
                isinstance(cell.value, datetime) and cell.value.date() == end
                and rows[index - 1][col].value == f"Q{quarter}"
                and rows[index + 1][col].value in (f"FYE{year % 100}", f"FYE{year}")
                and "in millions" in str(row[1].value or "").casefold()
            ):
                columns.append(col)
    if len(columns) != 1:
        return []
    col = columns[0]
    return [(str(row[1].value or "").strip().casefold(), row[col]) for row in rows]


def _single_reported(rows, *names, money: bool = False):
    selected = set()
    for label, cell in rows:
        value = _number(cell.value)
        if label not in names or value is None:
            continue
        unit_format = str(cell.number_format or "").split(";", 1)[0]
        # Some older books store base USD and print scaled millions using two trailing commas.
        scale = 1 if re.search(r"[0#],,", unit_format) else 1_000_000
        selected.add(value * scale if money else value)
    return next(iter(selected)) if len(selected) == 1 else None


def _arm_diluted_eps(rows):
    for index, (label, _) in enumerate(rows):
        if label not in {
            "net income (loss) per share attributable to ordinary shareholders",
            "net income per share attributable to ordinary shareholders",
        }:
            continue
        value = _single_reported(rows[index + 1:index + 4], "diluted")
        if value is not None:
            return value
    return None


def _arm_item(candidate):
    year, quarter, published, url = candidate
    _, end = _quarter(year, quarter, "ARM")
    book = _load_xlsx(_download(url, xlsx=True))
    try:
        income = _arm_book_rows(book, "IS", year, quarter, end, published)
        cash = _arm_book_rows(book, "CF", year, quarter, end, published)
        if not any("condensed consolidated income statements" in label for label, _ in income):
            return None
        if not any("$" in str(cell.number_format or "") for _, cell in income if _number(cell.value) is not None):
            return None
        revenue = _single_reported(income, "total revenue", money=True)
        gross = _single_reported(income, "gross profit", "gross profit (loss)", money=True)
        numbers = {
            "revenue": revenue,
            "net_income": _single_reported(income, "net income (loss)", "net income/(loss)", "net income", money=True),
            "gross_profit": gross,
            "operating_cash_flow": _single_reported(cash, "net cash provided by (used for) operating activities",
                                                    "net cash provided by operating activities", money=True),
        }
        metrics = {key: value for key, value in numbers.items() if value is not None}
        eps = _arm_diluted_eps(income)
        if eps is not None:
            metrics["diluted_eps"] = eps
        methods = {}
        if revenue and gross is not None:
            metrics["gross_margin_pct"] = round(gross / revenue * 100, 2)
            methods["gross_margin_pct"] = "derived_ratio"
        return _item("ARM", year, quarter, published, None, url, metrics, methods=methods)
    finally:
        book.close()


def _arm_candidates(reference: date) -> list[tuple]:
    doc = html.fromstring(_download(_ARM_INDEX))
    candidates = {}
    for group in doc.xpath("//div[contains(concat(' ',normalize-space(@class),' '),' lfg-acc--item-wrapper ')]"):
        titles = group.xpath("./div[contains(@class,'lfg-acc--item-title')]//span[contains(@class,'lfg-acc--text')]")
        match = re.fullmatch(r"FYE(\d{2}|\d{4})", _text(titles[0])) if len(titles) == 1 else None
        if not match:
            continue
        year = int(match[1]) + (2000 if len(match[1]) == 2 else 0)
        for grid in group.xpath(".//div[contains(concat(' ',normalize-space(@class),' '),' qrGridContent ')]"):
            headings = grid.xpath("preceding-sibling::h3[1]")
            quarter = re.fullmatch(r"Q([1-4])", _text(headings[0])) if headings else None
            clocks = grid.xpath(".//div[contains(@class,'subgroup-date')]")
            files = [link.get("href", "") for link in grid.xpath(".//a[@type]") if _text(link) == "Key Financial Data"
                     and link.get("type") == _XLSX_MIME]
            if not quarter or len(clocks) != 1 or len(files) != 1 or not _ARM_FILE.fullmatch(files[0]):
                continue
            day = datetime.strptime(_text(clocks[0]), "%d %b %Y").date()
            if day <= reference:
                candidates[(year, int(quarter[1]))] = (year, int(quarter[1]), day, _ARM_HOST + files[0])
    return sorted(candidates.values(), reverse=True)[:_COLLECTION_QUARTERS]


def _nok_number(text: str, *, percent: bool = False) -> int | float | None:
    value = re.sub(r"\s+", "", text).replace("−", "-")
    if percent:
        if not value.endswith("%"):
            return None
        value = value[:-1]
    if value.startswith("(") and value.endswith(")"):
        value = "-" + value[1:-1]
    if not re.fullmatch(r"-?\d+(?:[.]\d+)?", value):
        return None
    try:
        result = Decimal(value)
    except InvalidOperation:
        return None
    return float(result) if "." in value else int(result)


def _nok_release_clock(doc, reference: date) -> tuple[date, datetime] | None:
    for paragraph in doc.xpath("//p")[:40]:
        match = _NOK_CLOCK.search(" ".join(" ".join(paragraph.itertext()).split()))
        if not match:
            continue
        day = datetime.strptime(match[1], "%d %B %Y").date()
        instant = datetime.combine(day, day_time.fromisoformat(match[2].replace(".", ":").zfill(5)), _HELSINKI)
        if day <= reference and instant.tzname() == match[3]:
            return day, instant
    return None


def _nok_reported_metrics(doc, year: int, quarter: int) -> tuple[dict, dict]:
    metric_by_label = {
        "net sales": "revenue",
        "profit for the period": "net_income", "profit/(loss) for the period": "net_income",
        "loss for the period": "net_income", "(loss)/profit for the period": "net_income",
        "gross margin %": "gross_margin_pct", "gross profit": "gross_profit",
        "eps for the period, diluted": "diluted_eps", "eps, diluted": "diluted_eps",
        "net cash from operating activities": "operating_cash_flow",
        "net cash generated from operating activities": "operating_cash_flow",
        "net cash flows from operating activities": "operating_cash_flow",
        "net cash flows from/(used in) operating activities": "operating_cash_flow",
        "net cash flows (used in)/from operating activities": "operating_cash_flow",
    }
    this_period = f"Q{quarter}'{year % 100:02}"
    prior_period = f"Q{quarter}'{(year - 1) % 100:02}"
    candidates = []
    for table in doc.xpath("//table"):
        rows = [[_text(cell) for cell in row.xpath("./th|./td")] for row in table.xpath("./tr|./tbody/tr|./thead/tr")]
        header = next((row for row in rows[:3] if row and row[0].casefold().startswith("eur million")), [])
        header = [value.replace("’", "'") for value in header]
        if header.count(this_period) != 1:
            continue
        current = header.index(this_period)
        previous = header.index(prior_period) if header.count(prior_period) == 1 else None
        reported = False
        numbers = {}
        comparator = {}
        for row in rows:
            label = re.sub(r"\s*\(\d+\)$", "", row[0].casefold()) if row else ""
            if label in ("reported results", "reported"):
                reported = True
                continue
            if label.startswith("comparable"):
                break
            key = metric_by_label.get(label)
            if not reported or not key or len(row) <= current:
                continue
            value = _nok_number(row[current], percent=key == "gross_margin_pct")
            if value is None:
                continue
            scaled = value if key in ("gross_margin_pct", "diluted_eps") else value * 1_000_000
            if key in numbers and numbers[key] != scaled:
                numbers[key] = None
            else:
                numbers[key] = scaled
            if previous is not None and len(row) > previous:
                prior = _nok_number(row[previous], percent=key == "gross_margin_pct")
                if prior is not None:
                    scaled_prior = prior if key in ("gross_margin_pct", "diluted_eps") else prior * 1_000_000
                    comparator[key] = None if key in comparator and comparator[key] != scaled_prior else scaled_prior
        if numbers.get("revenue") is not None:
            comparable = {k: v for k, v in comparator.items() if v is not None and numbers.get(k) is not None}
            prior_end = _quarter(year - 1, quarter, "NOK")[1].isoformat()
            candidates.append(({k: v for k, v in numbers.items() if v is not None}, {prior_end: comparable} if comparable else {}))
    return candidates[0] if len(candidates) == 1 else ({}, {})


def _nok_item(candidate):
    year, quarter, reference, urls = candidate
    for url in urls:
        try:
            doc = html.fromstring(_download(url))
        except (requests.RequestException, ValueError, etree.LxmlError):
            continue
        heading = doc.xpath("//h1")
        title = _text(heading[0]) if len(heading) == 1 else ""
        parsed = _NOK_RELEASE.match(title)
        years = set(re.findall(r"\b\d{4}\b", title))
        clock = _nok_release_clock(doc, reference)
        if not parsed or int(parsed[1]) != quarter or years != {str(year)} or not clock:
            continue
        metrics, comparator = _nok_reported_metrics(doc, year, quarter)
        item = _item("NOK", year, quarter, *clock, url, metrics, comparison_metrics=comparator)
        if item:
            return item
    return None


def _nok_candidates(reference: date) -> list[tuple]:
    current = reference.year * 4 + (reference.month - 1) // 3
    discovered = {}
    try:
        doc = html.fromstring(_download(_NOK_NEWS))
        for link in doc.xpath("//a[@href]"):
            url = link.get("href")
            text = _text(link)
            match = _NOK_RELEASE.match(text)
            year = re.search(r"\b20\d{2}\b", text)
            if match and year and _NOK_RELEASE_PATH.fullmatch(url):
                discovered[(int(year[0]), int(match[1]))] = url
    except (requests.RequestException, ValueError, etree.LxmlError):
        pass
    candidates = []
    for offset in range(1, _COLLECTION_QUARTERS + 2):
        year, index = divmod(current - offset, 4)
        quarter = index + 1
        stem = {
            1: f"nokia-corporation-interim-report-for-q1-{year}",
            2: f"nokia-corporation-report-for-q2-and-half-year-{year}",
            3: f"nokia-corporation-interim-report-for-q3-{year}",
            4: f"nokia-corporation-financial-report-for-q4-and-full-year-{year}",
        }[quarter]
        variant = _NOK_VARIANTS.get((year, quarter))
        if quarter == 4 and not variant:
            variant = f"nokia-corporation-financial-report-for-q4-{year}-and-full-year-{year}"
        urls = [url for url in (
            discovered.get((year, quarter)), _NOK_HOST + variant + "/" if variant else None, _NOK_HOST + stem + "/",
        ) if url]
        candidates.append((year, quarter, reference, tuple(dict.fromkeys(urls))))
    return candidates


def _fetch(symbol: str, reference: date) -> list[dict]:
    def convert(candidate):
        try:
            return (_arm_item if symbol == "ARM" else _nok_item)(candidate)
        except (OSError, ValueError, OverflowError, InvalidFileException, BadZipFile, requests.RequestException, etree.LxmlError) as error:
            _LOG.debug("Issuer quarter %s %s unavailable (%s)", symbol, candidate[:2], type(error).__name__)
            return None

    try:
        candidates = (_arm_candidates if symbol == "ARM" else _nok_candidates)(reference)
    except (OSError, ValueError, requests.RequestException, etree.LxmlError):
        return []
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="issuer-quarter-document") as pool:
        return [row for row in pool.map(convert, candidates) if row][:_COLLECTION_QUARTERS]


def _cached(path, key):
    if path is not None:
        return read_earnings_observations(path, [key], stale_for=_STALE_FOR).get(key)
    with _REFRESH_LOCK:
        return _MEMORY.get((path, key))


@lru_cache(maxsize=1)
def _seed() -> dict:
    try:
        if _SNAPSHOTS.stat().st_size <= 150_000:
            data = json.loads(_SNAPSHOTS.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def _known_items(items, as_of: datetime, symbol: str) -> dict[str, dict]:
    visible = {}
    for row in items if isinstance(items, list) else []:
        if not isinstance(row, dict) or row.get("symbol") != symbol or not isinstance(row.get("metrics"), dict):
            continue
        year, quarter = row.get("fiscal_year"), row.get("fiscal_quarter")
        if type(year) is not int or type(quarter) is not int or not 1 <= quarter <= 4:
            continue
        try:
            end = date.fromisoformat(row["period_end"])
            known = datetime.fromisoformat(row["known_by"])
            if known.utcoffset() is not None and known <= as_of:
                visible[end.isoformat()] = row
        except (KeyError, TypeError, ValueError):
            continue
    return visible


def _with_disclosures(row: dict, disclosures: dict, as_of: datetime) -> dict:
    """Attach verified fields separately so an earlier report only sees the original release."""
    disclosure = disclosures.get(row["period_end"])
    if not isinstance(disclosure, dict) or disclosure.get("currency") != row.get("currency"):
        return row
    release_revenue = _number(disclosure.get("release_revenue"))
    if release_revenue is not None and release_revenue != row["metrics"].get("revenue"):
        return row
    evidence_props = ("source_url", "source_label", "published_date", "published_at", "known_by")
    try:
        evidence = {key: disclosure[key] for key in evidence_props}
        known = datetime.fromisoformat(evidence["known_by"])
        if known.utcoffset() is None or known > as_of:
            return row
    except (KeyError, TypeError, ValueError):
        return row
    evidence["comparison_metrics"] = disclosure.get("comparison_metrics", {})
    fields = {
        key: value for key, value in disclosure.get("metrics", {}).items()
        if key in ("diluted_eps", "operating_cash_flow", "gross_profit")
        and row["metrics"].get(key) is None and _number(value) is not None
    }
    if not fields:
        return row
    comparators = dict(row.get("comparison_metrics", {}))
    for period, prior in disclosure.get("comparison_metrics", {}).items():
        if isinstance(prior, dict):
            supplement = {metric: value for metric, value in prior.items() if metric in fields and _number(value) is not None}
            comparators[period] = {**comparators.get(period, {}), **supplement}
    comparison_eps = {period: previous["diluted_eps"] for period, previous in comparators.items() if "diluted_eps" in previous}
    return {
        **row, "metrics": {**row["metrics"], **fields}, "comparison_metrics": comparators,
        "comparison_eps": comparison_eps,
        "metric_evidence": {**row.get("metric_evidence", {}), **{key: evidence for key in fields}},
    }


def _arm_release_before_workbook(row: dict, disclosure: dict, as_of: datetime) -> dict | None:
    """Use only the fields verified in the earlier, precisely dated SEC exhibit."""
    if not isinstance(disclosure, dict) or disclosure.get("currency") != "USD":
        return None
    revenue = _number(disclosure.get("release_revenue"))
    eps = _number(disclosure.get("metrics", {}).get("diluted_eps"))
    if revenue is None or revenue <= 0 or eps is None:
        return None
    try:
        clock = datetime.fromisoformat(disclosure["published_at"])
        known = datetime.fromisoformat(disclosure["known_by"])
        published = date.fromisoformat(disclosure["published_date"])
        url = disclosure["source_url"]
        if (clock.utcoffset() is None or clock.astimezone(_ET).date() != published or known != clock or known > as_of or not re.fullmatch(
            r"https://www\.sec\.gov/Archives/edgar/data/1973239/\d{18}/exhibit992[a-z0-9-]+\.htm", url,
        )):
            return None
        early = _item("ARM", row["fiscal_year"], row["fiscal_quarter"], published, clock, url,
                      {"revenue": revenue, "diluted_eps": eps}, comparison_metrics=disclosure.get("comparison_metrics"))
    except (KeyError, TypeError, ValueError):
        return None
    if early and early["period_end"] == row["period_end"]:
        return {**early, "source_label": disclosure["source_label"]}
    return None


def _refresh(path, key, symbol: str, reference: date) -> None:
    lease_key = "lease:" + key
    lease = None
    try:
        if path is not None:
            lease = claim_earnings_refresh(path, lease_key, _LEASE)
            if lease is None:
                return
        previous = _cached(path, key)
        if previous and previous[0] > time():
            return
        items = _fetch(symbol, reference)
        old = previous[1] if previous and isinstance(previous[1], dict) else {}
        merged = _known_items(old.get("items"), datetime.now(timezone.utc), symbol)
        merged.update({row["period_end"]: row for row in items})
        observed = datetime.now(timezone.utc).isoformat() if items else old.get("source_fetched_at")
        payload = {
            "items": sorted(merged.values(), key=lambda row: row["period_end"], reverse=True)[:_COLLECTION_QUARTERS],
            "source_fetched_at": observed,
            "refresh_failed": not items,
        }
        expires = time() + (_TTL if len(merged) >= _ROWS else _RETRY)
        if path is not None:
            if write_earnings_observations(path, {key: (expires, payload)}, release=(lease_key, lease)):
                lease = None
        else:
            with _REFRESH_LOCK:
                if len(_MEMORY) >= 24:
                    _MEMORY.pop(next(iter(_MEMORY)))
                _MEMORY[(path, key)] = expires, payload
    finally:
        if path is not None and lease is not None:
            write_earnings_observations(path, {}, release=(lease_key, lease))
        with _REFRESH_LOCK:
            _JOBS.discard((path, key))


def get_us_foreign_issuer_results(symbol: str, *, as_of: datetime, db_manager=None) -> dict:
    """Return the verified issuer data known by that cutoff and coalesce refreshes in the background."""
    code = symbol.strip().upper().removesuffix(".US") if isinstance(symbol, str) else ""
    out = {"symbol": code, "status": "unavailable", "reason": "unsupported_issuer",
           "source_quality": "unavailable", "source_fetched_at": None, "items": []}
    if code not in {"ARM", "NOK"} or not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        return out
    zone = _HELSINKI if code == "NOK" else _ET
    today = datetime.now(zone).date()
    scope = as_of.astimezone(zone).year
    reference = min(today, date(scope, 12, 31))
    key = f"issuer-quarter-v2:{code}:{scope}"
    path = _cache_path(db_manager)
    cached = _cached(path, key)
    seed = _seed()
    seed_sources = seed.get("issuers", {})
    seed_records = seed_sources.get(code) if isinstance(seed_sources, dict) else None
    seed_rows = _known_items(seed_records, as_of, code)
    fresh = False
    live = {}
    payload = {}
    if cached and isinstance(cached[1], dict):
        expires, payload = cached
        live = _known_items(payload.get("items"), as_of, code)
        fresh = expires > time()
    combined = {**seed_rows, **live}
    disclosures = seed.get("metric_disclosures", {}).get(code, {})
    if code == "ARM" and isinstance(seed_records, list):
        for row in seed_records:
            if not isinstance(row, dict) or row.get("symbol") != code or not isinstance(row.get("period_end"), str):
                continue
            period = row["period_end"]
            if period not in combined:
                early = _arm_release_before_workbook(row, disclosures.get(period), as_of)
                if early:
                    combined[period] = early
    if combined:
        newest = combined[max(combined)]
        latest_index = _quarter_index(newest["fiscal_year"], newest["fiscal_quarter"])
        out["items"] = [
            _with_disclosures(row, disclosures, as_of)
            for row in sorted(combined.values(), key=lambda item: item["period_end"], reverse=True)
            if 0 <= latest_index - _quarter_index(row["fiscal_year"], row["fiscal_quarter"]) < _ROWS
        ][:_ROWS]
        enough = len(out["items"]) == _ROWS
        out["status"] = "available" if enough else "partial"
        out["source_quality"] = "fresh" if fresh and live and not payload.get("refresh_failed") else "stale"
        out["reason"] = None if enough else "incomplete_source"
        out["source_fetched_at"] = (payload.get("source_fetched_at") if live else None) or seed.get("observed_at")
    if fresh:
        if not combined:
            out["reason"] = "source_unavailable" if payload.get("refresh_failed") else "no_quarters_before_cutoff"
        return out

    with _REFRESH_LOCK:
        token = (path, key)
        if token not in _JOBS and len(_JOBS) < 8:
            _JOBS.add(token)
            _REFRESH_EXECUTOR.submit(_refresh, path, key, code, reference)
    if not out["items"]:
        out["status"], out["reason"] = "pending", "source_pending"
    return out
