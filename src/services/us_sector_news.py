"""Attach original publisher coverage to a verified U.S. sector close."""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from threading import Condition, Event, Lock, Thread
from time import monotonic
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests
from lxml import etree, html
from requests.utils import get_environ_proxies
from sqlalchemy import select

from src.core.trading_calendar import get_next_trading_date, get_trading_session_close, get_trading_session_open
from src.services.intelligence_service import IntelligenceService, IntelligenceServiceError
from src.services.news_article_metadata import _page_article, _schema_articles
from src.services.report_news_evidence import normalize_report_news_url, public_report_news_url
from src.services.us_sector_snapshot import _SECTORS, _SSGA_URL, _close_price, _completed_window
from src.storage import DatabaseManager, IntelligenceItem, IntelligenceSource

logger = logging.getLogger(__name__)
_EASTERN = ZoneInfo("America/New_York")
_PUBLIC_FEEDS = {
    "https://www.ft.com/us-equities?format=rss": ("Financial Times", "ft.com"),
    "https://www.ft.com/markets?format=rss": ("Financial Times", "ft.com"),
    "https://www.investors.com/feed/": ("Investor's Business Daily", "investors.com"),
    "https://www.benzinga.com/feed": ("Benzinga", "benzinga.com"),
    "https://feeds.content.dowjones.io/public/rss/mw_topstories": ("MarketWatch", "marketwatch.com"),
    "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258": ("CNBC", "cnbc.com"),
    "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839069": ("CNBC", "cnbc.com"),
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=XLK,XLC,XLY,XLP&region=US&lang=en-US": ("Yahoo Finance", "finance.yahoo.com"),
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=XLF,XLV,XLI,XLE&region=US&lang=en-US": ("Yahoo Finance", "finance.yahoo.com"),
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=XLB,XLRE,XLU,SPY&region=US&lang=en-US": ("Yahoo Finance", "finance.yahoo.com"),
}
_AP_HUB = "https://apnews.com/hub/financial-markets"
_AP_MARKET_ARTICLE = re.compile(r"^/article/(?:stocks?-markets?|wall-street)[\w-]*-[0-9a-f]{32}$")
_SAVED_FEEDS = {
    **_PUBLIC_FEEDS,
    "https://feeds.a.dj.com/rss/RSSMarketsMain.xml": ("The Wall Street Journal", "wsj.com"),
}
_VERIFIED_PUBLISHERS = {
    "reuters.com": "Reuters", "apnews.com": "Associated Press", "cnbc.com": "CNBC",
    "marketwatch.com": "MarketWatch", "ft.com": "Financial Times", "wsj.com": "The Wall Street Journal",
    "barrons.com": "Barron's", "bloomberg.com": "Bloomberg", "investors.com": "Investor's Business Daily",
    "benzinga.com": "Benzinga", "finance.yahoo.com": "Yahoo Finance",
}
_GROUP_NOUN = r"(?:stocks|shares|equities|names|sector(?: index)?|index|group|select sector(?: spdr(?: etf| fund)?)?|select)"
# (direct_terms, subject_only_terms, related_subgroup_terms)
_SECTOR_TERMS = {
    "communication_services": (
        rf"XLC|communication services(?: {_GROUP_NOUN})?",
        "",
        "telecom(?:s|munications)? (?:stocks|shares|sector)",
    ),
    "consumer_discretionary": (
        rf"XLY|consumer discretionary(?: {_GROUP_NOUN})?",
        "",
        "retail(?:er)?s? (?:stocks|shares|sector)|automaker stocks",
    ),
    "consumer_staples": (
        rf"XLP|consumer staples(?: {_GROUP_NOUN})?",
        "",
        "(?:food|beverage|household products) stocks",
    ),
    "energy": (
        rf"XLE|(?:NYSE )?energy {_GROUP_NOUN}",
        r"(?:S&P 500(?:'s|’s)\s+)energy",
        "oil(?: and gas)? (?:stocks|shares|producers)|crude oil (?:price|prices|futures)",
    ),
    "financials": (
        rf"XLF|(?:NYSE )?financials? {_GROUP_NOUN}",
        "financials",
        "(?:bank|banking|insurance) (?:stocks|shares|sector)",
    ),
    "health_care": (
        rf"XLV|(?:NYSE )?health ?care {_GROUP_NOUN}",
        "health ?care",
        "(?:biotech|pharma|drugmaker) (?:stocks|shares|sector)",
    ),
    "industrials": (
        rf"XLI|industrials? {_GROUP_NOUN}",
        "industrials",
        "(?:defense|aerospace|transportation) (?:stocks|shares|sector)",
    ),
    "information_technology": (
        rf"XLK|information technology(?: {_GROUP_NOUN})?|(?:technology|tech) {_GROUP_NOUN}",
        "technology|techs",
        "Big Tech|(?:chip|chipmaker|semiconductor|software|AI|artificial intelligence) (?:stocks|shares|sector)"
        "|tech sell[- ]off|stocks tied to the artificial intelligence industry|AI[- ]focused technology companies",
    ),
    "materials": (
        rf"XLB|materials {_GROUP_NOUN}",
        r"(?:S&P 500(?:'s|’s)\s+)materials",
        "(?:metal|mining|steel|chemical) (?:stocks|shares|sector)",
    ),
    "real_estate": (
        rf"XLRE|real estate {_GROUP_NOUN}",
        "real estate",
        "REITs|(?:property|real estate investment trust) (?:stocks|shares|sector)",
    ),
    "utilities": (
        rf"XLU|utilit(?:y|ies) {_GROUP_NOUN}",
        "utilities",
        "(?:electric|power|water) utilit(?:y|ies)",
    ),
}


def _subject_pattern(terms: str, subject_only: str) -> str:
    return f"{terms}|{subject_only}" if subject_only else terms


