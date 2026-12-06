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
_TITLE = re.compile(r"\b(?:preliminary |unaudited )?(?:(?:condensed )?consolidated statements? of (?:operations|income|earnings|loss)|income statements)\b", re.I)
_ADJUSTED = re.compile(r"\b(?:non[\s-]*GAAP|adjusted|pro[\s-]*forma|reconciliation)\b", re.I)
_ADJUSTED_PREFIX = re.compile(r"(?:non[\s-]*GAAP|adjusted|pro[\s-]*forma|reconciliation)\s*(?:[-–:]\s*)?$", re.I)
_DOLLAR_OTHER = re.compile(r"\b(?:CAD|AUD|HKD|SGD|Canadian dollars|Australian dollars)\b|(?:CA|AU|C|A)\s*\$", re.I)
_MONTHS = "January February March April May June July August September October November December".split()
_MONTH_BY_NAME = {variant: index for index, month in enumerate(_MONTHS, 1) for variant in (month.lower(), month[:3].lower())}
_CALENDAR_DATE = re.compile(r"([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:,?\s+(20\d{2}))?,?", re.I)
_QUARTER_END = re.compile(r"(?:for (?:the )?)?(?:three[- ]months?(?: periods?)?|quarter) ended(?:\s+on)?(?:\s+(.+?))?\s*:?", re.I)
_Q4_HEADER = re.compile(r"Q4\s*(?:FY\s*|['’\-]\s*)?(\d{2}|20\d{2})", re.I)
_PER_SHARE_LABEL = (r"(?:net )?(?:earnings|income|loss|\(loss\)\s*(?:/\s*)?(?:earnings|income))(?:\s*\(loss\))?"
                    r" per (?:common )?share(?: or unit)?(?:(?: attributable| available) to [a-z .]+)?")
_EPS_EXPLICIT = re.compile(rf"(?:(?:gaap )?(?:basic and diluted |diluted ){_PER_SHARE_LABEL}|"
                          rf"(?:gaap )?{_PER_SHARE_LABEL}(?:,|\s+[—–-])? (?:basic and diluted|diluted)(?:, respectively)?|"
                          rf"{_PER_SHARE_LABEL}: basic and diluted|gaap eps, diluted)", re.I)
_EPS_SECTION = re.compile(rf"(?:net )?(?:earnings|income|loss)(?:\s*\(loss\))? per (?:common )?share"
                          r"(?:(?: attributable| available) to [a-z ,.]+)?"
                          r"|(?:net )?(?:earnings|income|loss) attributable to [a-z ,.]+ per (?:common )?share", re.I)
_PER_SHARE = re.compile(r"(?:-?(?:\d{1,5}(?:\.\d{1,6})?|\.\d{1,6})|\((?:\d{1,5}(?:\.\d{1,6})?|\.\d{1,6})\))")
_USD_UNITS = re.compile(r"(?:\bU\.?S\.? dollars\b|\bUSD\b|\$)\s*(?:in )?(?:thousands?|millions?|billions?)\b", re.I)
_TESLA_QUARTERS = re.compile(r"^F\s*I\s*N\s*A\s*N\s*C\s*I\s*A\s*L\s+S\s*U\s*M\s*M\s*A\s*R\s*Y "
                             r"\(Unaudited\) \(\$ in millions, except percentages and per share data\) "
                             r"((?:Q[1-4]-20\d{2} ){2,10})YoY\b", re.I)
_TESLA_GAAP_ROW = re.compile(r"\bEPS attributable to common stockholders, diluted \(GAAP\)"
                             r"(?: \(\d+\))* ((?:\S+ ){2,11})EPS attributable to common stockholders, diluted \(non-GAAP\)", re.I)
_BUNDLE = Path(__file__).with_name("us_earnings_exhibit_eps.json")
_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="sec-quarter-eps")
_LOCK = Lock()
_JOBS: dict[tuple, Future] = {}
_WAIT = 1.25
_MAX_CANDIDATES = 2
_MAX_QUARTERS = 3
_TTL = 14 * 24 * 3600


