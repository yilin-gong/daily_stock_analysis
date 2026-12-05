"""Attach original publisher coverage to a verified U.S. sector close."""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests
from lxml import etree, html
from requests.utils import get_environ_proxies
from sqlalchemy import select

from src.core.trading_calendar import get_trading_session_close
from src.services.intelligence_service import IntelligenceService, IntelligenceServiceError
from src.services.news_article_metadata import _page_article, _schema_articles
from src.services.report_news_evidence import normalize_report_news_url, public_report_news_url
from src.storage import DatabaseManager, IntelligenceItem, IntelligenceSource

logger = logging.getLogger(__name__)
_EASTERN = ZoneInfo("America/New_York")
_PUBLIC_FEEDS = {
    "https://www.ft.com/us-equities?format=rss": ("Financial Times", "ft.com"),
    "https://www.investors.com/feed/": ("Investor's Business Daily", "investors.com"),
    "https://www.benzinga.com/feed": ("Benzinga", "benzinga.com"),
}
_AP_HUB = "https://apnews.com/hub/financial-markets"
_AP_MARKET_ARTICLE = re.compile(r"^/article/(?:stocks?-markets?|wall-street)[\w-]*-[0-9a-f]{32}$")
_SAVED_FEEDS = {
    **_PUBLIC_FEEDS,
    "https://feeds.content.dowjones.io/public/rss/mw_topstories": ("MarketWatch", "marketwatch.com"),
    "https://www.ft.com/markets?format=rss": ("Financial Times", "ft.com"),
    "https://feeds.a.dj.com/rss/RSSMarketsMain.xml": ("The Wall Street Journal", "wsj.com"),
}
_VERIFIED_PUBLISHERS = {
    "reuters.com": "Reuters", "apnews.com": "Associated Press", "cnbc.com": "CNBC",
    "marketwatch.com": "MarketWatch", "ft.com": "Financial Times", "wsj.com": "The Wall Street Journal",
    "barrons.com": "Barron's", "bloomberg.com": "Bloomberg", "investors.com": "Investor's Business Daily",
    "benzinga.com": "Benzinga", "finance.yahoo.com": "Yahoo Finance",
}
_SECTOR_TERMS = {
    "communication_services": ("XLC|communication services (?:stocks|shares|sector)", "telecom(?:s|munications)? (?:stocks|shares|sector)"),
    "consumer_discretionary": ("XLY|consumer discretionary (?:stocks|shares|sector)", "retail(?:er)?s? (?:stocks|shares|sector)|automaker stocks"),
    "consumer_staples": ("XLP|consumer staples (?:stocks|shares|sector)", "(?:food|beverage|household products) stocks"),
    "energy": ("XLE|energy (?:stocks|sector)|(?:U\\.?S\\.? )energy shares", "oil(?: and gas)? (?:stocks|shares|producers)|crude oil (?:price|prices|futures)"),
    "financials": ("XLF|financial (?:stocks|shares|sector)", "(?:bank|banking|insurance) (?:stocks|shares|sector)"),
    "health_care": ("XLV|health ?care (?:stocks|shares|sector)", "(?:biotech|pharma|drugmaker) (?:stocks|shares|sector)"),
    "industrials": ("XLI|industrial(?:s)? (?:stocks|shares|sector)", "(?:defense|aerospace|transportation) (?:stocks|shares|sector)"),
    "information_technology": ("XLK|(?:information technology|technology|tech) (?:stocks|shares|sector)", "Big Tech|(?:chip|chipmaker|semiconductor|software|AI) (?:stocks|shares|sector)|tech sell[- ]off|stocks tied to the artificial intelligence industry"),
    "materials": ("XLB|materials (?:stocks|shares|sector)", "(?:metal|mining|steel|chemical) (?:stocks|shares|sector)"),
    "real_estate": ("XLRE|real estate (?:stocks|shares|sector)", "REITs|(?:property|real estate investment trust) (?:stocks|shares|sector)"),
    "utilities": ("XLU|utilit(?:y|ies) (?:stocks|shares|sector)", "(?:electric|power|water) utilit(?:y|ies)"),
}
_SECTOR_CONTEXT = {
    sector: re.compile(rf"\b(?:{terms}|{related})\b", re.IGNORECASE)
    for sector, (terms, related) in _SECTOR_TERMS.items()
}
_UP = r"(?:rise|rises|rose|gain|gains|gained|rally|rallies|rallied|climb|climbs|climbed|jump|jumps|jumped|surge|surges|surged|advance|advances|advanced)"
_DOWN = r"(?:fall|falls|fell|drop|drops|dropped|slip|slips|slipped|slide|slides|slid|sink|sinks|sank|decline|declines|declined|plunge|plunges|plunged)"
_CATALYST = (
    r"(?:because (?:of )?|due to |driven by |buoyed by |lifted by |weighed down by |as a result of "
    r"|on (?!\d|(?:Monday|Tuesday|Wednesday|Thursday|Friday|Wall Street)\b)"
    r"(?=[^.!?]*\b(?:earnings|results|guidance|rates|yields|inflation|data|reports?|demand|supply|tariffs?|policy|forecast|prices)\b))"
)
_MARKET_SUBJECT_PREFIX = r"(?:(?:U\.?S\.?|the)\s+)*(?:S&P 500(?:'s|’s)\s+)?"
_ATTRIBUTION = {
    sector: {
        direction: re.compile(
            rf"^{_MARKET_SUBJECT_PREFIX}(?:{terms})(?:\s+ETF)?\s+{move}\b"
            rf"(?:\s+\d+(?:\.\d+)?%)?\s+{_CATALYST}\S",
            re.IGNORECASE,
        )
        for direction, move in ((1, _UP), (-1, _DOWN))
    }
    for sector, (terms, _) in _SECTOR_TERMS.items()
}
_SESSION_MOVEMENT = {
    sector: re.compile(rf"^{_MARKET_SUBJECT_PREFIX}(?:{terms})(?:\s+ETF)?\s+(?:{_UP}|{_DOWN})\b", re.IGNORECASE)
    for sector, (terms, _) in _SECTOR_TERMS.items()
}
_EXTENDED_SESSION = re.compile(r"\b(?:after[- ]hours|extended trading|premarket trading|stock futures|next session|tomorrow)\b", re.IGNORECASE)
_RELATED_MOVE = re.compile(rf"\b(?:{_UP}|{_DOWN}|drops?|losses|sell[- ]off)\b", re.IGNORECASE)