_SECTOR_CONTEXT = {
    sector: re.compile(rf"\b(?:{terms}|{related})\b", re.IGNORECASE)
    for sector, (terms, _, related) in _SECTOR_TERMS.items()
}
_SECTOR_DIRECT = {
    sector: re.compile(rf"\b(?:{_subject_pattern(terms, subject_only)})\b", re.IGNORECASE)
    for sector, (terms, subject_only, _) in _SECTOR_TERMS.items()
}
_UP = (
    r"(?:rise|rises|rose|gain|gains|gained|rally|rallies|rallied|climb|climbs|climbed|jump|jumps|jumped|"
    r"surge|surges|surged|advance|advances|advanced|rebound|rebounds|rebounded|recover|recovers|recovered|"
    r"outperform|outperforms|outperformed|soar|soars|soared|spike|spikes|spiked|"
    r"edge(?:s|d)? (?:up|higher)|tick(?:s|ed)? (?:up|higher)|mov(?:e|es|ed) higher|trad(?:e|es|ed) higher|"
    r"(?:were|was|finished|closed|ended) (?:up|higher|in the green)|"
    r"led (?:the )?(?:S&P 500(?:'s|’s)? |market |sector )?(?:gains|advance|rally|rebound|higher))"
)
_DOWN = (
    r"(?:fall|falls|fell|drop|drops|dropped|slip|slips|slipped|slide|slides|slid|sink|sinks|sank|"
    r"decline|declines|declined|plunge|plunges|plunged|tumble|tumbles|tumbled|slump|slumps|slumped|"
    r"retreat|retreats|retreated|pull(?:s|ed)? back|sell(?:s)? off|sold off|"
    r"underperform|underperforms|underperformed|lag|lags|lagged|weaken|weakens|weakened|"
    r"edge(?:s|d)? (?:down|lower)|dip(?:s|ped)?|shed(?:s)?|los(?:e|es|t) ground|"
    r"(?:were|was|finished|closed|ended) (?:down|lower|softer|in the red)|"
    r"led (?:the )?(?:S&P 500(?:'s|’s)? |market |sector )?(?:declines|losses|sell[- ]off|drop))"
)
_HEADLINE_UP = rf"(?:{_UP}|higher)"
_HEADLINE_DOWN = rf"(?:{_DOWN}|lower|softer)"
_PASSIVE_CAUSE = (
    r"(?:driven by |buoyed by |lifted by |boosted by |bolstered by |supported by |helped by "
    r"|fueled by |powered by |spurred by |sparked by |triggered by "
    r"|weighed (?:down |on )?by |pressured by |dragged (?:down |lower )?by |pulled (?:down |lower )?by "
    r"|hurt by |hit by |dented by |undercut by |rattled by )"
)
_CATALYST_KEYWORDS = (
    r"earnings|results|guidance|rates?|yields?|inflation|data|reports?|demand|supply|tariffs?|policy|"
    r"forecast|prices?|oil|crude|gas|commodit(?:y|ies)|gold|copper|metals?|chips?|semiconductors?|AI|"
    r"Fed|Federal Reserve|jobs|payrolls?|CPI|PPI|GDP|sales|revenue|outlook|profits?|margins?|"
    r"deals?|mergers?|acquisitions?|buybacks?|dividends?|sanctions?|regulations?|approvals?|trials?|"
    r"orders?|shipments?|inventories|stockpiles"
)
_CATALYST = (
    rf"(?:because (?:of )?|due to |{_PASSIVE_CAUSE}|as a result of "
    r"|in (?:direct )?response to |as (?:investors|traders|markets) react(?:ed)? to "
    r"|on (?!\d|(?:Monday|Tuesday|Wednesday|Thursday|Friday|Wall Street)\b)"
    rf"(?=[^.!?]*\b(?:{_CATALYST_KEYWORDS})\b))"
)
_SESSION_QUALIFIER = (
    r"(?:\s+(?:today|(?:late\s+)?(?:Monday|Tuesday|Wednesday|Thursday|Friday)(?:\s+(?:morning|afternoon))?"
    r"|in\s+(?:early|midday|afternoon|late)\s+trading|at\s+the\s+close))?"
)
_MARKET_SUBJECT_PREFIX = r"(?:(?:U\.?S\.?|the)\s+)*(?:S&P 500(?:'s|’s)\s+)?"
_SUBJECT_BOUNDARY = r"(?:^|[,;:—]\s+(?:(?:and|but|while)\s+)?)"
_ATTRIBUTION = {
    sector: {
        direction: re.compile(
            rf"{_SUBJECT_BOUNDARY}{_MARKET_SUBJECT_PREFIX}(?:{_subject_pattern(terms, subject_only)})(?:\s+ETF)?\s+{move}\b"
            rf"(?:\s+(?:by\s+)?\d+(?:\.\d+)?(?:%|\s+percent))?{_SESSION_QUALIFIER}"
            rf"(?:,\s+{_PASSIVE_CAUSE}|\s+{_CATALYST})\S",
            re.IGNORECASE,
        )
        for direction, move in ((1, _HEADLINE_UP), (-1, _HEADLINE_DOWN))
    }
    for sector, (terms, subject_only, _) in _SECTOR_TERMS.items()
}
_CAUSE_UP = (
    r"(?:lift(?:s|ed)?|boost(?:s|ed)?|buoy(?:s|ed)?|bolster(?:s|ed)?|fuel(?:s|ed)?|power(?:s|ed)?|"
    r"propel(?:s|led)?|support(?:s|ed)?|help(?:s|ed)?|spur(?:s|red)?)"
)
_CAUSE_DOWN = (
    r"(?:weigh(?:s|ed)? (?:down|on)|drag(?:s|ged)?(?: down| lower)?|pull(?:s|ed)? (?:down|lower)|"
    r"pressure(?:s|d)?|hurt(?:s)?|hit(?:s)?|dent(?:s|ed)?|undercut(?:s)?|rattle(?:s|d)?|sink(?:s)?|sank)"
)
_CAUSE_PUSH = r"(?:push(?:es|ed)?|send(?:s)?|sent|dr(?:ive|ives|ove))"
_CAUSE_FIRST_ATTRIBUTION = {
    sector: {
        1: re.compile(
            rf"{_SUBJECT_BOUNDARY}(?P<cause>[^,;:!?.—]{{3,90}}?)\s+"
            rf"(?:{_CAUSE_UP}\s+{_MARKET_SUBJECT_PREFIX}(?:{_subject_pattern(terms, subject_only)})(?:\s+ETF)?\b"
            rf"|{_CAUSE_PUSH}\s+{_MARKET_SUBJECT_PREFIX}(?:{_subject_pattern(terms, subject_only)})(?:\s+ETF)?\s+(?:higher|up)\b)",
            re.IGNORECASE,
        ),
        -1: re.compile(
            rf"{_SUBJECT_BOUNDARY}(?P<cause>[^,;:!?.—]{{3,90}}?)\s+"
            rf"(?:{_CAUSE_DOWN}\s+{_MARKET_SUBJECT_PREFIX}(?:{_subject_pattern(terms, subject_only)})(?:\s+ETF)?\b"
            rf"|{_CAUSE_PUSH}\s+{_MARKET_SUBJECT_PREFIX}(?:{_subject_pattern(terms, subject_only)})(?:\s+ETF)?\s+(?:lower|down)\b)",
            re.IGNORECASE,
        ),
    }
    for sector, (terms, subject_only, _) in _SECTOR_TERMS.items()
}
_CAUSE_EXCLUDED_SUBJECT = re.compile(
    r"^(?:(?:it|they|this|that|these|those|which|who|what)\b"
    r"|(?:(?:U\.?S\.?|the)\s+)?(?:stocks?|shares?|equities|wall street|the market|indexes?|indices|s&p 500|nasdaq|dow)\b)",
    re.IGNORECASE,
)
_SPECULATION = re.compile(r"\b(?:may|might|could|would|rumou?rs?|speculation|expected to|likely to|projected to)\b", re.IGNORECASE)
_SESSION_MOVEMENT = {
    sector: re.compile(
        rf"{_SUBJECT_BOUNDARY}{_MARKET_SUBJECT_PREFIX}(?:{_subject_pattern(terms, subject_only)})(?:\s+ETF)?\s+"
        rf"(?:{_HEADLINE_UP}|{_HEADLINE_DOWN})\b",
        re.IGNORECASE,
    )
    for sector, (terms, subject_only, _) in _SECTOR_TERMS.items()
}
_EXTENDED_SESSION = re.compile(
    r"\b(?:after[- ]hours|extended trading|pre[- ]?market|pre[- ]bell|stock futures|equity futures|next session|tomorrow)\b",
    re.IGNORECASE,
)
_OTHER_SESSION = re.compile(r"\b(?:yesterday|last (?:week|session)|prior session)\b", re.IGNORECASE)
_RELATED_MOVE = re.compile(rf"\b(?:{_UP}|{_DOWN}|drops?|losses|sell[- ]off)\b", re.IGNORECASE)

