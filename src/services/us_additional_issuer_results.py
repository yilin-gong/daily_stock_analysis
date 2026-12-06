"""Verified quarterly disclosures for a few U.S.-listed issuers.

Foreign issuers do not always publish quarterly CompanyFacts. Both adapters
read their standalone three-month results as furnished to EDGAR and retain the
SEC acceptance instant, so a historical report cannot use a later release.
"""
from __future__ import annotations

import calendar
import re
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from lxml import etree, html

from src.services import us_filing_source as edgar
from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.services.us_quarterly_earnings import _ROWS, _quarter_index

_ISSUERS = {"GFS": ("0001709048", "ifrs", "GlobalFoundries"), "NBIS": ("0001513845", "us_gaap", "Nebius Group"),
            "ANT": ("0002130357", "us_gaap", "Anthropic")}
_EDGAR = "https://www.sec.gov"
_NEBIUS_FINANCIALS = "https://nebius.com/financials"
_FIRST_NEBIUS_QUARTER = date(2024, 9, 30)
_ANT_PROSPECTUS_ACCESSION = "0001628280-26-074944"
_ANT_PROSPECTUS = f"{_EDGAR}/Archives/edgar/data/2130357/000162828026074944/anthropicpbc-424b4.htm"
_ANT_PROSPECTUS_ACCEPTED = datetime.fromisoformat("2026-11-19T11:05:50+00:00")
_ANT_VERIFIED_AT = "2026-12-06T02:03:57.270519+00:00"
_MAX_BODY = 2_000_000
_BUDGET = 7.0
_CACHE_TTL = 6 * 3600
_METRICS = ("revenue", "net_income", "diluted_eps", "gross_profit", "gross_margin_pct", "operating_cash_flow")
_MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
_DATE_TEXT = rf"{_MONTH} \d{{1,2}}, 20\d{{2}}"
_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\.html?", re.I)
_NUMBER = re.compile(r"(?:\(?-?\d[\d,]*(?:\.\d+)?\)?|[—–-])")
_USD_MILLIONS = re.compile(r"in USD\s*\$?\s*millions", re.I)


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value or "")
    except (TypeError, ValueError):
        return None


def _date_word(value: str) -> date | None:
    try:
        return datetime.strptime(value, "%B %d, %Y").date()
    except ValueError:
        return None


def _stamp(value: Any) -> datetime | None:
    cleaned = edgar._acceptance(value)
    return datetime.fromisoformat(cleaned) if cleaned is not None else None


def _quarter_end(year: int, quarter: int) -> date:
    month = quarter * 3
    return date(year, month, calendar.monthrange(year, month)[1])


def _download(client: httpx.Client, url: str, deadline: float):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc not in {"www.sec.gov", "nebius.com"}:
        return None
    if parsed.netloc == "www.sec.gov":
        def parse(body: bytes) -> dict | None:
            try:
                return {"document": html.fromstring(body, parser=html.HTMLParser(encoding="utf-8", no_network=True))}
            except (ValueError, etree.ParserError):
                return None
        reply = edgar._request(url, deadline, max_bytes=_MAX_BODY, parser=parse)
        return reply.data["document"] if reply.data is not None else None
    remaining = min(2.5, deadline - time.monotonic())
    if remaining <= 0:
        return None
    headers = {"User-Agent": "DailyStockAnalysis public results", "Accept": "text/html"}
    try:
        with client.stream("GET", url, timeout=remaining, headers=headers) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes(65_536):
                if len(body) + len(chunk) > _MAX_BODY or time.monotonic() >= deadline:
                    return None
                body.extend(chunk)
        return html.fromstring(bytes(body), parser=html.HTMLParser(no_network=True)) if body else None
    except (httpx.HTTPError, ValueError, etree.ParserError, OSError):
        return None


def _text(node) -> str:
    return " ".join(" ".join(node.itertext()).split())


def _rows(table) -> list[list[str]]:
    return [[text for cell in row.xpath("./td|./th") if (text := _text(cell))]
            for row in table.xpath(".//tr")[:130]]