_CACHE_INTERVAL = 30 * 60
_FEED_TIMEOUT = 2.5
_FEED_MAX_BYTES = 600 * 1024
_NATIVE_PENDING_SECONDS = 70
_CODEX_LIMIT = 4
_cache_lock = Lock()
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


def _ap_market_article_link(content: bytes) -> str:
    document = html.fromstring(content)
    for value in document.xpath("//a/@href"):
        href = public_report_news_url(urljoin(_AP_HUB, value))
        parsed = urlsplit(href)
        if parsed.scheme == "https" and parsed.hostname == "apnews.com" and _AP_MARKET_ARTICLE.fullmatch(parsed.path):
            return f"https://apnews.com{parsed.path}"
    return ""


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


def _fetch_ap_market_recap() -> _Article | None:
    hub = _read_publisher_page(_AP_HUB, accept="text/html", max_bytes=1600 * 1024)
    link = _ap_market_article_link(hub)
    if not link:
        return None
    page = _read_publisher_page(link, accept="text/html", max_bytes=1600 * 1024)
    return _parse_ap_market_article(page, link)


def _refresh_public_feeds() -> None:
    global _feed_articles, _feeds_available
    articles = []
    succeeded = False
    try:
        for url, (publisher, domain) in _PUBLIC_FEEDS.items():
            try:
                articles.extend(_fetch_publisher_feed(url, publisher, domain))
                succeeded = True
            except (ValueError, OSError, etree.LxmlError, requests.RequestException, IntelligenceServiceError) as exc:
                logger.info("U.S. sector RSS unavailable for %s (%s)", publisher, type(exc).__name__)
        try:
            recap = _fetch_ap_market_recap()
            if recap:
                articles.append(recap)
                succeeded = True
        except (ValueError, OSError, etree.LxmlError, requests.RequestException, IntelligenceServiceError) as exc:
            logger.info("U.S. market recap unavailable from Associated Press (%s)", type(exc).__name__)
    finally:
        with _cache_lock:
            if succeeded:
                # Keep recent articles that rolled off a publisher's small RSS page.
                cutoff = _utc_now() - timedelta(days=8)
                unique = {normalize_report_news_url(article.url): article for article in (*_feed_articles, *articles)
                          if article.published_at >= cutoff}
                _feed_articles = tuple(sorted(unique.values(), key=lambda item: item.published_at, reverse=True)[:200])
            _feeds_available = succeeded
            _refresh_done.set()