_CACHE_INTERVAL = 30 * 60
_FAILURE_RETRY_INTERVAL = 120
_FEED_TIMEOUT = 4.0
_FEED_MAX_BYTES = 600 * 1024
_AP_RECAP_LIMIT = 2
_NATIVE_PENDING_SECONDS = 70
_NATIVE_RETRY_COOLDOWN = 45 * 60
_MAX_NATIVE_ATTEMPTS = 2
_CODEX_LIMIT = 4
_cache_lock = Lock()
_native_complete = Condition(_cache_lock)
_refresh_done = Event()
_refresh_done.set()
_last_started: float | None = None
_feeds_available = False
_native_checks: dict[str, float] = {}
_native_active: set[str] = set()


@dataclass(frozen=True)
class _Article:
    title: str
    url: str
    publisher: str
    published_at: datetime
    summary: str
    updated_at: datetime | None = None


_feed_articles: tuple[_Article, ...] = ()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _clean(value: object, limit: int) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", unescape(value)).split())[:limit] if isinstance(value, str) else ""


def _original_article(title, link, stamp, summary, publisher: str, domain: str) -> _Article | None:
    url = public_report_news_url(link)
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    title = _clean(title, 240)
    if (
        not title or not isinstance(stamp, datetime) or stamp.utcoffset() is None
        or host not in {domain, f"www.{domain}"} or parsed.scheme != "https" or parsed.path in {"", "/"}
    ):
        return None
    return _Article(title, url, publisher, stamp, _clean(summary, 2200))


def _parse_publisher_rss(content: bytes, publisher: str, domain: str) -> tuple[_Article, ...]:
    root = etree.fromstring(content, parser=etree.XMLParser(no_network=True, resolve_entities=False))
    if root.tag != "rss" or root.find("channel") is None:
        raise ValueError("Expected publisher RSS")
    articles = []
    for item in root.findall("./channel/item")[:50]:
        try:
            stamp = parsedate_to_datetime(item.findtext("pubDate") or "")
        except (ValueError, TypeError):
            continue
        article = _original_article(item.findtext("title"), item.findtext("link"), stamp, item.findtext("description"), publisher, domain)
        if article:
            articles.append(article)
    return tuple(articles)


def _read_publisher_page(url: str, *, accept: str, max_bytes: int) -> bytes:
    deadline = monotonic() + 2 * _FEED_TIMEOUT
    with requests.Session() as session:
        session.trust_env = False
        with IntelligenceService._get_with_validated_dns(
            url, session=session, timeout=_FEED_TIMEOUT, stream=True, allow_redirects=False,
            headers={"User-Agent": "daily-stock-analysis-intel/1.0", "Accept": accept},
            proxies=get_environ_proxies(url),
        ) as response:
            if response.status_code != 200:
                raise ValueError("Publisher RSS request failed")
            content = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                content.extend(chunk)
                if len(content) > max_bytes or monotonic() >= deadline:
                    raise ValueError("Publisher RSS budget exceeded")
    return bytes(content)


def _fetch_publisher_feed(url: str, publisher: str, domain: str) -> tuple[_Article, ...]:
    content = _read_publisher_page(url, accept="application/rss+xml, application/xml, text/xml", max_bytes=_FEED_MAX_BYTES)
    return _parse_publisher_rss(content, publisher, domain)


def _ap_market_article_links(content: bytes) -> tuple[str, ...]:
    document = html.fromstring(content)
    links = {}
    for value in document.xpath("//a/@href"):
        href = public_report_news_url(urljoin(_AP_HUB, value))
        parsed = urlsplit(href)
        if parsed.scheme == "https" and parsed.hostname == "apnews.com" and _AP_MARKET_ARTICLE.fullmatch(parsed.path):
            links[f"https://apnews.com{parsed.path}"] = None
            if len(links) == _AP_RECAP_LIMIT:
                break
    return tuple(links)


def _parse_ap_market_article(content: bytes, url: str) -> _Article | None:
    document = html.fromstring(content)
    nodes = []
    for script in document.xpath('//script[@type="application/ld+json"]')[:20]:
        try:
            nodes.extend(_schema_articles(json.loads(script.text or "")))
        except (ValueError, RecursionError):
            continue
    article = _page_article(nodes, url)
    try:
        stamp = datetime.fromisoformat(article.get("datePublished") or "")
        updated = datetime.fromisoformat(article.get("dateModified") or article.get("datePublished") or "")
    except (TypeError, ValueError):
        return None
    if stamp.utcoffset() is None or updated.utcoffset() is None or updated < stamp:
        return None
    paragraphs = document.xpath('//*[contains(concat(" ", normalize-space(@class), " "), " RichTextStoryBody ")]//p')
    text = " ".join(_clean(node.text_content(), 450) for node in paragraphs[:15])
    base = _original_article(article.get("headline"), url, stamp, text or article.get("description"), "Associated Press", "apnews.com")
    return _Article(base.title, base.url, base.publisher, base.published_at, base.summary, updated) if base else None


def _fetch_ap_market_recaps() -> tuple[_Article, ...]:
    hub = _read_publisher_page(_AP_HUB, accept="text/html", max_bytes=1600 * 1024)

    def read(link):
        try:
            return _parse_ap_market_article(_read_publisher_page(link, accept="text/html", max_bytes=1600 * 1024), link)
        except (ValueError, OSError, etree.LxmlError, requests.RequestException, IntelligenceServiceError) as exc:
            logger.info("U.S. market recap unavailable from Associated Press (%s)", type(exc).__name__)
            return None

    with ThreadPoolExecutor(max_workers=_AP_RECAP_LIMIT) as pool:
        return tuple(article for article in pool.map(read, _ap_market_article_links(hub)) if article)


def _save_public_feed_articles(articles: tuple[_Article, ...]) -> None:
    try:
        path = _native_cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            (
                json.dumps(normalize_report_news_url(a.url)), a.url, a.title, a.publisher,
                a.published_at.isoformat(), a.summary,
                a.updated_at.isoformat() if a.updated_at else None,
            )
            for a in articles[:200]
        ]
        with closing(sqlite3.connect(path, timeout=1.0)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS public_feed_articles ("
                "url_key TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL, "
                "publisher TEXT NOT NULL, published_at TEXT NOT NULL, summary TEXT NOT NULL, "
                "updated_at TEXT)"
            )
            db.execute("DELETE FROM public_feed_articles")
            if rows:
                db.executemany(
                    "INSERT OR REPLACE INTO public_feed_articles "
                    "(url_key, url, title, publisher, published_at, summary, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.debug("U.S. sector public feed cache write unavailable (%s)", type(exc).__name__)


def _load_persisted_public_feeds() -> tuple[_Article, ...]:
    try:
        path = _native_cache_path().resolve()
        if not path.is_file():
            return ()
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.05)) as db:
            rows = db.execute(
                "SELECT url, title, publisher, published_at, summary, updated_at "
                "FROM public_feed_articles ORDER BY published_at DESC LIMIT 200"
            ).fetchall()
    except (OSError, ValueError, sqlite3.Error):
        return ()
    cutoff = _utc_now() - timedelta(days=8)
    loaded = []
    for url, title, publisher, published_raw, summary, updated_raw in rows:
        try:
            published_at = datetime.fromisoformat(published_raw)
            updated_at = datetime.fromisoformat(updated_raw) if updated_raw else None
        except (TypeError, ValueError):
            continue
        if published_at.utcoffset() is None or published_at < cutoff:
            continue
        if updated_at is not None and (updated_at.utcoffset() is None or updated_at < published_at):
            updated_at = None
        if public_report_news_url(url) and title and publisher:
            loaded.append(_Article(title, url, publisher, published_at, summary or "", updated_at))
    return tuple(loaded)