def _amounts(cells: list[str]) -> list[Decimal | None]:
    result = []
    for cell in cells:
        candidate = cell.replace(" ", "").replace("$", "").replace(",", "").replace("−", "-")
        if not _NUMBER.fullmatch(candidate):
            continue
        if candidate in {"—", "–", "-"}:
            result.append(None)
            continue
        try:
            result.append(Decimal(candidate.strip("()")) * (-1 if candidate.startswith("(") else 1))
        except InvalidOperation:
            continue
    return result


def _table_value(rows: list[list[str]], label: str, index: int) -> Decimal | None:
    candidates = [row for row in rows if row and re.fullmatch(label, row[0], re.I)]
    if len(candidates) != 1:
        return None
    values = _amounts(candidates[0][1:])
    return values[index] if index < len(values) else None


def _millions(value: Decimal | None) -> int | None:
    return int(value * 1_000_000) if value is not None else None


def _gfs_values(document, period: date) -> dict | None:
    quarter = period.month // 3
    labels = {f"Q{quarter} {period.year}", f"Q{quarter}'{period.year % 100:02d}"}
    for table in document.xpath("//table")[:10]:
        rows = _rows(table)
        if not any(row and row[0].replace("’", "'") in labels and len(row) >= 3 for row in rows[:8]):
            continue
        revenue = _table_value(rows, r"Net revenue", 0)
        profit = _table_value(rows, r"Net (?:income|loss)(?: \(loss\))?", 0)
        eps = _table_value(rows, r'Diluted earnings(?: \(loss\))? per share(?: \("EPS"\))?', 0)
        if revenue is None or profit is None or eps is None:
            continue
        margin = _table_value(rows, r"Gross margin", 0)
        return {"revenue": _millions(revenue), "net_income": _millions(profit), "diluted_eps": float(eps),
                "gross_profit": _millions(_table_value(rows, r"Gross profit", 0)),
                "gross_margin_pct": float(margin) if margin is not None else None,
                "operating_cash_flow": _millions(_table_value(rows, r"Cash from operating activities", 0))}
    return None


def _nbis_index(rows: list[list[str]], period: date) -> int | None:
    period_header = f"three months ended {period:%B} {period.day}".lower()
    for i, row in enumerate(rows[:10]):
        if not any(cell.lower().startswith(period_header) for cell in row):
            continue
        for years in rows[i + 1:i + 4]:
            if years and _USD_MILLIONS.fullmatch(years[0]):
                years = years[1:]
            if len(years) < 2:
                continue
            labels = [re.fullmatch(r"(20\d{2})(?:\s*[*†‡])?", value) for value in years[:2]]
            if all(labels):
                current = [column for column, label in enumerate(labels) if label[1] == str(period.year)]
                return current[0] if len(current) == 1 else None
    return None


def _nbis_values(document, period: date) -> dict | None:
    revenue = net = eps = gross = cash = None
    for table in document.xpath("//table")[:24]:
        rows = _rows(table)
        index = _nbis_index(rows, period)
        if index is None:
            continue
        for i, row in enumerate(rows):
            if not row or not re.fullmatch(r"Net income / \(loss\) per Class\s*A and Class\s*B share:", row[0], re.I):
                continue
            diluted = _table_value(rows[i + 1:i + 3], r"Diluted", index)
            sales = _table_value(rows, r"Revenues", index)
            reported = _table_value(rows, r"Net income / \(loss\)", index)
            if sales is not None and reported is not None and diluted is not None:
                revenue, net, eps = sales, reported, diluted
                gross = _table_value(rows, r"Gross profit", index)
        candidate = _table_value(rows, r"Net cash provided by / \(used in\) operating activities", index)
        if candidate is not None:
            cash = candidate
    if revenue is None or net is None or eps is None:
        return None
    return {"revenue": _millions(revenue), "net_income": _millions(net), "diluted_eps": float(eps),
            "gross_profit": _millions(gross), "gross_margin_pct": None, "operating_cash_flow": _millions(cash)}


def _nbis_revenue_only(document, period: date) -> dict | None:
    amounts = set()
    for table in document.xpath("//table")[:12]:
        rows = _rows(table)
        if not any(_USD_MILLIONS.fullmatch(cell) for row in rows[:3] for cell in row):
            continue
        index = _nbis_index(rows, period)
        if index is not None and (revenue := _table_value(rows, r"Revenues", index)) is not None:
            amounts.add(_millions(revenue))
    return {"revenue": amounts.pop()} if len(amounts) == 1 else None