def schedule_us_sector_news_refresh(snapshot: dict | None = None) -> None:
    """Coalesce free feed refreshes and optionally schedule one native session lookup."""
    global _last_started
    day = snapshot.get("as_of_date") if snapshot and snapshot.get("market") == "us" else None
    eligible = day and isinstance(day, str) and _native_sector_query(snapshot, day)
    with _cache_lock:
        started = monotonic()
        if _refresh_done.is_set() and (_last_started is None or started - _last_started >= _CACHE_INTERVAL):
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


def _article_evidence(article: _Article, sector: str, change: float, close: datetime) -> tuple[str, str | None] | None:
    matches = _SECTOR_CONTEXT.get(sector)
    if matches is None:
        return None
    context = None
    passages = [article.title, *re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", article.summary)]
    for index, text in enumerate(passages):
        if not matches.search(text) or (index and re.match(r"^The post .+ appeared first on\b", text, re.IGNORECASE)):
            continue
        excerpt = text[:260] if index else None
        extended_session = _EXTENDED_SESSION.search(article.title) or _EXTENDED_SESSION.search(text)
        if change and not extended_session and _ATTRIBUTION[sector][1 if change > 0 else -1].search(text):
            return "reported_explanation", excerpt
        # Only closing recaps that describe a sector move can follow the close.
        same_session_move = _SESSION_MOVEMENT[sector].search(text) or (
            article.publisher == "Associated Press" and article.updated_at and _RELATED_MOVE.search(text)
        )
        if (context is None or (context[1] is None and excerpt)) and (
            (article.updated_at or article.published_at) <= close or (not extended_session and same_session_move)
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
        except (ValueError, TypeError):
            continue
        article = _original_article(item.get("title"), url, stamp, item.get("snippet"), publisher, domain)
        if article:
            articles.append(article)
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


def _read_native_day(day: str) -> tuple[str | None, list[dict]]:
    try:
        path = _native_cache_path().resolve()
        if not path.is_file():
            return None, []
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.05)) as db:
            row = db.execute("SELECT status, started_at, articles FROM sector_search WHERE session_date = ?", (day,)).fetchone()
        if row is not None:
            status, started, body = row
            if status == "pending" and _utc_now().timestamp() - started > _NATIVE_PENDING_SECONDS:
                status = "failed"
            articles = json.loads(body)
            return status, articles if isinstance(articles, list) else []
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.debug("U.S. sector native cache read unavailable (%s)", type(exc).__name__)
    return None, []


def _claim_native_day(day: str) -> bool:
    """Commit a single claim before calling the model, including on a later crash."""
    path = _native_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=1.0)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS sector_search (session_date TEXT PRIMARY KEY, "
                   "status TEXT NOT NULL, started_at REAL NOT NULL, articles TEXT NOT NULL)")
        return db.execute("INSERT OR IGNORE INTO sector_search VALUES (?, 'pending', ?, '[]')",
                          (day, _utc_now().timestamp())).rowcount == 1


def _store_native_day(day: str, status: str, articles: list[dict]) -> None:
    with closing(sqlite3.connect(_native_cache_path(), timeout=1.0)) as db, db:
        db.execute("UPDATE sector_search SET status = ?, articles = ? WHERE session_date = ?",
                   (status, json.dumps(articles, ensure_ascii=False), day))


def _get_native_provider():
    from src.services.codex_web_search import CodexWebSearchProvider

    return CodexWebSearchProvider()


def _native_sector_query(snapshot: dict, day: str) -> str:
    rows = [(value, row) for row in snapshot.get("sectors", []) if (value := _priced_change(row, day)) is not None]
    leaders = sorted((item for item in rows if item[0] > 0), key=lambda item: item[0], reverse=True)[:3]
    laggards = sorted((item for item in rows if item[0] < 0), key=lambda item: item[0])[:3]
    sectors = "; ".join(f"{_clean(row.get('name'), 50)} ({_clean(row.get('symbol'), 10)})"
                        for _, row in leaders + laggards)
    if not sectors:
        return ""
    return (f"U.S. stock market regular cash session on the Eastern trading date {day}. Find original dated closing "
            f"market recaps and publisher reports explaining sector or related industry moves for: {sectors}. "
            "Favor Reuters, AP, CNBC, Yahoo Finance original reporting, FT, WSJ, Bloomberg, or MarketWatch. "
            "Prefer articles with an explicit sector or industry group, direction, and reported catalyst in the "
            "publisher headline or description. Open the originals. Skip predictions, futures, individual stock "
            "reports without sector coverage, and later sessions.")