def cached_public_feed_sources() -> list[dict]:
    """Return verified publisher RSS metadata for cross-corroborating search URLs."""
    with _cache_lock:
        in_memory = _feed_articles
    persisted = _load_persisted_public_feeds() if not in_memory else ()
    articles = in_memory or persisted
    return [
        {
            "url": article.url,
            "title": article.title,
            "publisher": article.publisher,
            "summary": article.summary,
            "published_at": article.published_at.isoformat(),
            **({"updated_at": article.updated_at.isoformat()} if article.updated_at else {}),
        }
        for article in articles
    ]


def _refresh_public_feeds() -> None:
    global _feed_articles, _feeds_available
    articles = []
    succeeded = False
    to_persist: tuple[_Article, ...] = ()
    try:
        with ThreadPoolExecutor(max_workers=len(_PUBLIC_FEEDS) + 1) as pool:
            jobs = [(publisher, pool.submit(_fetch_publisher_feed, url, publisher, domain))
                    for url, (publisher, domain) in _PUBLIC_FEEDS.items()]
            jobs.append(("Associated Press", pool.submit(_fetch_ap_market_recaps)))
            for publisher, future in jobs:
                try:
                    rows = future.result()
                    articles.extend(rows)
                    succeeded = succeeded or bool(rows) or publisher != "Associated Press"
                except (ValueError, OSError, etree.LxmlError, requests.RequestException, IntelligenceServiceError) as exc:
                    logger.info("U.S. sector coverage unavailable for %s (%s)", publisher, type(exc).__name__)
    finally:
        with _cache_lock:
            if succeeded:
                # Keep recent articles that rolled off a publisher's small RSS page.
                cutoff = _utc_now() - timedelta(days=8)
                unique = {normalize_report_news_url(article.url): article for article in (*_feed_articles, *articles)
                          if article.published_at >= cutoff}
                _feed_articles = tuple(sorted(unique.values(), key=lambda item: item.published_at, reverse=True)[:200])
                to_persist = _feed_articles
            _feeds_available = succeeded
            _refresh_done.set()
        if to_persist:
            _save_public_feed_articles(to_persist)


def schedule_us_sector_news_refresh(snapshot: dict | None = None) -> None:
    """Coalesce free feed refreshes and optionally schedule one native session lookup."""
    global _last_started
    day = snapshot.get("as_of_date") if snapshot and snapshot.get("market") == "us" else None
    eligible = day and isinstance(day, str) and _native_sector_query(snapshot, day)
    with _cache_lock:
        started = monotonic()
        feed_interval = _CACHE_INTERVAL if _feeds_available else _FAILURE_RETRY_INTERVAL
        if _refresh_done.is_set() and (_last_started is None or started - _last_started >= feed_interval):
            _last_started = started
            _refresh_done.clear()
            try:
                Thread(target=_refresh_public_feeds, name="us-sector-rss", daemon=True).start()
            except RuntimeError:
                _refresh_done.set()
        if eligible and day not in _native_active:
            if day in _native_checks and started - _native_checks[day] < _CACHE_INTERVAL:
                return
            _native_checks.clear()
            _native_checks[day] = started
            _native_active.add(day)
            try:
                Thread(target=_refresh_native_coverage, args=(snapshot, day), name="us-sector-codex", daemon=True).start()
            except RuntimeError:
                _native_active.discard(day)


def prefetch_us_sector_news(wait_seconds: float = 4.0) -> None:
    """Allow a scheduled report a short wait; the homepage only schedules refresh."""
    schedule_us_sector_news_refresh()
    _refresh_done.wait(timeout=max(0.0, min(wait_seconds, 4.0)))


def wait_for_us_sector_news(snapshot: dict, wait_seconds: float) -> None:
    """Give a scheduled report a bounded chance to include the already-running work."""
    delay = max(0.0, min(wait_seconds, 40.0))
    deadline = monotonic() + delay
    _refresh_done.wait(timeout=delay)
    day = snapshot.get("as_of_date")
    with _native_complete:
        _native_complete.wait_for(lambda: day not in _native_active, timeout=max(0.0, deadline - monotonic()))
    # The durable receipt can belong to another worker process.
    while isinstance(day, str) and monotonic() < deadline and _read_native_day(day)[0] == "pending":
        with _native_complete:
            _native_complete.wait(timeout=max(0.0, min(0.5, deadline - monotonic())))


def _load_saved_news(db_manager: DatabaseManager | None, since: datetime, through: datetime) -> tuple[_Article, ...]:
    db = db_manager if db_manager is not None else DatabaseManager.get_instance()
    with db.get_session() as session:
        rows = session.execute(
            select(IntelligenceItem.title, IntelligenceItem.url, IntelligenceItem.published_at,
                   IntelligenceItem.summary, IntelligenceSource.url)
            .join(IntelligenceSource, IntelligenceItem.source_id == IntelligenceSource.id)
            .where(IntelligenceSource.enabled.is_(True), IntelligenceSource.url.in_(_SAVED_FEEDS),
                   IntelligenceItem.source_type == "rss", IntelligenceItem.market.in_(("us", "global")),
                   IntelligenceItem.published_at > since.astimezone(timezone.utc).replace(tzinfo=None),
                   IntelligenceItem.published_at <= through.astimezone(timezone.utc).replace(tzinfo=None))
            .order_by(IntelligenceItem.published_at.desc()).limit(100)
        ).all()
    articles = []
    for title, url, stamp, summary, feed_url in rows:
        # These fixed publisher RSS feeds use timezone-qualified pubDate. The
        # intelligence store normalizes those source times to naive UTC.
        article = _original_article(title, url, stamp.replace(tzinfo=timezone.utc), summary, *_SAVED_FEEDS[feed_url])
        if article:
            articles.append(article)
    return tuple(articles)


def _cause_first_match(text: str, sector: str, direction: int) -> re.Match | None:
    if _SPECULATION.search(text):
        return None
    for match in _CAUSE_FIRST_ATTRIBUTION[sector][direction].finditer(text):
        cause = match.group("cause").strip()
        if not cause or _CAUSE_EXCLUDED_SUBJECT.search(cause):
            continue
        if any(other_pat.search(cause) for other_sec, other_pat in _SECTOR_DIRECT.items() if other_sec != sector):
            continue
        return match
    return None