@dataclass(frozen=True)
class _Cell:
    left: int
    right: int
    text: str


def _clean(value: str) -> str:
    return " ".join(value.replace("\u200b", "").replace("\ufeff", "").split())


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
    occupied: dict[int, int] = {}
    for index, row in enumerate(table.xpath("./tbody/tr|./thead/tr|./tr")[:120]):
        offset = 0
        cells = []
        for element in row.xpath("./td|./th")[:65]:
            span = element.get("colspan", "1")
            vertical = element.get("rowspan", "1")
            if not re.fullmatch(r"[0-9]{1,3}", span) or not re.fullmatch(r"[1-8]", vertical):
                return []
            while occupied.get(offset, 0) > index:
                offset += 1
            end = offset + int(span)
            if end > 80 or end <= offset or any(occupied.get(column, 0) > index for column in range(offset, end)):
                return []
            if vertical != "1":
                occupied.update((column, index + int(vertical)) for column in range(offset, end))
            if text := _clean(" ".join(element.itertext())):
                cells.append(_Cell(offset, end, text))
            offset = end
        if cells:
            rows.append(cells)
    return rows


def _calendar_parts(value: str) -> tuple[int, int, int | None] | None:
    parsed = _CALENDAR_DATE.fullmatch(value)
    if not parsed or not (month := _MONTH_BY_NAME.get(parsed[1].lower())):
        return None
    return month, int(parsed[2]), int(parsed[3]) if parsed[3] else None


def _target_header(rows: list[list[_Cell]], period_end: date, fiscal_year: int | None = None) -> tuple[int, _Cell] | None:
    expected = period_end.month, period_end.day
    for index, row in enumerate(rows[:12]):
        matches = []
        for cell in row:
            if (fiscal_year is not None and (quarter := _Q4_HEADER.fullmatch(cell.text))
                    and int(quarter[1]) in {fiscal_year, fiscal_year % 100}):
                matches.append((index, cell))
                continue
            if fiscal_year is not None and cell.text.lower() == "fourth quarter" and index + 1 < len(rows):
                matches.extend((index + 1, part) for part in rows[index + 1] if (
                    cell.left <= part.left < part.right <= cell.right and part.text == str(fiscal_year)
                ))
                continue
            heading = _QUARTER_END.fullmatch(cell.text)
            if not heading:
                continue
            initial = _calendar_parts(heading[1]) if heading[1] else None
            if heading[1] and (initial is None or initial[:2] != expected):
                continue
            if initial and initial[2] is not None:
                if initial[2] == period_end.year:
                    matches.append((index, cell))
                continue
            date_windows = [cell] if initial else []
            for next_index, year_row in enumerate(rows[index + 1:index + 4], index + 1):
                years = []
                for part in year_row:
                    if not cell.left <= part.left < part.right <= cell.right:
                        continue
                    if detail := _calendar_parts(part.text):
                        if detail[:2] == expected:
                            if detail[2] is None:
                                date_windows.append(part)
                            else:
                                years.append((detail[2], part))
                        elif detail[2] is not None:
                            years.append((None, part))
                    elif (re.fullmatch(r"20\d{2}", part.text)
                          and any(window.left <= part.left < part.right <= window.right for window in date_windows)):
                        years.append((int(part.text), part))
                if years:
                    matches.extend((next_index, part) for year, part in years if year == period_end.year)
                    break
        if matches:
            return matches[0] if len(matches) == 1 else None
    return None


def _statement_heading(table, rows: list[list[_Cell]]) -> str | None:
    headings = [cell.text for row in rows[:4] for cell in row if _TITLE.fullmatch(cell.text)]
    if headings:
        return headings[0] if len(headings) == 1 else None
    prior = _clean(" ".join(table.xpath("preceding::text()[not(ancestor::table)]")[-32:]))[-240:]
    matches = list(_TITLE.finditer(prior))
    if matches:
        start = matches[-1].start()
        context = prior[start:]
        if (len(context) < 185 and not _ADJUSTED.search(context) and not _DOLLAR_OTHER.search(context)
                and not _ADJUSTED_PREFIX.search(prior[:start])):
            return context
    return None