def _refresh_native_coverage(snapshot: dict, day: str) -> None:
    try:
        close = get_trading_session_close("us", date.fromisoformat(day))
        now = _utc_now()
        if close is None or not timedelta(0) < now - close < timedelta(days=4) or _read_native_day(day)[0] is not None:
            return
        query = _native_sector_query(snapshot, day)
        provider = _get_native_provider()
        if not query or not provider.is_available:
            return
        _refresh_done.wait(timeout=12)
        enriched = add_us_sector_news(snapshot)
        if any(item["relationship"] == "reported_explanation" for row in enriched["sectors"] for item in row["news_evidence"]):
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
                        articles.append({"title": item.title, "url": item.url, "published_date": item.publisher_published_at,
                                         "snippet": item.snippet, "source_metadata_verified": True})
                state = "complete"
        finally:
            _store_native_day(day, state, articles)
    except Exception as exc:
        logger.info("U.S. sector native web search unavailable (%s)", type(exc).__name__)
    finally:
        with _cache_lock:
            _native_active.discard(day)


def add_us_sector_news(snapshot: dict, *, db_manager: DatabaseManager | None = None,
                       report_news: list[dict] | None = None) -> dict:
    """Enrich priced sectors from saved or already-fetched articles; never fetch on the request."""
    if snapshot.get("market") != "us" or not snapshot.get("sectors"):
        return snapshot
    rows = [{**row, "news_status": "unavailable", "news_evidence": []} for row in snapshot["sectors"]]
    snapshot = {**snapshot, "sectors": rows}
    try:
        day = date.fromisoformat(snapshot["as_of_date"])
        previous_day = date.fromisoformat(snapshot["previous_session_date"])
        close = get_trading_session_close("us", day)
        since = get_trading_session_close("us", previous_day)
    except (KeyError, TypeError, ValueError):
        return snapshot
    if since is None or close is None or since >= close:
        return snapshot

    # Allow a short window for newly filed closing recaps with explicit attribution.
    through = min(close + timedelta(hours=4), _utc_now())
    try:
        saved = _load_saved_news(db_manager, since, through)
    except Exception as exc:
        logger.info("Saved U.S. sector news unavailable (%s)", type(exc).__name__)
        saved = ()
    native_state, cached_native = _read_native_day(day.isoformat())
    native = _verified_market_news([*(report_news or []), *cached_native])
    report_links = {normalize_report_news_url(url) for item in (report_news or [])[:12]
                    if isinstance(item, dict) and (url := public_report_news_url(item.get("url")))}
    with _cache_lock:
        available = _feeds_available or bool(saved) or bool(native) or native_state == "complete"
        pending = not _refresh_done.is_set() or day.isoformat() in _native_active or native_state == "pending"
        articles = (*native, *saved, *_feed_articles)
    unique = {normalize_report_news_url(article.url): article for article in articles
              if since < article.published_at <= (article.updated_at or article.published_at) <= through}

    for row in rows:
        change = _priced_change(row, day.isoformat())
        if change is None:
            continue
        evidence = []
        for article in unique.values():
            matched = _article_evidence(article, row.get("sector_id"), change, close)
            if matched:
                evidence.append((*matched, article))
        evidence.sort(key=lambda pair: (pair[0] == "reported_explanation",
                                        normalize_report_news_url(pair[2].url) in report_links,
                                        pair[2].updated_at or pair[2].published_at), reverse=True)
        row["news_evidence"] = [
            {"title": article.title, "url": article.url, "publisher": article.publisher,
             "published_at": article.published_at.astimezone(_EASTERN).isoformat(),
             **({"updated_at": article.updated_at.astimezone(_EASTERN).isoformat()} if article.updated_at else {}),
             "relationship": relationship, "summary": excerpt}
            for relationship, excerpt, article in evidence[:2]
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


def format_us_sector_snapshot(snapshot: dict, language: str = "zh") -> str:
    """Render source links and the session comparison without reconstructing missing prices."""
    if snapshot.get("market") != "us":
        return ""
    zh = not language.lower().startswith("en")
    heading = "### 美股板块 ETF 收盘表现" if zh else "### U.S. sector ETF closes"
    try:
        day = date.fromisoformat(snapshot["as_of_date"])
        previous_day = date.fromisoformat(snapshot["previous_session_date"])
    except (KeyError, ValueError, TypeError):
        day = previous_day = None
    if day is None or previous_day is None or previous_day >= day:
        unavailable = "美东交易日或板块 ETF 收盘价暂无法核实。" if zh else "The U.S. trading sessions or sector ETF closes could not be verified."
        return f"{heading}\n\n{unavailable}"

    price_rows = []
    news_rows = []
    missing_symbols = list(snapshot.get("missing_symbols") or [])
    unavailable = False
    for row in snapshot.get("sectors") or []:
        symbol = _markdown_text(row.get("symbol"))
        change = _priced_change(row, day.isoformat())
        if not symbol or change is None:
            if symbol:
                missing_symbols.append(row["symbol"])
            continue
        name = _markdown_text(row.get("name_zh") if zh and row.get("name_zh") else row.get("name"))
        provider = row.get("provider") or snapshot.get("provider")
        provider = {"alpaca": "Alpaca", "alpaca_sip": "Alpaca SIP",
                    "yfinance": "Yahoo Finance", "yahoo": "Yahoo Finance"}.get(provider, provider)
        price_link = _markdown_link(provider or ("未记录来源" if zh else "Source unavailable"), row.get("price_source_url"))
        issuer_link = _markdown_link(row.get("symbol"), row.get("source_url"))
        price_rows.append(f"| {name} ({issuer_link}) | {change:+.2f}% | {price_link} |")
        unavailable = unavailable or row.get("news_status") in {None, "pending", "unavailable"}
        for item in (row.get("news_evidence") or [])[:2]:
            if item.get("relationship") == "reported_explanation":
                kind = "媒体报道的解释" if zh else "Publisher-attributed explanation"
            elif item.get("relationship") == "context":
                kind = "同期报道" if zh else "Contemporaneous coverage"
            else:
                continue
            try:
                stamp = datetime.fromisoformat(item.get("published_at") or "")
            except (ValueError, TypeError):
                continue
            if stamp.utcoffset() is None or not public_report_news_url(item.get("url")):
                continue
            timestamp = stamp.astimezone(_EASTERN).strftime("%Y-%m-%d %H:%M %Z")
            try:
                updated_at = datetime.fromisoformat(item.get("updated_at") or "")
            except (ValueError, TypeError):
                updated_at = None
            if updated_at is not None and updated_at.utcoffset() is not None:
                updated = updated_at.astimezone(_EASTERN).strftime("%H:%M %Z")
                timestamp += f"，更新于 {updated}" if zh else f", updated {updated}"
            citation = _markdown_link(item.get("title"), item.get("url"))
            excerpt = _markdown_text(item.get("summary"))
            excerpt_text = f" · “{excerpt}”" if excerpt else ""
            news_rows.append(f"- **{symbol} · {kind}** · {_markdown_text(item.get('publisher'))} · {timestamp}{excerpt_text} · {citation}")
    dates = (f"美东交易日 {day} 收盘，相比上一交易日 {previous_day} 收盘。" if zh else
             f"U.S. session close on {day}, compared with the prior trading session close on {previous_day}.")
    lines = [heading, "", dates]
    if price_rows:
        columns = "| 板块 ETF | 涨跌幅 | 行情来源 |" if zh else "| Sector ETF | Change | Price source |"
        lines.extend(["", columns, "| --- | ---: | --- |", *price_rows])
    else:
        lines.extend(["", "暂未取得可核实的板块 ETF 收盘数据。" if zh else "No sector ETF closing prices could be verified."])
    if missing_symbols:
        missing = ", ".join(_markdown_text(symbol) for symbol in dict.fromkeys(missing_symbols))
        lines.extend(["", f"缺少行情的 ETF：{missing}。" if zh else f"Missing ETF prices for {missing}."])
    if not price_rows:
        return "\n".join(lines)
    if news_rows:
        lines.extend(["", "#### 板块相关新闻" if zh else "#### Linked sector coverage", "", *news_rows])
    elif unavailable:
        lines.extend(["", "板块新闻暂不可用。" if zh else "Sector news is temporarily unavailable."])
    else:
        lines.extend(["", "未发现与该交易时段及板块匹配的可核实报道。" if zh else "No verified sector coverage matched this session."])
    return "\n".join(lines)