def _article_evidence(
    article: _Article, sector: str, change: float, close: datetime, *, open_at: datetime | None = None,
) -> tuple[str, str | None] | None:
    matches = _SECTOR_CONTEXT.get(sector)
    direct = _SECTOR_DIRECT.get(sector)
    if matches is None or direct is None:
        return None
    context = None
    passages = [article.title, *re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", article.summary)]
    edition = article.updated_at or article.published_at
    for index, text in enumerate(passages):
        has_context = bool(matches.search(text))
        has_direct = bool(direct.search(text))
        if not (has_context or has_direct) or (index and re.match(r"^The post .+ appeared first on\b", text, re.IGNORECASE)):
            continue
        excerpt = text[:260] if index else None
        extended_session = _EXTENDED_SESSION.search(article.title) or _EXTENDED_SESSION.search(text)
        if change and has_direct and not extended_session and not _OTHER_SESSION.search(text) and (open_at is None or edition >= open_at):
            direction = 1 if change > 0 else -1
            attributed = _ATTRIBUTION[sector][direction].search(text) or _cause_first_match(text, sector, direction)
            if attributed:
                return "reported_explanation", text[attributed.start():].lstrip(" ,;:—")[:260] if index else None
        # Only closing recaps that describe a sector move can follow the close.
        same_session_move = _SESSION_MOVEMENT[sector].search(text) or (
            article.publisher == "Associated Press" and article.updated_at and has_context and _RELATED_MOVE.search(text)
        )
        if not (has_context or same_session_move):
            continue
        if (context is None or (context[1] is None and excerpt)) and (
            edition <= close or (not extended_session and same_session_move)
        ):
            context = "context", excerpt
    return context


def _verified_market_news(report_news: list[dict] | None) -> tuple[_Article, ...]:
    """Reuse native results after their original publisher metadata was verified."""
    articles = []
    for item in (report_news or [])[:12]:
        if not isinstance(item, dict) or item.get("source_metadata_verified") is not True:
            continue
        url = public_report_news_url(item.get("url"))
        domain = (urlsplit(url).hostname or "").lower().removeprefix("www.")
        publisher = _VERIFIED_PUBLISHERS.get(domain)
        if not publisher:
            continue
        try:
            stamp = datetime.fromisoformat(item.get("published_date") or "")
            raw_update = item.get("updated_at")
            updated = datetime.fromisoformat(raw_update) if raw_update is not None else None
        except (ValueError, TypeError):
            continue
        article = _original_article(item.get("title"), url, stamp, item.get("snippet"), publisher, domain)
        if article and (updated is None or (updated.utcoffset() is not None and updated >= stamp)):
            articles.append(_Article(article.title, article.url, article.publisher, stamp, article.summary, updated))
    return tuple(articles)


def _priced_change(row: dict, session_date: str) -> float | None:
    change = row.get("change_pct")
    if row.get("status") != "available" or row.get("as_of_date") != session_date:
        return None
    if isinstance(change, bool) or not isinstance(change, (int, float)) or not math.isfinite(change):
        return None
    return change


def _native_cache_path() -> Path:
    from src.config import get_config

    db_path = Path(get_config().database_path)
    return db_path.with_name(f"{db_path.name}.us-sector-news.sqlite3")


def _ensure_sector_search_schema(db: sqlite3.Connection) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS sector_search (session_date TEXT PRIMARY KEY, "
        "status TEXT NOT NULL, started_at REAL NOT NULL, articles TEXT NOT NULL, "
        "attempts INTEGER NOT NULL DEFAULT 1)"
    )
    try:
        db.execute("ALTER TABLE sector_search ADD COLUMN attempts INTEGER NOT NULL DEFAULT 1")
    except sqlite3.OperationalError:
        pass


def _read_native_day_row(day: str) -> tuple[str | None, float | None, list[dict], int]:
    try:
        path = _native_cache_path().resolve()
        if not path.is_file():
            return None, None, [], 0
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.05)) as db:
            try:
                row = db.execute(
                    "SELECT status, started_at, articles, attempts FROM sector_search WHERE session_date = ?",
                    (day,),
                ).fetchone()
            except sqlite3.OperationalError:
                legacy = db.execute(
                    "SELECT status, started_at, articles FROM sector_search WHERE session_date = ?",
                    (day,),
                ).fetchone()
                row = (*legacy, 1) if legacy is not None else None
        if row is not None:
            status, started, body, attempts = row
            if status == "pending" and _utc_now().timestamp() - started > _NATIVE_PENDING_SECONDS:
                status = "failed"
            articles = json.loads(body)
            return status, float(started), articles if isinstance(articles, list) else [], int(attempts or 1)
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.debug("U.S. sector native cache read unavailable (%s)", type(exc).__name__)
    return None, None, [], 0


def _read_native_day(day: str) -> tuple[str | None, list[dict]]:
    status, _started, articles, _attempts = _read_native_day_row(day)
    return status, articles


def _native_day_retryable(day: str) -> bool:
    status, started, articles, attempts = _read_native_day_row(day)
    if status is None or started is None or attempts >= _MAX_NATIVE_ATTEMPTS:
        return False
    if status != "failed" and not (status == "complete" and not articles):
        return False
    return _utc_now().timestamp() - started >= _NATIVE_RETRY_COOLDOWN


def _claim_native_day(day: str) -> bool:
    """Commit a single claim before calling the model, allowing one cooldown retry if empty/failed."""
    path = _native_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    now_ts = _utc_now().timestamp()
    retry_cutoff = now_ts - _NATIVE_RETRY_COOLDOWN
    stale_pending_cutoff = now_ts - max(_NATIVE_PENDING_SECONDS, _NATIVE_RETRY_COOLDOWN)
    with closing(sqlite3.connect(path, timeout=1.0)) as db, db:
        _ensure_sector_search_schema(db)
        inserted = db.execute(
            "INSERT OR IGNORE INTO sector_search (session_date, status, started_at, articles, attempts) "
            "VALUES (?, 'pending', ?, '[]', 1)",
            (day, now_ts),
        ).rowcount == 1
        if inserted:
            return True
        return db.execute(
            "UPDATE sector_search SET status = 'pending', started_at = ?, attempts = attempts + 1 "
            "WHERE session_date = ? AND attempts < ? AND ("
            "  ((status = 'failed' OR (status = 'complete' AND articles = '[]')) AND started_at <= ?) "
            "  OR (status = 'pending' AND started_at <= ?)"
            ")",
            (now_ts, day, _MAX_NATIVE_ATTEMPTS, retry_cutoff, stale_pending_cutoff),
        ).rowcount == 1


def _store_native_day(day: str, status: str, articles: list[dict]) -> None:
    with closing(sqlite3.connect(_native_cache_path(), timeout=1.0)) as db, db:
        db.execute("UPDATE sector_search SET status = ?, articles = ? WHERE session_date = ?",
                   (status, json.dumps(articles, ensure_ascii=False), day))


def _get_native_provider():
    from src.services.codex_web_search import CodexWebSearchProvider

    return CodexWebSearchProvider()