def _release(symbol: str, document, period: date, accepted: datetime, source_url: str) -> dict | None:
    if not 0 < (accepted.date() - period).days <= 120:
        return None
    if symbol == "NBIS" and period < _FIRST_NEBIUS_QUARTER:
        return None
    _, basis, name = _ISSUERS[symbol]
    words = _text(document)[:18_000]
    date_regex = rf"{period:%B} {period.day}, {period.year}"
    title = (r"GlobalFoundries Reports (?:First|Second|Third|Fourth) Quarter" if symbol == "GFS"
             else r"Nebius (?:Group(?: N\.V\.)? )?(?:reports|announces) (?:first|second|third|fourth) quarter")
    if (not re.search(title, words[:3_500], re.I) or not re.search(rf"(?:Nasdaq\s*:\s*{symbol}|\(NASDAQ\s*:\s*{symbol}\))", words, re.I)
            or not re.search(date_regex, words[:7_000]) or not re.search(r"(?:millions|USD million)", words, re.I)):
        return None
    metrics = (_gfs_values(document, period) if symbol == "GFS" else
               _nbis_values(document, period) or _nbis_revenue_only(document, period))
    if metrics is None:
        return None
    return {"symbol": symbol, "fiscal_year": period.year, "fiscal_quarter": period.month // 3,
            "period_start": date(period.year, period.month - 2, 1).isoformat(), "period_end": period.isoformat(),
            "currency": "USD", "accounting_basis": basis, "published_date": accepted.date().isoformat(),
            "published_at": None, "known_by": accepted.isoformat(), "source_url": source_url,
            "source_label": f"{name} · SEC Form 6-K exhibit", "source_kind": "issuer_release",
            "metrics": {key: metrics.get(key) for key in _METRICS}}


def _nbis_public_dates(document) -> dict[date, date]:
    result = {}
    for title in document.xpath("//h2")[:100] if document is not None else ():
        caption = _text(title)
        match = re.fullmatch(r"Q([1-4])(?:\s*(?:and|&|/|-)\s*(?:full year|FY))?\s+(20\d{2})", caption, re.I)
        if not match:
            continue
        container = next((p for p in title.iterancestors("div")
                          if "pc-attachment-card__wrap" in (p.get("class") or "").split()), None)
        dates = re.findall(_DATE_TEXT, _text(container)) if container is not None else []
        if len(dates) == 1 and (published := _date_word(dates[0])) is not None:
            end = _quarter_end(int(match[2]), int(match[1]))
            if published > end and (published - end).days <= 100:
                result[published] = end
    return result


def _submission_urls(filing: dict, cik: str) -> tuple[str, str] | None:
    accession = filing.get("accession") or ""
    name = filing.get("primary_document") or ""
    if not edgar._ACCESSION.fullmatch(accession) or not _FILE_NAME.fullmatch(name) or ".." in name:
        return None
    prefix = f"{_EDGAR}/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
    return (prefix, prefix + name) if filing.get("url") == prefix + name else None


def _exhibit(client: httpx.Client, filing: dict, cik: str, deadline: float):
    pair = _submission_urls(filing, cik)
    if pair is None:
        return None
    prefix, primary = pair
    cover = _download(client, primary, deadline)
    if cover is None:
        return None
    sources = set()
    for link in cover.xpath("//a[@href]"):
        if not re.fullmatch(r"(?:Exhibit\s*)?99[.]1", _text(link), re.I):
            continue
        joined = urljoin(primary, link.get("href"))
        leaf = joined[len(prefix):] if joined.startswith(prefix) else ""
        if _FILE_NAME.fullmatch(leaf) and ".." not in leaf:
            sources.add(joined)
    if len(sources) != 1:
        return None
    url = sources.pop()
    document = _download(client, url, deadline)
    return (document, url) if document is not None else None


