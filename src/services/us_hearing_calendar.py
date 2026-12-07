"""Bounded, public congressional hearing notices for identifiable U.S. issuers."""

from __future__ import annotations

import logging
import re
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock
from time import time
from typing import Literal, Mapping, Sequence
from urllib.parse import parse_qs, urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx
from lxml import etree, html

from data_provider.us_index_mapping import is_us_stock_code
from src.services.us_public_earnings import claim_earnings_refresh, read_earnings_observations, write_earnings_observations


logger = logging.getLogger(__name__)
_ET = ZoneInfo("America/New_York")
_HOUSE = "https://docs.house.gov/Committee/Calendar/"
_HOUSE_WEEK = f"{_HOUSE}ByWeek.aspx"
_HOUSE_EVENT = f"{_HOUSE}ByEvent.aspx"
_INTEL_FEED = "https://intelligence.house.gov/feed/"
_INTEL_COMMITTEE = "Permanent Select Committee on Intelligence"
_SENATE = {
    "https://www.banking.senate.gov/hearings": "Senate Committee on Banking, Housing, and Urban Affairs",
    "https://www.judiciary.senate.gov/committee-activity/hearings": "Senate Committee on the Judiciary",
    "https://www.help.senate.gov/hearings": "Senate Committee on Health, Education, Labor and Pensions",
}
_GOV_HOSTS = {"docs.house.gov", "intelligence.house.gov", *(urlsplit(url).hostname for url in _SENATE)}
_CACHE_KEY = "congressional-issuer-hearings:v1"
_CACHE_TTL = 3 * 3600
_STALE_TTL = 48 * 3600
_FAILURE_RETRY = 15 * 60
_REQUEST_WAIT = 0.10
_MAX_BODY = 900_000
_MAX_MEETINGS = 48
_MAX_EVENTS_PER_SOURCE = 96
_INDEX_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="congress-notices")
_REFRESH_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hearing-calendar")
_LOCK = Lock()
_JOBS: dict[Path, Future] = {}
_MONTH = r"January|February|March|April|May|June|July|August|September|October|November|December"
_DATE = re.compile(rf"\b({_MONTH})\s+(\d{{1,2}})(?:,\s*(\d{{4}}))?", re.I)
_TIME = re.compile(r"\b(\d{1,2}:\d{2})\s*([AP]M)\b", re.I)
_WITHDRAWN = re.compile(r"\b(cancell?ed|postponed(?!\s+to)|withdrawn|called off)\b", re.I)
_CORPORATE_SUFFIX = re.compile(r"\b(?:incorporated|inc|corporation|corp|company|co|llc|ltd|lp|plc|limited)$")
_CURATED_ALIASES = {
    "NVDA": ("NVIDIA", "NVIDIA Corporation"),
    "AAPL": ("Apple Inc", "Apple"),
    "AMD": ("Advanced Micro Devices", "AMD"),
    "MSFT": ("Microsoft Corporation", "Microsoft"),
    "AMZN": ("Amazon.com Inc", "Amazon", "Amazon Web Services", "AWS"),
    "GOOG": ("Alphabet Inc", "Google", "Google LLC", "YouTube"),
    "GOOGL": ("Alphabet Inc", "Google", "Google LLC", "YouTube"),
    "META": ("Meta Platforms Inc", "Meta Platforms", "Meta", "Facebook"),
    "INTC": ("Intel Corporation", "Intel"),
    "TSLA": ("Tesla Inc", "Tesla"),
    "AVGO": ("Broadcom Inc", "Broadcom"),
    "ORCL": ("Oracle Corporation", "Oracle"),
    "MU": ("Micron Technology", "Micron"),
    "QCOM": ("Qualcomm Incorporated", "Qualcomm"),
    "RBLX": ("Roblox Corporation", "Roblox"),
    "WMT": ("Walmart Inc", "Walmart"),
    "COST": ("Costco Wholesale Corporation", "Costco"),
    "JPM": ("JPMorgan Chase & Co", "JPMorgan Chase", "JPMorgan"),
    "GS": ("The Goldman Sachs Group", "Goldman Sachs"),
    "BA": ("The Boeing Company", "Boeing"),
    "UNH": ("UnitedHealth Group", "UnitedHealthcare"),
}