def _native_sector_query(snapshot: dict, day: str) -> str:
    rows = [(value, row) for row in snapshot.get("sectors", []) if (value := _priced_change(row, day)) is not None]
    sectors = "; ".join(f"{_clean(row.get('name'), 50)} ({_clean(row.get('symbol'), 10)}, {move:+.2f}%)"
                        for move, row in sorted(rows, key=lambda item: abs(item[0]), reverse=True))
    if not sectors:
        return ""
    return (f"U.S. stock market regular cash session on the Eastern trading date {day}. Find original dated closing "
            f"market recaps and publisher reports explaining sector or related industry moves for: {sectors}. "
            "Favor CNBC, Yahoo Finance original reporting, Investor's Business Daily, Reuters, AP, FT, WSJ, Bloomberg, or MarketWatch. "
            "Prefer articles with an explicit sector or industry group, direction, and reported catalyst in the "
            "publisher headline or description. Prefer multi-sector recaps and cover as many queried sectors as the evidence allows. "
            "Open the originals. Skip predictions, futures, individual stock "
            "reports without sector coverage, and later sessions.")


def _refresh_native_coverage(snapshot: dict, day: str) -> None:
    try:
        close = get_trading_session_close("us", date.fromisoformat(day))
        now = _utc_now()
        native_status, _cached = _read_native_day(day)
        if (
            close is None
            or not timedelta(0) < now - close < timedelta(days=4)
            or (native_status is not None and not _native_day_retryable(day))
        ):
            return
        provider = _get_native_provider()
        if not provider.is_available:
            return
        _refresh_done.wait(timeout=12)
        enriched = add_us_sector_news(snapshot)
        uncovered = [row for row in enriched["sectors"] if not any(
            item["relationship"] == "reported_explanation" or (row.get("change_pct") == 0 and item["relationship"] == "context")
            for item in row["news_evidence"]
        )]
        query = _native_sector_query({**snapshot, "sectors": uncovered}, day)
        if not query:
            return
        if not _claim_native_day(day):
            return
        articles = []
        state = "failed"
        try:
            response = provider.search(query, max_results=_CODEX_LIMIT, days=5, deadline=monotonic() + 28)
            if response.success and response.provider == "codex_web":
                for item in response.results[:_CODEX_LIMIT]:
                    if item.publisher_published_at:
                        updated = getattr(item, "publisher_updated_at", None)
                        articles.append({
                            "title": item.title, "url": item.url, "published_date": item.publisher_published_at,
                            **({"updated_at": updated} if updated else {}),
                            "snippet": item.snippet, "source_metadata_verified": True,
                        })
                state = "complete"
        finally:
            _store_native_day(day, state, articles)
    except Exception as exc:
        logger.info("U.S. sector native web search unavailable (%s)", type(exc).__name__)
    finally:
        with _native_complete:
            _native_active.discard(day)
            _native_complete.notify_all()


def add_us_sector_news(snapshot: dict, *, db_manager: DatabaseManager | None = None,
                       report_news: list[dict] | None = None, review_time: datetime | None = None) -> dict:
    """Enrich priced sectors from saved or already-fetched articles; never fetch on the request."""
    if snapshot.get("market") != "us" or not snapshot.get("sectors"):
        return snapshot
    rows = [{**row, "news_status": "unavailable", "news_evidence": []} for row in snapshot["sectors"]]
    snapshot = {**snapshot, "sectors": rows}
    try:
        day = date.fromisoformat(snapshot["as_of_date"])
        previous_day = date.fromisoformat(snapshot["previous_session_date"])
        opened = get_trading_session_open("us", day)
        close = get_trading_session_close("us", day)
        since = get_trading_session_close("us", previous_day)
    except (KeyError, TypeError, ValueError):
        return snapshot
    if since is None or opened is None or close is None or not since < opened < close:
        return snapshot

    # Allow a short window for newly filed closing recaps with explicit attribution.
    through = min(close + timedelta(hours=4), _utc_now())
    if review_time is not None and review_time.utcoffset() is not None:
        through = min(through, review_time)
    try:
        saved = _load_saved_news(db_manager, since, through)
    except Exception as exc:
        logger.info("Saved U.S. sector news unavailable (%s)", type(exc).__name__)
        saved = ()
    native_state, cached_native = _read_native_day(day.isoformat())
    native = (*_verified_market_news(report_news), *_verified_market_news(cached_native))
    report_links = {normalize_report_news_url(url) for item in (report_news or [])[:12]
                    if isinstance(item, dict) and (url := public_report_news_url(item.get("url")))}
    with _cache_lock:
        in_memory_feeds = _feed_articles
        feeds_ready = _feeds_available
        pending = not _refresh_done.is_set() or day.isoformat() in _native_active or native_state == "pending"
    persisted_feeds = _load_persisted_public_feeds() if not in_memory_feeds else ()
    public_feeds = in_memory_feeds or persisted_feeds
    available = feeds_ready or bool(persisted_feeds) or bool(saved) or bool(native) or native_state == "complete"
    articles = (*native, *saved, *public_feeds)
    eligible = [article for article in articles
                if since < article.published_at <= (article.updated_at or article.published_at) <= through]

    for row in rows:
        change = _priced_change(row, day.isoformat())
        if change is None:
            continue
        evidence = []
        for article in eligible:
            matched = _article_evidence(article, row.get("sector_id"), change, close, open_at=opened)
            if matched:
                evidence.append((*matched, article))
        evidence.sort(key=lambda pair: (pair[0] == "reported_explanation",
                                        normalize_report_news_url(pair[2].url) in report_links,
                                        pair[2].updated_at or pair[2].published_at), reverse=True)
        distinct = {}
        for relationship, excerpt, article in evidence:
            distinct.setdefault(normalize_report_news_url(article.url), (relationship, excerpt, article))
        row["news_evidence"] = [
            {"title": article.title, "url": article.url, "publisher": article.publisher,
             "published_at": article.published_at.astimezone(_EASTERN).isoformat(),
             **({"updated_at": article.updated_at.astimezone(_EASTERN).isoformat()} if article.updated_at else {}),
             "relationship": relationship, "summary": excerpt}
            for relationship, excerpt, article in list(distinct.values())[:2]
        ]
        if pending and not any(relationship == "reported_explanation" for relationship, _, _ in evidence):
            row["news_status"] = "pending"
        else:
            row["news_status"] = "linked_context" if evidence else "no_verified_news" if available else "unavailable"
    return snapshot


def _markdown_text(value: object) -> str:
    return re.sub(r"([\\`*_[\]|<>])", r"\\\1", _clean(value, 280))


def _markdown_link(label: object, raw_url: object) -> str:
    url = public_report_news_url(raw_url)
    return f"[{_markdown_text(label)}](<{url}>)" if url and not re.search(r"[<>]", url) else _markdown_text(label)


def _review_dates(snapshot: dict) -> tuple[date | None, date | None]:
    try:
        day = date.fromisoformat(snapshot["as_of_date"])
        previous = date.fromisoformat(snapshot["previous_session_date"])
    except (KeyError, TypeError, ValueError):
        return None, None
    return (day, previous) if previous < day else (None, None)


def _evidence_timestamp(item: dict, field: str) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(item.get(field) or "")
    except (TypeError, ValueError):
        return None
    return stamp.astimezone(_EASTERN) if stamp.utcoffset() is not None else None