def _candidate_quarters(symbol: str, filings: list[dict], nbis_dates: dict[date, date]):
    groups: dict[date, list[dict]] = {}
    for row in filings[:250]:
        if row.get("form") != "6-K" or _stamp(row.get("accepted_at")) is None:
            continue
        if symbol == "GFS":
            end = _day(row.get("report_date"))
            if end is None or end.month % 3 or end != _quarter_end(end.year, end.month // 3):
                continue
        else:
            filed = _day(row.get("filed"))
            end = (nbis_dates.get(filed) or nbis_dates.get(filed - timedelta(days=1))) if filed else None
            if end is None or end < _FIRST_NEBIUS_QUARTER:
                continue
        groups.setdefault(end, []).append(row)
    return [(end, sorted(rows, key=lambda row: row["accepted_at"])[:2])
            for end, rows in sorted(groups.items(), reverse=True)[:_ROWS + 4]]


def _pull(symbol: str, source: dict, deadline: float) -> edgar._Observation:
    cik, _, _ = _ISSUERS[symbol]
    if source.get("cik") != cik or not source.get("filings"):
        return edgar._Observation(reason="provider_pending" if source.get("reason") == "provider_pending" else "source_unavailable")
    rows = []
    with httpx.Client(follow_redirects=False) as client:
        archive = _download(client, _NEBIUS_FINANCIALS, deadline) if symbol == "NBIS" else None
        for period, candidates in _candidate_quarters(symbol, source["filings"], _nbis_public_dates(archive)):
            for filing in candidates:
                accepted = _stamp(filing.get("accepted_at"))
                exhibit = _exhibit(client, filing, cik, deadline)
                if accepted and exhibit and (item := _release(symbol, exhibit[0], period, accepted, exhibit[1])) is not None:
                    rows.append(item)
                    break
            if time.monotonic() >= deadline:
                break
    if not rows:
        return edgar._Observation(reason="source_unavailable")
    if source.get("source_quality") == "stale":
        return edgar._Observation({"items": rows, "source_fetched_at": source.get("source_fetched_at")}, "stale_source")
    return edgar._Observation({"items": rows})


# Verified holdover is used only when the same issuer's live feed is unavailable.
# Evidence links point to the original, furnished SEC exhibit.
_SNAPSHOT_CHECKED_AT = "2026-12-06T05:07:29.892579+00:00"
_SNAPSHOTS = {
    "GFS": (
        ("2026-09-30", "2026-11-04T12:09:30+00:00", "/Archives/edgar/data/1709048/000170904826000259/globalfoundries3q2026earni.htm",
         (1_899_000_000, -270_000_000, -0.49, 571_000_000, 30.1, 341_000_000)),
        ("2026-06-30", "2026-08-05T11:07:34+00:00", "/Archives/edgar/data/1709048/000170904826000218/globalfoundries2q2026earni.htm",
         (1_786_000_000, 167_000_000, 0.3, 505_000_000, 28.3, 405_000_000)),
        ("2026-03-31", "2026-05-05T11:06:56+00:00", "/Archives/edgar/data/1709048/000170904826000111/globalfoundries1q2026earni.htm",
         (1_634_000_000, 104_000_000, 0.18, 451_000_000, 27.6, 542_000_000)),
        ("2025-12-31", "2026-02-11T12:09:42+00:00", "/Archives/edgar/data/1709048/000170904826000012/globalfoundries4q2025earni.htm",
         (1_830_000_000, 200_000_000, 0.36, 508_000_000, 27.8, 374_000_000)),
        ("2025-09-30", "2025-11-12T12:07:56+00:00", "/Archives/edgar/data/1709048/000170904825000069/globalfoundries3q2025earni.htm",
         (1_688_000_000, 249_000_000, 0.44, 419_000_000, 24.8, 595_000_000)),
        ("2025-06-30", "2025-08-05T11:36:17+00:00", "/Archives/edgar/data/1709048/000170904825000054/globalfoundries2q2025earni.htm",
         (1_688_000_000, 228_000_000, 0.41, 408_000_000, 24.2, 431_000_000)),
        ("2025-03-31", "2025-05-06T11:10:35+00:00", "/Archives/edgar/data/1709048/000170904825000040/globalfoundries1q2025earni.htm",
         (1_585_000_000, 211_000_000, 0.38, 355_000_000, 22.4, 331_000_000)),
        ("2024-12-31", "2025-02-11T12:06:57+00:00", "/Archives/edgar/data/1709048/000170904825000017/globalfoundries4q2024earni.htm",
         (1_830_000_000, -729_000_000, -1.32, 449_000_000, 24.5, 457_000_000)),
        ("2024-09-30", "2024-11-05T12:12:54+00:00", "/Archives/edgar/data/1709048/000170904824000061/globalfoundries3q2024earni.htm",
         (1_739_000_000, 178_000_000, 0.32, 414_000_000, 23.8, 375_000_000)),
        ("2024-06-30", "2024-08-06T11:05:02+00:00", "/Archives/edgar/data/1709048/000162828024034957/globalfoundries2q24earning.htm",
         (1_632_000_000, 155_000_000, 0.28, 395_000_000, 24.2, None)),
        ("2024-03-31", "2024-05-07T11:19:11+00:00", "/Archives/edgar/data/1709048/000170904824000020/globalfoundries1q24earning.htm",
         (1_549_000_000, 134_000_000, 0.24, 393_000_000, 25.4, None)),
        ("2023-12-31", "2024-02-13T11:43:52+00:00", "/Archives/edgar/data/1709048/000170904824000006/globalfoundries4q23earning.htm",
         (1_854_000_000, 278_000_000, 0.5, 525_000_000, 28.3, None)),
    ),
    "NBIS": (
        ("2026-09-30", "2026-11-12T14:22:11+00:00", "/Archives/edgar/data/1513845/000110465926126008/tm2629571d1_ex99-1.htm",
         (980_800_000, -37_500_000, -0.13, None, None, -273_000_000)),
        ("2026-06-30", "2026-08-12T13:15:23+00:00", "/Archives/edgar/data/1513845/000110465926094568/tm2622968d1_ex99-1.htm",
         (582_300_000, -190_400_000, -0.68, None, None, 2_246_100_000)),
        ("2026-03-31", "2026-05-13T13:37:16+00:00", "/Archives/edgar/data/1513845/000110465926059872/tm2614392d1_ex99-1.htm",
         (399_000_000, 621_200_000, 2.11, None, None, 2_258_000_000)),
        ("2025-12-31", "2026-02-12T13:58:23+00:00", "/Archives/edgar/data/1513845/000110465926013946/tm266173d1_ex99-1.htm",
         (227_700_000, None, None, None, None, None)),
        ("2025-09-30", "2025-11-12T13:01:59+00:00", "/Archives/edgar/data/1513845/000110465925109806/tm2530882d1_ex99-1.htm",
         (146_100_000, None, None, None, None, None)),
        ("2025-06-30", "2025-08-07T13:20:01+00:00", "/Archives/edgar/data/1513845/000110465925075028/tm2522866d1_ex99-1.htm",
         (105_100_000, None, None, None, None, None)),
        ("2025-03-31", "2025-05-20T20:01:38+00:00", "/Archives/edgar/data/1513845/000110465925050975/tm2515580d1_ex99-1.htm",
         (55_300_000, None, None, None, None, None)),
        ("2024-12-31", "2025-02-20T13:57:23+00:00", "/Archives/edgar/data/1513845/000110465925015480/tm257185d1_ex99-1.htm",
         (37_900_000, None, None, None, None, None)),
        ("2024-09-30", "2024-10-31T12:29:56+00:00", "/Archives/edgar/data/1513845/000110465924112875/tm2427209d1_ex99-1.htm",
         (43_300_000, None, None, None, None, None)),
    ),
}


def _snapshot(symbol: str, cutoff: datetime) -> list[dict]:
    if datetime.fromisoformat(_SNAPSHOT_CHECKED_AT) > datetime.now(timezone.utc):
        return []
    _, basis, name = _ISSUERS[symbol]
    items = []
    for end, accepted, source_path, values in _SNAPSHOTS[symbol]:
        period = date.fromisoformat(end)
        stamp = datetime.fromisoformat(accepted)
        if stamp <= cutoff:
            items.append({"symbol": symbol, "fiscal_year": period.year, "fiscal_quarter": period.month // 3,
                          "period_start": date(period.year, period.month - 2, 1).isoformat(), "period_end": end,
                          "currency": "USD", "accounting_basis": basis, "published_date": stamp.date().isoformat(),
                          "published_at": None, "known_by": accepted, "source_url": _EDGAR + source_path,
                          "source_label": f"{name} · SEC Form 6-K exhibit", "source_kind": "issuer_release",
                          "metrics": dict(zip(_METRICS, values, strict=True))})
    return items


def get_additional_issuer_results(symbol: str, *, as_of: datetime, db_manager=None, filing_source: dict | None = None) -> dict:
    """Read exact-issuer results with truthful quarterly cutoffs and source dates."""
    code = alpaca_volume_symbol(symbol)
    result = {"symbol": code or symbol, "status": "unavailable", "reason": "not_supported", "source_quality": None,
              "source_fetched_at": None, "items": []}
    if code not in _ISSUERS or not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        return result
    now = datetime.now(timezone.utc)
    cutoff = min(now, as_of)
    def get_source() -> dict:
        return filing_source if filing_source is not None else edgar.get_filing_source(code, db_manager=db_manager)

    if code == "ANT":
        if cutoff < _ANT_PROSPECTUS_ACCEPTED:
            return {**result, "reason": "no_verified_quarters"}
        source = get_source()
        cik, basis, _ = _ISSUERS[code]
        if source.get("reason") == "issuer_mismatch" or source.get("cik") not in {None, cik}:
            return {**result, "reason": "issuer_mismatch"}
        fresh = source.get("cik") == cik and source.get("source_quality") == "fresh"
        accepted = _ANT_PROSPECTUS_ACCEPTED.isoformat()
        # The prospectus explicitly states the three-month revenue at this
        # precision. Its financial tables report EPS for longer periods.
        quarter = {"symbol": code, "cik": cik, "fiscal_year": 2026, "fiscal_quarter": 3,
                   "period_start": "2026-07-01", "period_end": "2026-09-30", "currency": "USD",
                   "accounting_basis": basis, "published_date": "2026-11-19", "published_at": None,
                   "accepted_at": accepted, "known_by": accepted, "accession": _ANT_PROSPECTUS_ACCESSION,
                   "form": "424B4", "source_kind": "sec_filing", "source_url": _ANT_PROSPECTUS,
                   "source_label": "Anthropic prospectus (Form 424B4) · $17.0 billion as published",
                   "metrics": {"revenue": 17_000_000_000}}
        return {**result, "status": "partial", "reason": "limited_quarter_coverage" if fresh else "stale_source",
                "source_quality": "fresh" if fresh else "stale", "issuer_url": _ANT_PROSPECTUS,
                "source_fetched_at": (source.get("source_fetched_at") if fresh else None) or _ANT_VERIFIED_AT,
                "items": [quarter]}
    path = edgar._cache_path(db_manager)
    def refresh() -> edgar._Observation:
        source = get_source()
        return _pull(code, source, time.monotonic() + _BUDGET)

    cache = edgar._cached(path, f"additional-issuer-results:v2:{code}", _CACHE_TTL, refresh)
    items = [row for row in (cache.data or {}).get("items", ())
             if (known := _stamp(row.get("known_by"))) is not None and known <= cutoff]
    stale = cache.reason == "stale_source"
    observed = datetime.fromtimestamp(cache.observed_at, timezone.utc).isoformat() if cache.observed_at is not None else None
    if stale and (previous := _stamp((cache.data or {}).get("source_fetched_at"))) is not None:
        observed = previous.isoformat()
    if cache.data is None:
        items = _snapshot(code, cutoff)
        stale = bool(items)
        observed = _SNAPSHOT_CHECKED_AT if items else None
    else:
        original = {row["period_end"]: row for row in _snapshot(code, cutoff)}
        original.update({row["period_end"]: row for row in items})
        items = list(original.values())
    if not items:
        return {**result, "reason": "source_pending" if cache.reason == "provider_pending" else "no_verified_quarters"
                if cache.data or _snapshot(code, now) else "source_unavailable"}
    items.sort(key=lambda row: row["period_end"], reverse=True)
    latest_index = _quarter_index(items[0]["fiscal_year"], items[0]["fiscal_quarter"])
    items = [row for row in items if 0 <= latest_index - _quarter_index(row["fiscal_year"], row["fiscal_quarter"]) < _ROWS][:_ROWS]
    reason = "stale_source" if stale else "limited_quarter_coverage" if len(items) < _ROWS else None
    return {**result, "status": "partial" if reason else "available", "reason": reason,
            "source_quality": "stale" if stale else "fresh", "source_fetched_at": observed, "items": items}