@dataclass(frozen=True)
class IssuerHearing:
    symbol: str
    name: str
    title: str
    report_date: date
    scheduled_at: datetime | None
    source: Literal["us_house", "us_senate"]
    source_url: str
    witness: str | None = None
    committee: str | None = None
    summary: str | None = None
    summary_zh: str | None = None
    status: Literal["scheduled", "requested"] = "scheduled"
    closed: bool = False
    stale: bool = False


@dataclass(frozen=True)
class HearingCalendarSnapshot:
    events: tuple[IssuerHearing, ...] = ()
    status: Literal["ready", "partial", "unavailable", "stale"] = "unavailable"
    checked_at: datetime | None = None
    refresh_pending: bool = False


@dataclass(frozen=True)
class _Notice:
    title: str
    day: str
    scheduled_at: str | None
    link: str
    source: str
    committee: str
    affiliations: tuple[tuple[str, str], ...]
    closed: bool = False
    status: str = "scheduled"
    summary: str | None = None
    summary_zh: str | None = None


def _text(value: str) -> str:
    return " ".join(value.split())


def _first(tree, xpath: str) -> str:
    values = tree.xpath(xpath)
    if isinstance(values, str):
        return _text(values)
    return _text(str(values[0])) if values else ""


def _known_url(value: str) -> bool:
    try:
        url = urlsplit(value)
        return url.scheme == "https" and url.netloc in _GOV_HOSTS and not url.fragment
    except ValueError:
        return False


def _fetch(url: str) -> bytes:
    if not _known_url(url):
        raise ValueError("Unsupported hearing source")
    deadline = time() + 5
    with httpx.stream("GET", url, follow_redirects=False, timeout=2.5, headers={"Accept-Encoding": "identity"}) as response:
        if response.status_code != 200:
            raise ValueError("Congressional record unavailable")
        body = bytearray()
        for chunk in response.iter_bytes(16_384):
            body.extend(chunk)
            if len(body) > _MAX_BODY or time() > deadline:
                raise ValueError("Congressional record too large or slow")
    return bytes(body)


def _date_text(value: str, year: int | None = None) -> date | None:
    matched = _DATE.search(value)
    if not matched or not (matched[3] or year):
        return None
    try:
        return datetime.strptime(f"{matched[1]} {matched[2]} {matched[3] or year}", "%B %d %Y").date()
    except ValueError:
        return None


def _time_text(day: date, value: str) -> str | None:
    matched = _TIME.search(value)
    if not matched:
        return None
    try:
        return datetime.combine(day, datetime.strptime(f"{matched[1]} {matched[2].upper()}", "%I:%M %p").time(), _ET).isoformat()
    except ValueError:
        return None


def _iso_stamp(value: str) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(_ET) if stamp.tzinfo else stamp.replace(tzinfo=_ET)
    except ValueError:
        return None


def _house_refs(body: bytes) -> list[str]:
    root = html.fromstring(body)
    if not root.xpath("//*[@id='MainContent_LabelCalendar']"):
        raise ValueError("House calendar markup unavailable")
    result = []
    for link in root.xpath("//a[contains(@href, 'ByEvent.aspx?EventID=')]/@href"):
        candidate = urljoin(_HOUSE, link)
        parsed = urlsplit(candidate)
        entries = parse_qs(parsed.query).get("EventID", [])
        if parsed.hostname == "docs.house.gov" and parsed.path == urlsplit(_HOUSE_EVENT).path and len(entries) == 1 and re.fullmatch(r"[0-9]{3,9}", entries[0]):
            result.append(f"{_HOUSE_EVENT}?EventID={entries[0]}")
    return list(dict.fromkeys(result))


def _intel_topic(title: str, committee: str) -> bool:
    return committee == _INTEL_COMMITTEE and bool(re.search(r"foreign (?:ci|counterintelligence) threats", title, re.I))