def complete_us_sector_review_snapshot(snapshot: dict) -> dict:
    """Freeze one record per GICS sector, including those without a verified price or driver."""
    if snapshot.get("market") != "us":
        return snapshot
    day, _ = _review_dates(snapshot)
    session_date = day.isoformat() if day else None
    supplied = {(row.get("sector_id"), row.get("symbol")): row for row in snapshot.get("sectors") or []
                if isinstance(row, dict) and isinstance(row.get("symbol"), str) and isinstance(row.get("sector_id"), str)}
    rows = []
    for sector_id, name, symbol, slug, name_zh in _SECTORS:
        observed = supplied.get((sector_id, symbol), {})
        priced = session_date is not None and _priced_change(observed, session_date) is not None
        evidence = [item for item in (observed.get("news_evidence") or []) if isinstance(item, dict)
                    and item.get("relationship") in {"reported_explanation", "context"} and _clean(item.get("title"), 280)
                    and _evidence_timestamp(item, "published_at") and public_report_news_url(item.get("url"))][:2] if priced else []
        news_status = observed.get("news_status")
        if not priced:
            news_status = "unavailable"
        elif news_status != "pending":
            news_status = "linked_context" if evidence else "no_verified_news" if news_status == "no_verified_news" else "unavailable"
        rows.append({
            **observed, "sector_id": sector_id, "name": name, "name_zh": name_zh, "symbol": symbol,
            "source_url": _SSGA_URL.format(slug, symbol.lower()), "as_of_date": session_date,
            "status": "available" if priced else "missing",
            "change_pct": observed.get("change_pct") if priced else None,
            "previous_close": observed.get("previous_close") if priced else None,
            "close": observed.get("close") if priced else None,
            "provider": observed.get("provider") if priced else None,
            "price_source_url": observed.get("price_source_url") if priced else None,
            "news_status": news_status, "news_evidence": evidence,
        })
    missing = {row["symbol"] for row in rows if row["status"] == "missing"}
    missing_symbols = list(dict.fromkeys([symbol for symbol in snapshot.get("missing_symbols") or [] if symbol in missing]
                                        + [row["symbol"] for row in rows if row["symbol"] in missing]))
    coverage = {
        "total_sectors": len(rows), "priced_sectors": len(rows) - len(missing),
        "sectors_with_news": sum(bool(row["news_evidence"]) for row in rows),
        "sectors_with_reported_explanations": sum(any(item["relationship"] == "reported_explanation"
            for item in row["news_evidence"]) for row in rows),
    }
    status = "ready" if not missing else "unavailable" if len(missing) == len(rows) else "partial"
    return {**snapshot, "status": status, "missing_symbols": missing_symbols, "sectors": rows, "coverage": coverage}


def build_us_sector_review(snapshot: dict, *, review_time: datetime | None = None) -> dict | None:
    """Summarize comparable closes and source links frozen in a U.S. review."""
    day, previous = _review_dates(snapshot)
    captured_close = _evidence_timestamp(snapshot, "as_of")
    if snapshot.get("market") != "us" or day is None or previous is None or captured_close is None:
        return None
    window = _completed_window(captured_close)
    if window is None or (window.latest, window.previous, window.latest_close) != (day, previous, captured_close):
        return None
    since = get_trading_session_close("us", previous)
    through = captured_close + timedelta(hours=4)
    if review_time is not None and review_time.utcoffset() is not None:
        through = min(through, review_time)

    session_date = day.isoformat()
    rows = {(row["sector_id"], row["symbol"]): row for row in complete_us_sector_review_snapshot(snapshot)["sectors"]}
    comparable = []
    stories = []
    missing = []
    for sector_id, _, symbol, _, _ in _SECTORS:
        row = rows[sector_id, symbol]
        change = _priced_change(row, session_date)
        close, previous_close = _close_price(row.get("close")), _close_price(row.get("previous_close"))
        if (change is None or close is None or previous_close is None or not row.get("provider")
                or abs(change - (close / previous_close - 1) * 100) > 0.001):
            missing.append(symbol)
            continue
        comparable.append({"symbol": symbol, "change_pct": change})
        if since is None:
            continue
        for source in row["news_evidence"]:
            published = _evidence_timestamp(source, "published_at")
            stored_update = source.get("updated_at")
            updated = _evidence_timestamp(source, "updated_at") if stored_update is not None else published
            if published is None or updated is None or not since < published <= updated <= through:
                continue
            url = public_report_news_url(source["url"])
            domain = (urlsplit(url).hostname or "").lower().removeprefix("www.")
            if domain not in _VERIFIED_PUBLISHERS:
                continue
            stories.append({
                "symbol": symbol, "relationship": source["relationship"],
                "title": _clean(source["title"], 280), "url": url,
                "publisher": _VERIFIED_PUBLISHERS[domain], "published_at": published.isoformat(),
                **({"updated_at": updated.isoformat()} if stored_update is not None else {}),
                **({"summary": excerpt} if (excerpt := _clean(source.get("summary"), 260)) else {}),
            })

    changes = [row["change_pct"] for row in comparable]
    up = sum(change > 0 for change in changes)
    down = sum(change < 0 for change in changes)
    flat = len(changes) - up - down
    high, low = max(changes, default=0), min(changes, default=0)
    spread = round(high - low, 6) if len(changes) >= 2 else None
    strongest = [row for row in comparable if row["change_pct"] == high] if spread else []
    weakest = [row for row in comparable if row["change_pct"] == low] if spread else []
    news_symbols = {item["symbol"] for item in stories}
    attributed_symbols = {item["symbol"] for item in stories if item["relationship"] == "reported_explanation"}
    stories.sort(key=lambda item: item["relationship"] != "reported_explanation")
    next_session = get_next_trading_date("us", day)
    return {
        "version": 1, "session_date": session_date, "previous_session_date": previous.isoformat(),
        "next_session_date": next_session.isoformat() if next_session else None,
        "coverage": {
            "priced": len(changes), "total": len(_SECTORS), "attributed": len(attributed_symbols),
            "context_only": len(news_symbols - attributed_symbols), "without_news": len(changes) - len(news_symbols),
        },
        "breadth": {"up": up, "down": down, "flat": flat}, "spread_pp": spread,
        "strongest": strongest, "weakest": weakest, "missing_symbols": missing, "catalysts": stories,
    }


def us_sector_review_heading(language: str) -> str:
    return {
        "en": "U.S. sector divergence and next session",
        "ko": "미국 섹터 차별화와 다음 거래일",
    }.get(language, "美股板块分化与下一交易日")


