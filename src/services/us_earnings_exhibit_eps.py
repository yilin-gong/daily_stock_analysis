"""Recover directly reported fourth-quarter GAAP diluted EPS from SEC exhibits."""

from __future__ import annotations

import json
import re
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import lru_cache
from math import isfinite
from pathlib import Path
from threading import Lock
from time import monotonic, time
from urllib.parse import urljoin, urlsplit

from lxml import etree, html

from src.services.us_filing_source import (
    _SUBMISSIONS, _TTL_ISSUER, _Observation, _cache_path, _cached, _data_for_cik, _filings, _read_cache, _request, _ticker,
)
from src.services.us_quarterly_earnings import _REQUIRED, _ROWS, _date, _instant, _prior_number

_HOST = "www.sec.gov"
_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\.html?", re.I)
_TITLE = re.compile(r"\b(?:(?:CONDENSED )?CONSOLIDATED STATEMENTS? OF (?:OPERATIONS|INCOME|EARNINGS)|INCOME STATEMENTS)\b", re.I)
_ADJUSTED = re.compile(r"\b(?:non[\s-]*GAAP|adjusted|pro[\s-]*forma|reconciliation)\b", re.I)
_DOLLAR_OTHER = re.compile(r"\b(?:CAD|AUD|HKD|SGD|Canadian dollars|Australian dollars)\b|(?:CA|AU|C|A)\s*\$", re.I)
_MONTHS = "January February March April May June July August September October November December".split()
_QUARTER_END = re.compile(rf"(?:three months|quarter) ended\s*({'|'.join(_MONTHS)})\s+(\d{{1,2}}),?", re.I)
_EPS_EXPLICIT = re.compile(r"diluted (?:earnings|net (?:income|loss)|(?:income|loss)) per (?:common )?share", re.I)
_EPS_SECTION = re.compile(r"(?:earnings|net (?:income|loss)|(?:income|loss)) per (?:common )?share", re.I)
_PER_SHARE = re.compile(r"(?:\d{1,5}(?:\.\d{1,6})?|\(\d{1,5}(?:\.\d{1,6})?\)|-\d{1,5}(?:\.\d{1,6})?)")
_BUNDLE = Path(__file__).with_name("us_earnings_exhibit_eps.json")
_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="sec-quarter-eps")
_LOCK = Lock()
_JOBS: dict[tuple, Future] = {}
_WAIT = 1.25
_MAX_SCAN = 2
_TTL = 14 * 24 * 3600


@dataclass(frozen=True)
class _Cell:
    left: int
    right: int
    text: str


def _clean(value: str) -> str:
    return " ".join(value.split())


def _safe_document(url: object, cik: str, accession: str) -> bool:
    if not isinstance(url, str) or not re.fullmatch(r"[0-9]{10}", cik) or not int(cik) or not _ACCESSION.fullmatch(accession):
        return False
    try:
        target = urlsplit(url)
    except ValueError:
        return False
    prefix = f"/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
    if target.scheme != "https" or target.netloc != _HOST or target.query or target.fragment or not target.path.startswith(prefix):
        return False
    filename = target.path.removeprefix(prefix)
    return bool(_NAME.fullmatch(filename) and ".." not in filename)


def _exhibit(document, index_url: str, cik: str, accession: str) -> str | None:
    matches = set()
    for row in document.xpath("//table//tr")[:140]:
        cells = [_clean(" ".join(cell.itertext())) for cell in row.xpath("./td")]
        if len(cells) < 4 or cells[3].upper() != "EX-99.1":
            continue
        links = row.xpath("./td[3]//a/@href")
        if len(links) != 1:
            continue
        target = urljoin(index_url, links[0])
        if _safe_document(target, cik, accession) and target != index_url:
            matches.add(target)
    return matches.pop() if len(matches) == 1 else None


