"""Bounded, quarter-matched earnings call material from issuer investor-relations sites."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from time import monotonic
from typing import Literal
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests
from lxml import etree, html


_LOG = logging.getLogger(__name__)
_ET = ZoneInfo("America/New_York")
_PT = ZoneInfo("America/Los_Angeles")
_MS = "https://www.microsoft.com"
_GOOGLE = "https://abc.xyz"
_ARM = "https://investors.arm.com"
_ARM_QUARTERS = f"{_ARM}/financials/quarterly-annual-results"
_NVIDIA = "https://investor.nvidia.com"
_NVIDIA_CDN = "https://s201.q4cdn.com"
_Q4_EVENTS = "/feed/Event.svc/GetEventList"
_Q4_REPORTS = "/feed/FinancialReport.svc/GetFinancialReportList"
_QUARTERS = ("First", "Second", "Third", "Fourth")
_MONTHS = "January February March April May June July August September October November December".split()
_MONTH_DAY = re.compile(rf"\b({'|'.join(_MONTHS)})[ ]+(\d{{1,2}}),?[ ]+(\d{{4}})\b", re.I)
_ALPHA_TITLE = re.compile(r"(\d{4}) Q([1-4]) Earnings Call", re.I)
_NVDA_TITLE = re.compile(r"NVIDIA ([1-4])(?:st|nd|rd|th) Quarter FY(\d{2}|\d{4}) Financial Results", re.I)
_QA = re.compile(r"\b(?:Q\s*&\s*A|questions?[\s‐‑–-]+and[\s‐‑–-]+answers?)\b", re.I)
_QA_HANDOFF = re.compile(
    rf"\b(?:move over|move|go|turn|transition) to (?:the )?{_QA.pattern}|"
    rf"\b(?:start|begin|open) (?:the )?{_QA.pattern}|"
    r"\bfirst question (?:comes|will come|is (?:from|for))\b",
    re.I,
)
_QA_PARTICIPATION = re.compile(
    rf"\bfirst question (?:comes|will come|is (?:from|for))\b|"
    rf"\b(?:wraps up|concludes) (?:the |our |today’s |today's )?{_QA.pattern}",
    re.I,
)
_QA_HEADING = re.compile(rf"{_QA.pattern}(?: (?:section|session))?", re.I)
_NVDA_HEADER = re.compile(
    r"^(?:FINAL TRANSCRIPT \d{4}-\d{2}-\d{2}|NVIDIA Corp\.?\s*\(NVDA(?: US Equity)?\s*\)|"
    r"© COPYRIGHT|Copyright ©|Printed on \d|1-877-FACTSET|Total Pages:)",
    re.I,
)
_MAX_WEB_BYTES = 1_500_000
_MAX_PDF_BYTES = 2_000_000
_MAX_PDF_PAGES = 35
_MAX_TEXT = 84_000
_MAX_PDF_SECONDS = 8
_LABELS = {
    "MSFT": "Microsoft Investor Relations",
    "GOOG": "Alphabet Investor Relations",
    "GOOGL": "Alphabet Investor Relations",
    "NVDA": "NVIDIA Investor Relations",
    "ARM": "Arm Investor Relations",
}


@dataclass(frozen=True)
class PublicCallMaterial:
    symbol: str
    call_date: date
    fiscal_year: int
    fiscal_quarter: int
    call_at: datetime | None
    published_at: datetime | None
    title: str
    source_url: str
    source_label: str
    content_kind: Literal["transcript", "prepared_remarks"]
    text: str
    prepared_text: str | None = None
    source: Literal["issuer_ir"] = "issuer_ir"
    call_date_source_url: str | None = None


@dataclass(frozen=True)
class _Event:
    title: str
    fiscal_year: int
    fiscal_quarter: int
    call_at: datetime
    url: str

    @property
    def call_date(self) -> date:
        return self.call_at.astimezone(_ET).date()


def _safe_url(base: str, link: str, path: re.Pattern) -> str | None:
    if not isinstance(link, str) or len(link) > 700:
        return None
    try:
        parsed = urlsplit(urljoin(base, link))
        if parsed.scheme == "https" and parsed.netloc == urlsplit(base).netloc and path.fullmatch(parsed.path):
            return base + parsed.path
    except ValueError:
        pass
    return None


def _download(get, url: str, *, params=None, fmt: str = "html") -> bytes:
    ceiling = _MAX_PDF_BYTES if fmt == "pdf" else _MAX_WEB_BYTES
    media_types = {
        "html": {"text/html", "application/xhtml+xml"},
        "json": {"application/json", "text/json"},
        "pdf": {"application/pdf", "application/octet-stream"},
    }
    deadline = monotonic() + 7
    with get(url, params=params, stream=True, allow_redirects=False, timeout=(2.5, 4),
             headers={"Accept": ", ".join(sorted(media_types[fmt]))}) as response:
        response.raise_for_status()
        media_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if response.status_code != 200 or media_type not in media_types[fmt]:
            raise ValueError("unexpected issuer call response")
        if int(response.headers.get("Content-Length", "0")) > ceiling:
            raise ValueError("issuer call response exceeds size limit")
        content = bytearray()
        for chunk in response.iter_content(16_384):
            if len(content) + len(chunk) > ceiling or monotonic() > deadline:
                raise ValueError("issuer call response exceeds download limits")
            content.extend(chunk)
    return bytes(content)


def _text(element) -> str:
    return " ".join(element.text_content().split())


def _excerpt(blocks: list[str]) -> str:
    joined = "\n\n".join(line for line in blocks if line)
    return joined if len(joined) <= _MAX_TEXT else joined[:_MAX_TEXT].rsplit("\n", 1)[0]


def _prepared(blocks: list[str]) -> str | None:
    for i, block in enumerate(blocks):
        if i > 5 and (_QA_HANDOFF.search(block) or _QA_HEADING.fullmatch(block)):
            return _excerpt(blocks[:i]) or None
    return None


def _has_qa(blocks: list[str]) -> bool:
    return any(_QA_PARTICIPATION.search(block) or _QA_HEADING.fullmatch(block) for block in blocks)


def _month_date(text: str) -> date | None:
    match = _MONTH_DAY.search(text)
    if not match:
        return None
    month, day, year = match.groups()
    return date(int(year), next(i for i, name in enumerate(_MONTHS, 1) if name.lower() == month.lower()), int(day))


def _iso_instant(text: object) -> datetime | None:
    if not isinstance(text, str) or len(text) < 16:
        return None
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    return stamp if stamp.utcoffset() is not None else None


def _publication(doc, call_date: date, call_at: datetime | None) -> datetime | None:
    # Event pages can be published when the call is announced. Only trust an explicit transcript publication field.
    values = doc.xpath("//meta[@name='transcript:published_time' or @property='transcript:published_time']/@content")
    stamp = _iso_instant(values[0]) if values else None
    if stamp and stamp.astimezone(_ET).date() >= call_date and (call_at is None or stamp >= call_at):
        return stamp
    return None


def _before_cutoff(material: PublicCallMaterial, cutoff: datetime) -> bool:
    if material.call_at and material.call_at >= cutoff:
        return False
    if material.published_at:
        return material.published_at <= cutoff
    # Without a verified publication clock, do not present potentially pre-call documents on the call day.
    return material.call_date < cutoff.astimezone(_ET).date()


def _microsoft_period(call_date: date) -> tuple[int, int]:
    return call_date.year + int(call_date.month >= 10), ((call_date.month + 2) // 3) % 4 + 1


def _microsoft_time(doc, title: str, call_date: date) -> datetime | None:
    for node in doc.xpath("//cascade-browse-events-blade[@eventsdata]")[:1]:
        try:
            rows = json.loads(node.get("eventsdata")).get("Events", [])
        except (ValueError, AttributeError):
            continue
        for row in rows:
            if not isinstance(row, dict) or row.get("EventName") != title:
                continue
            clock = row.get("DateTime")
            raw = clock.get("UTC") if isinstance(clock, dict) else None
            instant = _iso_instant(raw + "Z" if isinstance(raw, str) and len(raw) == 19 else raw)
            if instant and instant.astimezone(_ET).date() == call_date:
                return instant
    return None


def _microsoft(get, period: tuple[int, int]) -> PublicCallMaterial | None:
    year, quarter = period
    url = f"{_MS}/en-us/investor/events/fy-{year}/earnings-fy-{year}-q{quarter}"
    doc = html.fromstring(_download(get, url))
    expected = f"Microsoft Fiscal Year {year} {_QUARTERS[quarter - 1]} Quarter Earnings Conference Call"
    day = None
    if any(expected.casefold() == _text(node).casefold() for node in doc.xpath("//h1|//span[contains(@class, 'h1')]")):
        for node in doc.xpath("//div[contains(@class, 'cmp-text')]/p/em")[:30]:
            day = _month_date(_text(node))
            if day:
                break
    if not day:
        return None

    # The transcript is a standalone rich-text block, separate from the earnings release and navigation.
    for section in doc.xpath("//div[contains(@class, 'cmp-text')]"):
        blocks = [_text(row) for row in section.xpath("./p|./ul/li|./ol/li")]
        if len(blocks) < 12 or not any(_month_date(block) == day for block in blocks[:5]):
            continue
        text = _excerpt(blocks)
        if len(text) < 600 or not _has_qa(blocks) or text.count(":") < 5:
            continue
        clock = _microsoft_time(doc, expected, day)
        return PublicCallMaterial(
            "MSFT", day, year, quarter, clock, _publication(doc, day, clock), expected, url,
            _LABELS["MSFT"], "transcript", text, _prepared(blocks),
        )
    return None


def _event_clock(raw: object, zone: object) -> datetime | None:
    if zone not in ("PT", "ET") or not isinstance(raw, str):
        return None
    try:
        return datetime.strptime(raw, "%m/%d/%Y %H:%M:%S").replace(tzinfo=_PT if zone == "PT" else _ET)
    except ValueError:
        return None


def _q4_rows(get, base: str, path: str, field: str, year: int, **extra) -> list:
    data = json.loads(_download(
        get, base + path, fmt="json",
        params={"LanguageId": 1, "pageSize": 32, "pageNumber": 0, "year": year, **extra},
    ))
    rows = data.get(field) if isinstance(data, dict) else None
    return rows if isinstance(rows, list) else []


def _q4_event(get, symbol: str, day: date | None, period: tuple[int, int] | None, as_of: datetime) -> _Event | None:
    base = _NVIDIA if symbol == "NVDA" else _GOOGLE
    match_title = _NVDA_TITLE if symbol == "NVDA" else _ALPHA_TITLE
    path = re.compile(
        r"/events-and-presentations/events-and-presentations/event-details/\d{4}/[A-Za-z0-9_-]+/(?:default\.aspx)?"
        if symbol == "NVDA" else r"/investor/events/event-details/\d{4}/[A-Za-z0-9_-]+/(?:default\.aspx)?"
    )
    if day:
        year = day.year
    elif symbol == "NVDA":
        year = period[0] if period[1] == 4 else period[0] - 1
    else:
        year = period[0] + int(period[1] == 4)
    rows = _q4_rows(get, base, _Q4_EVENTS, "GetEventListResult", year)
    matches = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = row.get("Title", "")
        match = match_title.fullmatch(title) if isinstance(title, str) else None
        if not match:
            continue
        a, b = (int(part) for part in match.groups())
        fy, fq = ((2000 + b if b < 100 else b), a) if symbol == "NVDA" else (a, b)
        stamp = _event_clock(row.get("StartDate"), row.get("TimeZone"))
        end = _event_clock(row.get("EndDate"), row.get("TimeZone"))
        url = _safe_url(base, row.get("LinkToDetailPage", ""), path)
        if not stamp or not url or stamp >= as_of or (end is not None and end > as_of):
            continue
        event = _Event(title, fy, fq, stamp, url)
        if (day is None or event.call_date == day) and (not period or (fy, fq) == period):
            matches.append(event)
    return matches[0] if matches and all(row == matches[0] for row in matches) else None


def _alphabet(get, symbol: str, event: _Event) -> PublicCallMaterial | None:
    doc = html.fromstring(_download(get, event.url))
    titles = doc.xpath("//*[contains(@id, 'spanEventDetailsTitle')]")
    dates = doc.xpath("//*[contains(@id, 'spanDateTime')]")
    sections = doc.xpath("//div[contains(@class, 'evergreen-event-body')]")
    if len(titles) != 1 or _text(titles[0]) != event.title or len(dates) != 1 or _month_date(_text(dates[0])) != event.call_date:
        return None
    if len(sections) != 1:
        return None
    paragraphs = [_text(line) for line in sections[0].xpath(".//p|.//ul/li|.//ol/li")]
    text = _excerpt(paragraphs)
    if len(text) < 600 or not any("transcript" in line.casefold() for line in paragraphs[:5]) or not _has_qa(paragraphs):
        return None
    return PublicCallMaterial(
        symbol, event.call_date, event.fiscal_year, event.fiscal_quarter, event.call_at,
        _publication(doc, event.call_date, event.call_at), event.title, event.url, _LABELS[symbol], "transcript",
        text, _prepared(paragraphs),
    )


def _pdf_pages(pdf: bytes) -> tuple[list[str], datetime | None]:
    if not pdf.startswith(b"%PDF-") or len(pdf) > _MAX_PDF_BYTES:
        return [], None
    command = [sys.executable, str(Path(__file__).resolve()), "--extract-transcript-pdf"]
    response = subprocess.run(command, input=pdf, capture_output=True, timeout=_MAX_PDF_SECONDS, check=True)
    parsed = json.loads(response.stdout)
    return parsed["pages"], _iso_instant(parsed.get("created_at"))


def _day_on_pdf_cover(cover: str, day: date) -> bool:
    month = _MONTHS[day.month - 1]
    return bool(
        re.search(rf"\b0?{day.day}\s*-?\s*(?:{month}|{month[:3]})\s*-?\s*{day.year}\b", cover, re.I)
        or re.search(rf"\bFINAL TRANSCRIPT\s+{day.isoformat()}\b", cover, re.I)
        or _month_date(cover) == day
    )


def _arm_clock(doc, day: date) -> datetime | None:
    matches = set()
    for block in doc.xpath('//p[contains(., "webcast with management")]')[:8]:
        text = _text(block)
        clock = re.search(r"\bat (\d{2}):(\d{2}) PT\b", text)
        if _month_date(text) == day and clock:
            hours, minutes = map(int, clock.groups())
            if 0 <= hours < 24 and 0 <= minutes < 60:
                matches.add(datetime(day.year, day.month, day.day, hours, minutes, tzinfo=_PT))
    return matches.pop() if len(matches) == 1 else None


def _arm(get, day: date | None, period: tuple[int, int] | None, as_of: datetime) -> PublicCallMaterial | None:
    doc = html.fromstring(_download(get, _ARM_QUARTERS))
    matches = set()
    static_file = re.compile(r"/static-files/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", re.I)
    groups = doc.xpath('//div[contains(concat(" ", normalize-space(@class), " "), " lfg-acc--item-wrapper ")]')
    for group in groups[:16]:
        years = group.xpath('./div[contains(@class, "lfg-acc--item-title")]')
        year_label = re.fullmatch(r"FYE(\d{2}|20\d{2})", _text(years[0])) if len(years) == 1 else None
        if not year_label:
            continue
        year = int(year_label[1])
        year = year + 2000 if year < 100 else year
        if period and period[0] != year:
            continue
        for card in group.xpath('.//div[h3 and div[contains(@class, "qrGridContent")]]')[:4]:
            heading = card.xpath('./h3')
            match = re.fullmatch(r"Q([1-4])", _text(heading[0])) if len(heading) == 1 else None
            if not match:
                continue
            quarter = int(match[1])
            if period and period[1] != quarter:
                continue
            clocks = card.xpath('.//div[contains(@class, "subgroup-date")]')
            if len(clocks) != 1:
                continue
            try:
                call_date = datetime.strptime(_text(clocks[0]), "%d %b %Y").date()
            except ValueError:
                continue
            if (day and call_date != day) or call_date >= as_of.astimezone(_ET).date():
                continue
            for anchor in card.xpath('.//a[@href]'):
                if _text(anchor) == "Conference Call Transcript" and (url := _safe_url(_ARM, anchor.get("href"), static_file)):
                    matches.add((year, quarter, call_date, url))
    if len(matches) != 1:
        return None
    year, quarter, call_date, url = matches.pop()
    pages, created_at = _pdf_pages(_download(get, url, fmt="pdf"))
    if not pages or (created_at and created_at > as_of):
        return None
    cover = pages[0]
    if (not re.search(r"\bArm Holdings Plc\s*\(ARM\s*\)", cover, re.I)
            or not re.search(rf"\bQ{quarter}\s+{year}\s+Earnings Call\b", cover, re.I)
            or not _day_on_pdf_cover(cover, call_date)):
        return None
    blocks = [re.sub(r"\bAN\s+SWER\b", "ANSWER", line.strip()) for page in pages for line in page.splitlines()
              if len(line.strip()) > 1 and not _NVDA_HEADER.match(line.strip())]
    text = _excerpt(blocks)
    if len(text) < 600 or not _has_qa(blocks):
        return None
    call_at = _arm_clock(doc, call_date)
    return PublicCallMaterial(
        "ARM", call_date, year, quarter, call_at, None, f"Arm Q{quarter} FY{year} Earnings Call",
        url, _LABELS["ARM"], "transcript", text, _prepared(blocks), call_date_source_url=_ARM_QUARTERS,
    )


def _nvidia(get, event: _Event, as_of: datetime) -> PublicCallMaterial | None:
    rows = _q4_rows(
        get, _NVIDIA, _Q4_REPORTS, "GetFinancialReportListResult", event.fiscal_year,
        reportTypes="|".join(quarter + " Quarter" for quarter in _QUARTERS),
    )
    paths = set()
    category = _QUARTERS[event.fiscal_quarter - 1] + " Quarter"
    pdf_path = re.compile(r"/141608511/files/(?:content_files|doc_financials)/[A-Za-z0-9_./-]+\.pdf")
    for report in rows:
        if not isinstance(report, dict) or str(report.get("ReportYear")) != str(event.fiscal_year) or report.get("ReportSubType") != category:
            continue
        for doc in report.get("Documents", []):
            if isinstance(doc, dict) and doc.get("DocumentCategory") == "transcript" and doc.get("DocumentTitle") == "Transcript":
                url = _safe_url(_NVIDIA_CDN, doc.get("DocumentPath", ""), pdf_path)
                if url and not any(part == ".." for part in urlsplit(url).path.split("/")):
                    paths.add(url)
    if len(paths) != 1:
        return None
    url = paths.pop()
    pages, created_at = _pdf_pages(_download(get, url, fmt="pdf"))
    if not pages or (created_at and created_at > as_of):
        return None
    cover = pages[0]
    labels = rf"\bQ{event.fiscal_quarter}\s+{event.fiscal_year}\s+Earnings Call\b"
    issuer_on_cover = re.search(r"NVIDIA[^\n]{0,20}\(NVDA(?: US Equity)?\s*\)", cover, re.I)
    if not _day_on_pdf_cover(cover, event.call_date) or not re.search(labels, cover, re.I) or not issuer_on_cover:
        return None
    blocks = [line.strip() for page in pages for line in page.splitlines()
              if len(line.strip()) > 1 and not _NVDA_HEADER.match(line.strip())]
    text = _excerpt(blocks)
    if len(text) < 600 or not _has_qa(blocks):
        return None
    return PublicCallMaterial(
        "NVDA", event.call_date, event.fiscal_year, event.fiscal_quarter, event.call_at, None, event.title,
        url, _LABELS["NVDA"], "transcript", text, _prepared(blocks),
    )


def get_us_public_call_material(
    symbol: str,
    call_date: date | None,
    *,
    as_of: datetime,
    fiscal_year: int | None = None,
    fiscal_quarter: int | None = None,
    request_get=None,
) -> PublicCallMaterial | None:
    """Return issuer material for the exact date and/or fiscal period, or no evidence."""
    canonical = symbol.strip().upper().removesuffix(".US") if isinstance(symbol, str) else ""
    if canonical not in _LABELS or not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        return None
    if call_date is not None and (type(call_date) is not date or call_date > as_of.astimezone(_ET).date()):
        return None
    period = None
    if fiscal_year is not None or fiscal_quarter is not None:
        if type(fiscal_year) is not int or type(fiscal_quarter) is not int:
            return None
        if not 1995 <= fiscal_year <= as_of.astimezone(_ET).year + 1 or fiscal_quarter not in range(1, 5):
            return None
        period = fiscal_year, fiscal_quarter
    if call_date is None and period is None:
        return None
    get = request_get or requests.get
    try:
        if canonical == "MSFT":
            material = _microsoft(get, period or _microsoft_period(call_date))
        elif canonical == "ARM":
            material = _arm(get, call_date, period, as_of)
        else:
            event = _q4_event(get, canonical, call_date, period, as_of)
            material = (_nvidia(get, event, as_of) if canonical == "NVDA" else _alphabet(get, canonical, event)) if event else None
        if material and (call_date is None or material.call_date == call_date) and _before_cutoff(material, as_of):
            return material
    except (OSError, TypeError, ValueError, requests.RequestException, etree.LxmlError, subprocess.SubprocessError) as err:
        _LOG.debug("Public earnings call material unavailable for %s (%s)", canonical, type(err).__name__)
    return None


def _extract_pdf_child() -> None:
    import resource

    import pypdf

    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CPU, (5, 6))
    payload = sys.stdin.buffer.read(_MAX_PDF_BYTES + 1)
    if not payload.startswith(b"%PDF-") or len(payload) > _MAX_PDF_BYTES:
        raise ValueError("invalid transcript PDF")
    reader = pypdf.PdfReader(BytesIO(payload), strict=True)
    if reader.is_encrypted or not 2 <= len(reader.pages) <= _MAX_PDF_PAGES:
        raise ValueError("unexpected transcript PDF")
    pages = []
    remaining = _MAX_TEXT
    for page in reader.pages:
        text = (page.extract_text() or "")[:remaining]
        pages.append(text)
        remaining -= len(text)
        if remaining <= 0:
            break
    try:
        created_at = reader.metadata.creation_date if reader.metadata else None
    except ValueError:
        created_at = None
    payload = {"pages": pages, "created_at": created_at.isoformat() if created_at else None}
    print(json.dumps(payload, ensure_ascii=True))


if __name__ == "__main__" and sys.argv[1:] == ["--extract-transcript-pdf"]:
    _extract_pdf_child()