def format_us_sector_review(review: dict, language: str) -> str:
    """Render fixed observations and conditional checks for text/notifications."""
    coverage, breadth = review["coverage"], review["breadth"]
    priced, total = coverage["priced"], coverage["total"]
    up, down, flat = breadth["up"], breadth["down"], breadth["flat"]
    strongest = ", ".join(row["symbol"] for row in review["strongest"])
    weakest = ", ".join(row["symbol"] for row in review["weakest"])
    spread = review["spread_pp"]
    next_session = review["next_session_date"]
    gaps = ", ".join(review["missing_symbols"])
    attributed, context, missing_news = coverage["attributed"], coverage["context_only"], coverage["without_news"]
    if language == "en":
        summary = f"Price coverage: {priced}/{total} sector ETFs."
        if priced:
            summary += f" {up} up, {down} down, {flat} flat."
        dispersion = f"Strongest {strongest}; weakest {weakest}. Spread: {spread:.2f} percentage points." if spread else (
            "All observed changes were equal." if spread == 0 else "Too few confirmed closes to compare sector returns.")
        sources = f"Publisher attribution: {attributed}; context only: {context}; no verified story saved: {missing_news}."
        watch = f"Next trading session: {next_session}." if next_session else ""
        if next_session and spread:
            watch += f" Check whether {strongest} continues to outperform {weakest}."
        pending = f"Recheck missing closes for {gaps} before judging the full sector universe." if gaps else ""
    elif language == "ko":
        summary = f"섹터 ETF {priced}/{total}개의 종가를 비교했습니다."
        if priced:
            summary += f" 상승 {up}, 하락 {down}, 보합 {flat}."
        dispersion = f"상위 {strongest}, 하위 {weakest}. 수익률 격차 {spread:.2f}%p." if spread else (
            "관측된 등락률이 모두 같았습니다." if spread == 0 else "섹터 수익률 비교에 필요한 종가가 부족합니다.")
        sources = f"매체가 원인을 명시한 섹터 {attributed}개, 관련 기사만 확인된 섹터 {context}개, 기사 미확인 {missing_news}개."
        watch = f"다음 거래일은 {next_session}입니다." if next_session else ""
        if next_session and spread:
            watch += f" {strongest}가 {weakest}보다 계속 강한지 확인합니다."
        pending = f"누락된 {gaps} 종가를 확인한 후 전체 섹터를 비교합니다." if gaps else ""
    else:
        summary = f"{priced}/{total} 只板块 ETF 有可比收盘价。"
        if priced:
            summary += f"上涨 {up}、下跌 {down}、持平 {flat}。"
        dispersion = f"最强 {strongest}，最弱 {weakest}，涨跌幅相差 {spread:.2f} 个百分点。" if spread else (
            "已取得行情的板块涨跌幅相同。" if spread == 0 else "可比收盘价不足，暂无法衡量分化。")
        sources = f"媒体明确归因 {attributed} 个板块，仅有相关报道 {context} 个，未保存核实报道 {missing_news} 个。"
        watch = f"下一交易日为 {next_session}。" if next_session else ""
        if next_session and spread:
            watch += f"观察 {strongest} 相对 {weakest} 的强势是否延续。"
        pending = f"补齐 {gaps} 的收盘价后再判断全板块表现。" if gaps else ""
    return "\n\n".join(line for line in (f"### {us_sector_review_heading(language)}", summary, dispersion, sources, watch, pending) if line)


def format_us_sector_snapshot(snapshot: dict, language: str = "zh") -> str:
    """Render all eleven sector prices, representative sources and coverage."""
    if snapshot.get("market") != "us":
        return ""
    snapshot = complete_us_sector_review_snapshot(snapshot)
    zh = not language.lower().startswith("en")
    heading = "### 美股板块 ETF 收盘表现" if zh else "### U.S. sector ETF closes"
    day, previous = _review_dates(snapshot)
    dates = (
        (f"美东交易日 {day} 收盘，相比上一交易日 {previous} 收盘。" if zh else
         f"U.S. session close on {day}, compared with the prior trading session close on {previous}.")
        if day else ("美东交易日或板块 ETF 收盘价暂无法核实。" if zh else "The U.S. trading sessions or sector ETF closes could not be verified.")
    )

    coverage = snapshot["coverage"]
    priced, total = coverage["priced_sectors"], coverage["total_sectors"]
    linked, explained = coverage["sectors_with_news"], coverage["sectors_with_reported_explanations"]
    coverage_text = (
        f"行情覆盖 {priced}/{total}；有同期报道 {linked}/{total}；媒体明确归因 {explained}/{total}。以 11 只行业 ETF 代表标普 500 板块。"
        if zh else f"Prices: {priced}/{total}. Linked coverage: {linked}/{total}. Publisher attribution: {explained}/{total}. "
        "Eleven S&P 500 sector ETFs serve as proxies."
    )
    columns = "| 板块 ETF | 涨跌幅 | 行情来源 | 解释覆盖 |" if zh else "| Sector ETF | Change | Price source | Explanation coverage |"
    news_labels = {
        "explained": "媒体报道的解释" if zh else "Publisher-attributed explanation",
        "linked_context": "同期报道" if zh else "Contemporaneous coverage",
        "no_verified_news": "未找到已核实报道" if zh else "No verified coverage",
        "pending": "保存时待核实" if zh else "Verification pending at save",
        "unavailable": "报道暂不可用" if zh else "Coverage unavailable",
        "missing_price": "缺少行情" if zh else "Missing price",
    }
    price_rows = []
    news_rows = []
    for row in snapshot["sectors"]:
        symbol = _markdown_text(row["symbol"])
        issuer_link = _markdown_link(symbol, row["source_url"])
        name = _markdown_text(row["name_zh"] if zh else row["name"])
        change = row["change_pct"]
        if change is None:
            price_rows.append(f"| {name} ({issuer_link}) | — | — | {news_labels['missing_price']} |")
            continue
        provider = row["provider"]
        provider = {"alpaca": "Alpaca", "alpaca_sip": "Alpaca SIP", "yfinance": "Yahoo Finance", "yahoo": "Yahoo Finance"}.get(provider, provider)
        price_link = _markdown_link(provider or ("未记录来源" if zh else "Source unavailable"), row["price_source_url"])
        attributed = any(item["relationship"] == "reported_explanation" for item in row["news_evidence"])
        status = news_labels["explained" if attributed else "linked_context" if row["news_evidence"] else row["news_status"]]
        if row["news_evidence"] and row["news_status"] == "pending" and not attributed:
            status += f" · {news_labels['pending']}"
        price_rows.append(f"| {name} ({issuer_link}) | {change:+.2f}% | {price_link} | {status} |")
        for item in row["news_evidence"]:
            kind = news_labels["explained" if item["relationship"] == "reported_explanation" else "linked_context"]
            timestamp = _evidence_timestamp(item, "published_at").strftime("%Y-%m-%d %H:%M %Z")
            updated_at = _evidence_timestamp(item, "updated_at")
            if updated_at:
                updated = updated_at.strftime("%H:%M %Z")
                timestamp += f"，更新于 {updated}" if zh else f", updated {updated}"
            citation = _markdown_link(item["title"], item["url"])
            excerpt = _markdown_text(item.get("summary"))
            excerpt_text = f" · “{excerpt}”" if excerpt else ""
            news_rows.append(f"- **{symbol} · {kind}** · {_markdown_text(item.get('publisher'))} · {timestamp}{excerpt_text} · {citation}")

    lines = [heading, "", dates, "", coverage_text, "", columns, "| --- | ---: | --- | --- |", *price_rows]
    if not priced:
        lines.extend(["", "暂未取得可核实的板块 ETF 收盘数据。" if zh else "No sector ETF closing prices could be verified."])
    if snapshot["missing_symbols"]:
        missing = ", ".join(_markdown_text(symbol) for symbol in snapshot["missing_symbols"])
        lines.extend(["", f"缺少行情的 ETF：{missing}。" if zh else f"Missing ETF prices for {missing}."])
    if news_rows:
        lines.extend(["", "#### 板块相关新闻" if zh else "#### Linked sector coverage", "", *news_rows])
        if not explained:
            lines.extend(["", "同期报道用于对照，尚无媒体明确归因。" if zh else "Linked stories provide context. No publisher attributed the move directly."])
    return "\n".join(lines)