def _grid(table) -> list[list[_Cell]]:
    rows = []
    for row in table.xpath("./tbody/tr|./thead/tr|./tr")[:120]:
        offset = 0
        cells = []
        for element in row.xpath("./td|./th")[:65]:
            span = element.get("colspan", "1")
            if element.get("rowspan", "1") != "1" or not re.fullmatch(r"[0-9]{1,3}", span):
                return []
            end = offset + int(span)
            if end > 80 or end <= offset:
                return []
            if text := _clean(" ".join(element.itertext())):
                cells.append(_Cell(offset, end, text))
            offset = end
        if cells:
            rows.append(cells)
    return rows


def _target_header(rows: list[list[_Cell]], period_end: date) -> tuple[int, _Cell] | None:
    for index, row in enumerate(rows[:12]):
        matches = []
        for cell in row:
            date_match = _QUARTER_END.fullmatch(cell.text)
            if not date_match or date_match[1].lower() != _MONTHS[period_end.month - 1].lower() or int(date_match[2]) != period_end.day:
                continue
            for year_row in rows[index + 1:index + 3]:
                years = [part for part in year_row if cell.left <= part.left < part.right <= cell.right and re.fullmatch(r"20[0-9]{2}", part.text)]
                if years:
                    matches.extend((index, period) for period in years if int(period.text) == period_end.year)
                    break
        if matches:
            return matches[0] if len(matches) == 1 else None
    return None


def _statement_heading(table, rows: list[list[_Cell]]) -> str | None:
    headings = [cell.text for row in rows[:4] for cell in row if _TITLE.fullmatch(cell.text)]
    if headings:
        return headings[0] if len(headings) == 1 else None
    prior = _clean(" ".join(table.xpath("preceding::text()[not(ancestor::table)]")[-32:]))[-180:]
    matches = list(_TITLE.finditer(prior))
    if matches:
        context = prior[matches[-1].start():]
        if len(context) < 120 and not _ADJUSTED.search(context) and not _DOLLAR_OTHER.search(context):
            return context
    return None


def _extract_value(row: list[_Cell], column: _Cell) -> float | None:
    value = _clean(" ".join(cell.text for cell in row if column.left <= cell.left < cell.right <= column.right))
    if not value.startswith("$"):
        return None  # A currency mark in the actual quarter's EPS cell is required.
    value = value[1:].strip()
    if not _PER_SHARE.fullmatch(value):
        return None
    parsed = float(value.replace("(", "-").replace(")", ""))
    return parsed if isfinite(parsed) else None


def _gaap_eps(document, period_end: date) -> float | None:
    values = set()
    for table in document.xpath("//table[not(ancestor::table)]")[:40]:
        if not (rows := _grid(table)) or not (heading := _statement_heading(table, rows)):
            continue
        if not (target := _target_header(rows, period_end)):
            continue
        header_index, column = target
        context = heading + " " + " ".join(cell.text for row in rows[:header_index + 3] for cell in row)
        if _ADJUSTED.search(context) or _DOLLAR_OTHER.search(context):
            continue
        eps_section = False
        for row in rows[header_index + 1:]:
            label = row[0].text.lower().rstrip(":*†‡ ") if row[0].left < column.left else ""
            if _EPS_SECTION.fullmatch(label):
                eps_section = True
                continue
            if "weighted" in label or "shares used" in label or (label and label not in ("basic", "diluted") and not _EPS_EXPLICIT.fullmatch(label)):
                eps_section = False
            if _EPS_EXPLICIT.fullmatch(label) or (eps_section and label == "diluted"):
                if (value := _extract_value(row, column)) is not None:
                    values.add(value)
    return values.pop() if len(values) == 1 else None


def _items_202(value: object) -> bool:
    return isinstance(value, str) and "2.02" in re.split(r"[,;\s]+", value)


def _formal_quarters(history: dict, cutoff: datetime) -> list[dict]:
    cik = history.get("cik")
    if not isinstance(cik, str) or not re.fullmatch(r"[0-9]{10}", cik):
        return []
    result = []
    for row in history.get("quarters", ()):
        filing = row.get("filing", {})
        accession = filing.get("accession")
        start, end = _date(row.get("period_start")), _date(row.get("period_end"))
        if (
            row.get("fiscal_quarter") == 4 and row.get("currency") == "USD" and row.get("accounting_basis") == "us_gaap"
            and row.get("metrics", {}).get("diluted_eps") is None and filing.get("form") in ("10-K", "10-K/A")
            and isinstance(accession, str) and _safe_document(filing.get("url"), cik, accession)
            and (accepted := _instant(filing.get("accepted_at"))) is not None and accepted <= cutoff
            and start is not None and end is not None and 74 <= (end - start).days <= 111
        ):
            result.append(row)
    return result