def _extract_value(row: list[_Cell], column: _Cell, *, dollar_table: bool = False) -> float | None:
    value = "".join("".join(cell.text.split()) for cell in row if column.left <= cell.left < cell.right <= column.right)
    if value.startswith("$"):
        value = value[1:]
    elif not dollar_table:
        return None
    if value.startswith("(") and not value.endswith(")") and any(
        cell.left == column.right and cell.right == column.right + 1 and cell.text == ")" for cell in row
    ):
        value += ")"  # Accounting display can put the closing glyph just outside the year header.
    if not _PER_SHARE.fullmatch(value):
        return None
    parsed = float(value.replace("(", "-").replace(")", ""))
    return parsed if isfinite(parsed) else None


def _tesla_summary_eps(document, period_end: date) -> float | None:
    if (period_end.month, period_end.day) != (12, 31):
        return None
    values = set()
    for node in document.xpath('//font[text()[contains(., "EPS attributable to common stockholders, diluted (GAAP)")]]')[:16]:
        text = _clean(node.text_content())
        if len(text) > 14_000 or not (header := _TESLA_QUARTERS.match(text)) or not (row := _TESLA_GAAP_ROW.search(text)):
            continue
        quarters = header[1].upper().split()
        amounts = row[1].split()
        # The original reporting quarter must be the current column. Do not
        # replace an as-filed quarter with a later comparative recast.
        if quarters[-1] != f"Q4-{period_end.year}" or len(amounts) != len(quarters) + 1:
            continue
        amount = amounts[-2]
        if _PER_SHARE.fullmatch(amount):
            values.add(float(amount.replace("(", "-").replace(")", "")))
    return values.pop() if len(values) == 1 else None


def _gaap_eps(document, period_end: date, *, cik: str | None = None, fiscal_year: int | None = None) -> float | None:
    if cik == "0001318605" and (tesla := _tesla_summary_eps(document, period_end)) is not None:
        return tesla
    values = set()
    for table in document.xpath("//table[not(ancestor::table)]")[:40]:
        if not (rows := _grid(table)) or not (heading := _statement_heading(table, rows)):
            continue
        if not (target := _target_header(rows, period_end, fiscal_year)):
            continue
        header_index, column = target
        context = heading + " " + " ".join(cell.text for row in rows[:header_index + 2] for cell in row)
        if _ADJUSTED.search(context) or _DOLLAR_OTHER.search(context):
            continue
        eps_section = False
        for row in rows[header_index + 1:]:
            label = row[0].text.lower().rstrip(":*†‡ ") if row[0].left < column.left else ""
            label = re.sub(r"\s*\(\d+\)$", "", label)
            if _EPS_SECTION.fullmatch(label):
                eps_section = True
                continue
            if "weighted" in label or "shares used" in label or (label and label not in ("basic", "diluted", "basic and diluted") and not _EPS_EXPLICIT.fullmatch(label)):
                eps_section = False
            if _EPS_EXPLICIT.fullmatch(label) or (eps_section and label in ("diluted", "basic and diluted")):
                if (value := _extract_value(row, column, dollar_table=bool(_USD_UNITS.search(context)))) is not None:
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
    exhibit = _request(url, deadline, max_bytes=2_500_000, parser=lambda body: {
        "value": _gaap_eps(html.fromstring(body), quarter_end, cik=cik, fiscal_year=annual["fiscal_year"]),
    })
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
        if not 5 <= (accepted.date() - end).days <= 105 or not -45 <= (accepted - formal_time).days <= 5:
            continue
        candidates.append((abs(accepted - formal_time), accepted, row))
    return [candidate for _, _, candidate in sorted(candidates, key=lambda item: item[:2])][:_MAX_CANDIDATES]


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
    pending = pending[:_MAX_QUARTERS]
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
