"""Dated public issuer RSS evidence when a scheduled stock report needs news."""

from collections import OrderedDict
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from threading import Lock
from time import monotonic
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import requests

from data_provider.us_index_mapping import is_us_stock_code
from src.search_service import SearchResult, SearchService
from src.services.intelligence_service import FeedEntry, IntelligenceService, IntelligenceServiceError
from src.services.report_news_evidence import (
    SOURCE_METADATA, YAHOO_RSS_NEWS_SECTION, normalize_report_news_url, public_report_news_url,
)
from src.services.run_diagnostics import record_provider_run


_ET = ZoneInfo("America/New_York")
_CACHE_TTL = 600
_FAILURE_TTL = 60
_MAX_CACHED_SYMBOLS = 256
_MAX_CONCURRENT_FETCHES = 4
_PROVIDER = "yahoo_finance_rss"
_SOURCE_LABEL = "Yahoo Finance RSS"
_cache: OrderedDict[str, tuple[float, tuple[FeedEntry, ...], str | None]] = OrderedDict()
_inflight: set[str] = set()
_lock = Lock()


def _fetch_yahoo_rss(config, symbol: str) -> tuple[FeedEntry, ...]:
    # The endpoint is fixed and redirects are disabled. The existing XML
    # parser independently checks the article URLs before exposing them.
    service = IntelligenceService(config=config)
    query = urlencode({"s": symbol.replace(".", "-"), "region": "US", "lang": "en-US"})
    with requests.get(
        f"https://feeds.finance.yahoo.com/rss/2.0/headline?{query}",
        headers={"User-Agent": "daily-stock-analysis-intel/1.0"},
        timeout=(2, 3), allow_redirects=False, stream=True,
    ) as response:
        if response.status_code != 200:
            raise IntelligenceServiceError("Yahoo Finance issuer RSS unavailable")
        content = service._read_limited_response(response)
    root = ElementTree.fromstring(content)
    if root.tag.lower() != "rss":
        raise IntelligenceServiceError("Yahoo Finance did not return RSS")
    entries = []
    for item in root.findall("./channel/item")[:24]:
        try:
            published = parsedate_to_datetime(service._text(item, "pubDate"))
        except (TypeError, ValueError, OverflowError):
            continue
        if published.utcoffset() is None:
            continue
        entry = service._parse_rss_item(item, _SOURCE_LABEL)
        if entry is not None:
            entries.append(replace(entry, published_at=published.astimezone(timezone.utc)))
    return tuple(entries)


def _load_feed(config, symbol: str) -> tuple[tuple[FeedEntry, ...], str | None, bool] | None:
    with _lock:
        cached = _cache.get(symbol)
        if cached and cached[0] > monotonic():
            _cache.move_to_end(symbol)
            return cached[1], cached[2], True
        if symbol in _inflight or len(_inflight) >= _MAX_CONCURRENT_FETCHES:
            return None
        _inflight.add(symbol)

    entries, error = (), "UpstreamError"
    try:
        entries = _fetch_yahoo_rss(config, symbol)
        error = None
    except Exception:  # noqa: BLE001 - a public feed failure must leave report generation available.
        pass
    finally:
        with _lock:
            _inflight.discard(symbol)
            _cache[symbol] = monotonic() + (_FAILURE_TTL if error else _CACHE_TTL), entries, error
            _cache.move_to_end(symbol)
            if len(_cache) > _MAX_CACHED_SYMBOLS:
                _cache.popitem(last=False)
    return entries, error, False


def get_yahoo_issuer_news_context(config, *, code: str, stock_name: str, market: str) -> str | None:
    """Use only recent, dated, directly relevant issuer articles and their feed URLs."""
    display = code.strip().upper()
    symbol = display.removesuffix(".US").replace("-", ".")
    if market != "us" or not is_us_stock_code(symbol):
        return None
    started = monotonic()
    try:
        days = max(1, min(30, int(config.get_effective_news_window_days() or 1)))
        fetched = _load_feed(config, symbol)
    except (IntelligenceServiceError, ValueError, TypeError):
        return None
    if fetched is None:
        return None

    entries, error, cached = fetched
    now = datetime.now(timezone.utc)
    since = now.astimezone(_ET).date() - timedelta(days=days - 1)
    unique = {}
    for entry in entries:
        published = entry.published_at
        url = public_report_news_url(entry.url)
        title = " ".join(entry.title.split()).replace("（", "(").replace("）", ")")[:280]
        if (
            not title or not url or published is None or published.utcoffset() is None
            or published > now or published.astimezone(_ET).date() < since
        ):
            continue
        evidence = SearchService._score_news_relevance(
            SearchResult(title, "", url, _SOURCE_LABEL), stock_code=symbol, stock_name=stock_name,
        )
        if evidence.relevance_category == "direct_company_news":
            unique.setdefault(normalize_report_news_url(url), (published, title, url))
    admitted = sorted(unique.values(), reverse=True)[:3]
    record_provider_run(
        data_type="news_search", provider=_PROVIDER, operation="search_stock_news",
        success=bool(admitted), cache_hit=cached, record_count=len(admitted),
        latency_ms=int((monotonic() - started) * 1000),
        error_type=error or (None if admitted else "NoUsableNews" if entries else "NoNewsResults"),
    )
    if not admitted:
        return None
    lines = [f"## {YAHOO_RSS_NEWS_SECTION}（{symbol}/{display}）"]
    for index, (published, title, url) in enumerate(admitted, 1):
        host = urlsplit(url).hostname.removeprefix("www.")
        lines.extend((
            f"{index}. {title}（{_SOURCE_LABEL} · {host} / {published.isoformat()}）",
            f"   来源：{url}",
            f"   核验：{SOURCE_METADATA}",
        ))
    return "\n".join(lines)