def _evidence(annual: dict, cik: str, candidate: dict, deadline: float) -> tuple[dict | None, bool]:
    accession = candidate["accession"]
    base = f"https://{_HOST}/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
    index_url = f"{base}{accession}-index.htm"
    index = _request(index_url, deadline, max_bytes=256_000, parser=lambda body: {
        "url": _exhibit(html.fromstring(body), index_url, cik, accession),
    })
    if index.data is None:
        return None, False
    url = index.data.get("url")
    if not url:
        return None, True
    quarter_end = _date(annual["period_end"])
    exhibit = _request(url, deadline, max_bytes=2_500_000, parser=lambda body: {"value": _gaap_eps(html.fromstring(body), quarter_end)})
    if exhibit.data is None:
        return None, False
    if exhibit.data.get("value") is None:
        return None, True
    return ({"period_end": annual["period_end"], "annual_accession": annual["filing"]["accession"], "value": exhibit.data["value"],
             "filing": {"accession": accession, "form": candidate["form"], "source_kind": "sec_filing",
                        "source_label": "SEC 8-K earnings release (Exhibit 99.1)", "filed": candidate["filed"],
                        "accepted_at": candidate["accepted_at"], "url": url, "period_end": annual["period_end"]}}, True)


def _candidates(rows: list[dict], annual: dict, cik: str, cutoff: datetime) -> list[dict]:
    end = _date(annual["period_end"])
    formal_time = _instant(annual["filing"]["accepted_at"])
    candidates = []
    for row in rows:
        accession = row.get("accession")
        if (row.get("form") not in ("8-K", "8-K/A") or not _items_202(row.get("items"))
                or not isinstance(accession, str) or not _safe_document(row.get("url"), cik, accession)
                or (accepted := _instant(row.get("accepted_at"))) is None or accepted > cutoff):
            continue
        if not 5 <= (accepted.date() - end).days <= 105 or not -24 <= (accepted - formal_time).days <= 5:
            continue
        candidates.append((abs(accepted - formal_time), accepted, row))
    return [candidate for _, _, candidate in sorted(candidates, key=lambda item: item[:2])][:_MAX_SCAN]


def _collect(symbol: str, cik: str, targets: list[dict], cutoff: datetime, db_manager) -> _Observation:
    key = f"submissions:{cik}"
    deadline = monotonic() + 7
    lookup = _cached(_cache_path(db_manager), key, _TTL_ISSUER, lambda: _data_for_cik(
        f"{_SUBMISSIONS}CIK{cik}.json", deadline, cik, max_bytes=4 * 1024 * 1024, required="filings",
    ))
    source = lookup.data or {}
    tickers = source.get("tickers")
    if not isinstance(tickers, list) or _ticker(symbol) not in map(_ticker, tickers):
        return _Observation(reason="exhibit_unavailable")
    issuer_filings = _filings(source.get("filings", {}).get("recent"), cik)
    found = []
    completed = True
    for annual in targets:
        for candidate in _candidates(issuer_filings, annual, cik, cutoff):
            try:
                observation, checked = _evidence(annual, cik, candidate, deadline)
            except (AttributeError, TypeError, ValueError, etree.LxmlError):
                observation, checked = None, False
            completed = completed and checked
            if observation:
                found.append(observation)
                break
    # Checked omissions are stable too. Transport failures without useful
    # evidence use the shorter shared failed-download cooldown.
    return _Observation({"items": found}) if found or completed else _Observation(reason="exhibit_unavailable")


@lru_cache(maxsize=1)
def _bundled() -> dict:
    try:
        if _BUNDLE.stat().st_size > 150_000:
            return {}
        payload = json.loads(_BUNDLE.read_text(encoding="utf-8"))
        return payload["filings"] if isinstance(payload.get("filings"), dict) else {}
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return {}