def _house_notice(body: bytes, url: str) -> _Notice | None:
    tree = html.fromstring(body)
    panels = tree.xpath("//*[@id='previewPanel']")
    if not panels:
        raise ValueError("House meeting detail unavailable")
    panel = panels[0]
    heading = _text(" ".join(panel.xpath(".//h1/text()")))
    if not heading.startswith("Hearing:") or _WITHDRAWN.search(heading):
        return None
    title = heading.removeprefix("Hearing:").strip()[:240]
    meeting = _first(panel, "string(.//p[@class='meetingTime'])")
    status = _text(" ".join(panel.xpath(".//strong[@class='status-alert']//text()")))
    day = _date_text(meeting)
    if day is None or _WITHDRAWN.search(status):
        return None
    committee = _first(panel, ".//h1//blockquote/p/text()")[:160]
    affiliations = tuple(
        (_first(row, "./strong/text()")[:120], _first(row, "./small/text()")[:260])
        for row in panel.xpath(".//div[@class='witnessPanel']/p")[:20]
    )
    closed = bool(re.search(r"\(closed\)|classified", title, re.I))
    summary = None
    summary_zh = None
    if _intel_topic(title, committee) and any(
        re.search(r"\bJensen Huang\b", name, re.I) and _company_matches(organization, {"nvidia"})
        for name, organization in affiliations
    ):
        summary = "The closed hearing concerns foreign counterintelligence threats to advanced U.S. technology companies. NVIDIA CEO Jensen Huang is listed as a witness. The public notice gives no testimony or findings."
        summary_zh = "这场闭门听证关注美国先进科技企业面临的外国反情报威胁，英伟达首席执行官黄仁勋列为证人。公开通知未披露证词或结论。"
    return _Notice(title, day.isoformat(), _time_text(day, meeting), url, "us_house", committee, affiliations, closed,
                   summary=summary, summary_zh=summary_zh)


def _senate_refs(body: bytes, index: str, first: date, last: date) -> list[tuple[str, str, str]]:
    tree = html.fromstring(body)
    times = tree.xpath("//time[@datetime]")
    if not times:
        raise ValueError("Senate committee calendar markup unavailable")
    output = {}
    for node in times:
        stamp = _iso_stamp(node.attrib["datetime"])
        if stamp is None or not first <= stamp.date() <= last:
            continue
        parent = node.getparent()
        for _ in range(5):
            if parent is None or parent.tag in ("main", "body"):
                break
            links = []
            for href in parent.xpath(".//a[@href]/@href"):
                candidate = urljoin(index, href)
                url = urlsplit(candidate)
                path = urlsplit(index).path + "/"
                if (url.hostname == urlsplit(index).hostname and url.path.startswith(path) and url.path != path
                        and not url.query and _known_url(candidate)):
                    links.append(candidate)
            if links:
                if len(set(links)) == 1:
                    output[links[0]] = (stamp.isoformat(), _SENATE[index])
                break
            parent = parent.getparent()
    return [(link, *details) for link, details in output.items()]


def _senate_notice(body: bytes, url: str, indexed: str, committee: str) -> _Notice | None:
    tree = html.fromstring(body)
    stamp = _iso_stamp(indexed)
    hearing = tree.xpath("//*[@id='hearingcontent']")
    content = hearing[0] if hearing else tree
    title = _text(" ".join(content.xpath("(.//h1)[1]//text()")))[:240]
    if not title or stamp is None or _WITHDRAWN.search(title):
        return None
    notices = " ".join(content.xpath(".//*[contains(@class,'alert') or contains(@class,'status')]//text()"))
    if _WITHDRAWN.search(notices):
        return None
    date_line = _text(" ".join(content.xpath(".//p[contains(@class,'hearing-meta')]//text()")))
    actual_date = _date_text(date_line)
    if actual_date is not None and actual_date != stamp.date():
        return None  # Conflicting dates must be resolved by the current schedule.
    witnesses = content.xpath(".//*[contains(concat(' ',normalize-space(@class),' '),' vcard ')]")[:24]
    affiliations = tuple(
        (_first(row, "string(.//*[contains(concat(' ',normalize-space(@class),' '),' fn ')])")[:120],
         _first(row, "string(.//*[contains(concat(' ',normalize-space(@class),' '),' org ')])")[:260])
        for row in witnesses
    )
    if not any(name or company for name, company in affiliations):
        return None
    summary = f"The hearing concerns {title[:200]}."
    summary_zh = None
    if "u.s. export controls" in title.lower() and "banking" in committee.lower() and any(
        re.search(r"\bJensen Huang\b", name, re.I) and _company_matches(organization, {"nvidia"})
        for name, organization in affiliations
    ):
        summary = "The hearing concerns oversight of U.S. export controls and the American AI industry. The committee lists NVIDIA CEO Jensen Huang as a witness."
        summary_zh = "这场听证审查美国出口管制及其与美国人工智能产业的关系。委员会列出的证人包括英伟达首席执行官黄仁勋。"
        if any("testimony" in _text(link.text_content()).lower() and _known_url(urljoin(url, link.attrib["href"]))
               for row in witnesses for link in row.xpath(".//a[@href]") if "jensen" in row.text_content().lower()):
            summary += " The committee published his written testimony."
            summary_zh += "委员会已发布他的书面证词。"
    return _Notice(title, stamp.date().isoformat(), _time_text(stamp.date(), date_line) or stamp.isoformat(),
                   url, "us_senate", committee, affiliations,
                   summary=summary, summary_zh=summary_zh)