def _matches(item: dict, row: dict, cik: str, as_of: datetime) -> bool:
    filing = item.get("filing", {})
    accession = filing.get("accession")
    value = item.get("value")
    return (item.get("period_end") == row["period_end"] and item.get("annual_accession") == row["filing"]["accession"]
            and type(value) in (int, float) and isfinite(value)
            and filing.get("form") in ("8-K", "8-K/A") and isinstance(accession, str)
            and _safe_document(filing.get("url"), cik, accession)
            and (accepted := _instant(filing.get("accepted_at"))) is not None and accepted <= as_of)


def _fill(history: dict, targets: list[dict], items: list[dict], cutoff: datetime) -> dict:
    filled = {row["period_end"]: item for row in targets for item in items if _matches(item, row, history["cik"], cutoff)}
    if not filled:
        return history
    result = deepcopy(history)
    for row in result["quarters"]:
        if item := filled.get(row["period_end"]):
            row["metrics"]["diluted_eps"] = item["value"]
            row["metric_methods"]["diluted_eps"] = "reported"
            row["metric_filings"]["diluted_eps"] = [deepcopy(item["filing"])]
    rows = result["quarters"]
    contiguous = all(_prior_number(a["fiscal_year"], a["fiscal_quarter"]) == (b["fiscal_year"], b["fiscal_quarter"])
                     for a, b in zip(rows, rows[1:]))
    coverage = "limited_quarter_coverage" if len(rows) < _ROWS or not contiguous else (
        "incomplete_metrics" if any(row["metrics"].get(name) is None for row in rows for name in _REQUIRED) else None
    )
    if result.get("coverage_reason") in (None, "incomplete_metrics", "limited_quarter_coverage"):
        result["coverage_reason"] = coverage
    if result.get("reason") in (None, "incomplete_metrics", "limited_quarter_coverage"):
        result.update(reason=coverage, status="partial" if coverage else "available")
    return result


def supplement_filed_quarter_eps(history: dict, *, symbol: str, as_of: datetime, db_manager=None) -> dict:
    """Fill absent Q4 EPS with one original, timestamp-verified SEC exhibit per quarter."""
    code = _ticker(symbol)
    if (code is None or _ticker(history.get("symbol")) != code or not isinstance(as_of, datetime)
            or as_of.utcoffset() is None or as_of > datetime.now(timezone.utc)):
        return history
    if not (targets := _formal_quarters(history, as_of)):
        return history
    cik = history["cik"]
    items = _bundled().get(cik, [])
    pending = [row for row in targets if not any(_matches(item, row, cik, as_of) for item in items)]
    if not pending:
        return _fill(history, targets, items, as_of)
    path = _cache_path(db_manager)
    if path is not None:
        path = path.with_name(path.name.removesuffix(".us-edgar.sqlite3") + ".us-edgar-exhibits.sqlite3")
    pending = pending[:_MAX_SCAN]
    key = "exhibit-eps-v1:" + ":".join([cik, *(row["filing"]["accession"] for row in pending)])
    cached = _read_cache(path, key)
    if cached is not None and cached.expires > time():
        found = (cached.observation.data or {}).get("items", [])
        return _fill(history, targets, [*items, *found], as_of)
    scope = (path, key)
    with _LOCK:
        for done in [entry for entry, task in _JOBS.items() if task.done()]:
            del _JOBS[done]
        future = _JOBS.get(scope)
        if future is None and len(_JOBS) < 2:
            current = datetime.now(timezone.utc)
            future = _JOBS[scope] = _WORKERS.submit(_cached, path, key, _TTL, lambda: _collect(code, cik, pending, current, db_manager))
    try:
        verified = future.result(timeout=_WAIT) if future is not None else None
    except TimeoutError:
        retained = _fill(history, targets, items, as_of)
        return {**retained, "status": "partial", "reason": "source_pending"}
    found = ((verified.data or {}).get("items", [])) if verified else []
    return _fill(history, targets, [*items, *found], as_of)