def _intel_notice(body: bytes, now: datetime) -> tuple[_Notice | None, bool]:
    root = etree.fromstring(body, parser=etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    if root.tag != "rss":
        raise ValueError("House Intelligence feed unavailable")
    candidates = []
    for item in root.findall("./channel/item")[:30]:
        title = _text(item.findtext("title", ""))
        if not re.search(r"\bJensen Huang\b", title, re.I) or not re.search(r"\b(classified hearing|house intel committee)\b", title, re.I):
            continue
        url = item.findtext("link", "").strip()
        if not _known_url(url) or urlsplit(url).hostname != "intelligence.house.gov":
            continue
        try:
            published = parsedate_to_datetime(item.findtext("pubDate", "")).astimezone(_ET)
        except (ValueError, TypeError):
            continue
        if not now - timedelta(days=35) <= published <= now:
            continue
        candidates.append((published, title, url, item))
    if not candidates:
        return None, False
    published, title, url, item = max(candidates, key=lambda row: row[0])
    if _WITHDRAWN.search(title):
        return None, True
    content = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded", item.findtext("description", ""))
    article = html.fromstring(content) if content else None
    narrative = _text(article.text_content()) if article is not None else ""
    # Only committee press notices explicitly scheduling this appearance, or
    # requesting a dated appearance, supplement the meeting repository.
    confirmed = bool(re.search(r"set to (?:appear|testify)|will (?:appear|testify)", f"{title} {narrative[:440]}", re.I))
    requested = bool(re.search(r"\brequests?\b|\brequesting\b", title, re.I))
    dated = _date_text(title, published.year)
    if dated is None:
        dated = _date_text(narrative, published.year)
    if not dated or not (confirmed or requested):
        return None, False
    if requested and not confirmed and article is not None:
        for href in article.xpath("//a[@href]/@href"):
            candidate = urljoin(url, href)
            parsed = urlsplit(candidate)
            if (_known_url(candidate) and parsed.hostname == "intelligence.house.gov"
                    and parsed.path.startswith("/wp-content/uploads/") and parsed.path.lower().endswith(".pdf")):
                url = candidate
                break
    summary = (
        "House Intelligence announced that NVIDIA CEO Jensen Huang is set to testify in a classified session."
        if confirmed else "House Intelligence requested that NVIDIA CEO Jensen Huang testify in a classified session; the invitation does not confirm attendance."
    )
    zh = (
        "众议院情报委员会宣布，英伟达首席执行官黄仁勋将出席闭门听证。"
        if confirmed else "众议院情报委员会已邀请英伟达首席执行官黄仁勋出席闭门听证，出席仍待确认。"
    )
    return _Notice(title, dated.isoformat(), None, url, "us_house", _INTEL_COMMITTEE, (("Jensen Huang", "NVIDIA"),),
                   True, "scheduled" if confirmed else "requested", summary, zh), False


def _weeks(first: date, last: date, today: date) -> list[str]:
    sunday = first - timedelta(days=(first.weekday() + 1) % 7)
    weeks = [sunday + timedelta(days=days) for days in range(0, (last - sunday).days + 1, 7)]
    weeks.sort(key=lambda day: abs((day + timedelta(days=3) - today).days))
    return [f"{_HOUSE_WEEK}?WeekOf={day:%m%d%Y}_{day + timedelta(days=6):%m%d%Y}" for day in weeks]


def _safe_source(work, *args):
    try:
        return work(*args), True
    except (ValueError, httpx.HTTPError, etree.LxmlError) as exc:
        logger.info("Official congressional hearing source unavailable (%s)", type(exc).__name__)
        return None, False


def _scan(today: date, now: datetime) -> tuple[list[_Notice], str]:
    first, last = today - timedelta(days=6), today + timedelta(days=29)
    houses = [_INDEX_POOL.submit(_safe_source, lambda link: _house_refs(_fetch(link)), url)
              for url in _weeks(first, last, today)]
    senates = [_INDEX_POOL.submit(_safe_source, lambda link: _senate_refs(_fetch(link), link, first, last), url)
               for url in _SENATE]
    intel = _INDEX_POOL.submit(_safe_source, lambda: _intel_notice(_fetch(_INTEL_FEED), now))
    house_rows = [job.result() for job in houses]
    senate_rows = [job.result() for job in senates]
    intel_press, intel_ok = intel.result()
    house_links = list(dict.fromkeys(link for links, ok in house_rows if ok for link in links))
    senate_refs = list(dict.fromkeys(ref for refs, ok in senate_rows if ok for ref in refs))
    limited = len(house_links) + len(senate_refs) > _MAX_MEETINGS
    senate_refs = senate_refs[:_MAX_MEETINGS]
    house_links = house_links[:_MAX_MEETINGS - len(senate_refs)]
    details = [_INDEX_POOL.submit(_safe_source, lambda link: _house_notice(_fetch(link), link), url)
               for url in house_links]
    details.extend(_INDEX_POOL.submit(
        _safe_source, lambda link, stamp, committee: _senate_notice(_fetch(link), link, stamp, committee), url, stamp, committee,
    ) for url, stamp, committee in senate_refs)
    meeting_rows = [job.result() for job in details]
    notices = [notice for notice, ok in meeting_rows if ok and notice is not None and notice.affiliations]
    if intel_ok:
        direct, withdrawn = intel_press
        related = [notice for notice in notices if _intel_topic(notice.title, notice.committee) and any(
            re.search(r"\bJensen Huang\b", name, re.I) for name, _ in notice.affiliations
        )]
        if withdrawn or (direct is not None and direct.status == "scheduled"):
            notices = [notice for notice in notices if notice not in related or (not withdrawn and notice.day == direct.day)]
        if direct is not None and not any(notice in notices for notice in related):
            notices.append(direct)

    successes = [ok for _, ok in (*house_rows, *senate_rows, *meeting_rows, (None, intel_ok))]
    status = "ready" if all(successes) and not limited else "partial" if any(successes) else "unavailable"
    return [notice for notice in notices if first.isoformat() <= notice.day <= last.isoformat()][:_MAX_EVENTS_PER_SOURCE], status


def _norm(value: str) -> str:
    words = re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()
    for _ in range(2):
        words = _CORPORATE_SUFFIX.sub("", words).strip()
    return words.removeprefix("the ")


def _company_matches(affiliation: str, aliases: set[str]) -> bool:
    if re.search(r"\bformer\b|\bpreviously\b|\bretired\b", affiliation, re.I):
        return False
    # Match the structured organization or a last trailing organization; do not
    # associate an issuer from a policy title or an incidental reference.
    parts = [affiliation, re.split(r"[,;]\s+|\s+at\s+", affiliation)[-1]]
    # Legal suffixes may be split by a comma (Apple, Inc.).
    parts.append(re.split(r"[,;]\s+|\s+at\s+", re.sub(r",\s*(Inc|Corp|LLC|Ltd)\.?$", r" \1", affiliation, flags=re.I))[-1])
    return any(_norm(value) in aliases for value in parts)


def _match(notice: _Notice, companies: Mapping[str, tuple[str, set[str]]], *, stale: bool) -> list[IssuerHearing]:
    if not _known_url(notice.link) or notice.source not in {"us_house", "us_senate"} or notice.status not in {"scheduled", "requested"}:
        return []
    day = date.fromisoformat(notice.day)
    scheduled = _iso_stamp(notice.scheduled_at) if notice.scheduled_at else None
    if scheduled is not None and scheduled.date() != day:
        return []
    result = []
    for code, (name, aliases) in companies.items():
        for witness, organization in notice.affiliations:
            exact_nvidia_witness = code == "NVDA" and not organization and bool(re.fullmatch(
                r"(?:(?:Mr|Dr)\.?\s+)?Jensen Huang", witness, flags=re.I,
            ))
            if _company_matches(organization, aliases) or exact_nvidia_witness:
                result.append(IssuerHearing(
                    code, name, notice.title, day, scheduled, notice.source, notice.link, witness or None,
                    notice.committee or None, notice.summary or f"{notice.committee} lists {witness or name} for the hearing on {notice.title}.",
                    notice.summary_zh, notice.status, notice.closed, stale,
                ))
                break
    return result


def _companies(codes: Sequence[str], names: Mapping[str, str] | None) -> dict[str, tuple[str, set[str]]]:
    companies = {}
    for raw in codes:
        if not isinstance(raw, str):
            continue
        code = raw.strip().upper().removesuffix(".US").replace("-", ".").replace("_", ".")
        if not is_us_stock_code(code):
            continue
        known = _CURATED_ALIASES.get(code, ())
        custom = (names or {}).get(code)
        if not isinstance(custom, str) or not custom.isprintable() or not 7 <= len(custom) <= 120 or _norm(custom) == _norm(code):
            custom = None
        if known or custom:
            companies[code] = (known[0] if known else custom, {_norm(value) for value in (*known, *((custom,) if custom else ()))})
    return companies


def _read(path: Path) -> tuple[list[_Notice], datetime | None, str, bool]:
    observed = read_earnings_observations(path, [_CACHE_KEY, f"failure:{_CACHE_KEY}"], stale_for=_STALE_TTL)
    failure = observed.get(f"failure:{_CACHE_KEY}")
    retry_delayed = bool(failure and failure[0] > time())
    if _CACHE_KEY not in observed:
        return [], None, "unavailable", not retry_delayed
    try:
        expires, payload = observed[_CACHE_KEY]
        checked_at = datetime.fromisoformat(payload["checked_at"])
        notices = [_Notice(**row) for row in payload["events"]]
        expired = expires <= time()
        return notices, checked_at, "stale" if expired else payload["status"], expired and not retry_delayed
    except (KeyError, ValueError, TypeError):
        return [], None, "unavailable", not retry_delayed


def _refresh(path: Path, now: datetime) -> None:
    key = f"lease:{_CACHE_KEY}"
    token = claim_earnings_refresh(path, key, 60)
    if token is None:
        return
    _, _, _, needed = _read(path)
    rows = {}
    try:
        if needed:
            records, status = _scan(now.date(), now)
            if status == "unavailable":
                rows = {f"failure:{_CACHE_KEY}": (time() + _FAILURE_RETRY, {"reason": "official_sources_unavailable"})}
            else:
                rows = {_CACHE_KEY: (time() + (_CACHE_TTL if status == "ready" else _FAILURE_RETRY), {
                    "checked_at": datetime.now(timezone.utc).isoformat(), "status": status,
                    "events": [asdict(record) for record in records],
                })}
    finally:
        write_earnings_observations(path, rows, release=(key, token))


def get_us_hearing_calendar(
    stock_codes: Sequence[str], *, config, now: datetime, end: date, start: date | None = None,
    company_names: Mapping[str, str] | None = None, cache_only: bool = False,
) -> HearingCalendarSnapshot:
    """Read shared issuer hearing notices, refreshing government listings in the background."""
    companies = _companies(stock_codes, company_names)
    if not companies:
        return HearingCalendarSnapshot(status="partial" if stock_codes else "ready")
    now = now.astimezone(_ET) if now.tzinfo else now.replace(tzinfo=_ET)
    first = max(start or now.date(), now.date() - timedelta(days=6))
    last = min(end, now.date() + timedelta(days=29))
    if first > last:
        return HearingCalendarSnapshot(status="ready")
    database = Path(config.database_path).expanduser().resolve()
    path = database.with_name(f"{database.name}.us-hearings.sqlite3")
    notices, checked_at, status, needed = _read(path)
    pending = False
    if needed and not cache_only:
        with _LOCK:
            for completed in [key for key, task in _JOBS.items() if task.done()]:
                _JOBS.pop(completed, None)
            job = _JOBS.get(path)
            if job is None and not _JOBS:
                job = _JOBS[path] = _REFRESH_POOL.submit(_refresh, path, now)
        if job is not None:
            try:
                job.result(timeout=_REQUEST_WAIT)
                notices, checked_at, status, pending = _read(path)
            except TimeoutError:
                pending = True
            except (OSError, TypeError, ValueError) as exc:
                logger.info("Congressional issuer calendar unavailable (%s)", type(exc).__name__)

    events = {}
    for notice in notices:
        if first.isoformat() <= notice.day <= last.isoformat():
            for event in _match(notice, companies, stale=status == "stale"):
                if event.status == "requested" and event.report_date < now.date():
                    continue
                events[event.source_url, event.symbol] = event
    ordered = tuple(sorted(events.values(), key=lambda event: (event.report_date, event.title, event.symbol)))
    return HearingCalendarSnapshot(ordered, status, checked_at, pending)
