"""Bounded Finnhub company news fallback for individual US stock reports."""

from __future__ import annotations

import json
import logging
from collections import OrderedDict, deque
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from threading import Condition
from time import monotonic
from zoneinfo import ZoneInfo

import requests

from data_provider.us_index_mapping import is_us_stock_code
from src.search_service import scheduled_news_search_only
from src.services.report_news_evidence import FINNHUB_NEWS_SECTION, normalize_report_news_url, public_report_news_url
from src.services.run_diagnostics import record_provider_run

logger = logging.getLogger(__name__)
_ENDPOINT = "https://finnhub.io/api/v1/company-news"
_US_EASTERN = ZoneInfo("America/New_York")
_MAX_ARTICLES = 3
_MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_CACHE_ENTRIES = 256
_MAX_CONCURRENT_REQUESTS = 3
_MAX_REQUESTS_PER_MINUTE = 30

# Only a credential digest is retained, so an in-process configuration change
# cannot accidentally reuse results or authorization failures from another key.
_CacheKey = tuple[bytes, str, date, date]
_Article = tuple[datetime, str, str, str, str]
_Result = tuple[tuple[_Article, ...], str | None]
_state = Condition()
_cache: OrderedDict[_CacheKey, tuple[float, _Result]] = OrderedDict()
_active: set[_CacheKey] = set()
_request_times: deque[float] = deque()
_cooldown_until = 0.0


def _symbol(value: str) -> str:
    return value.strip().upper().removesuffix(".US").replace("-", ".")


def _clean_text(value: object, limit: int) -> str:
    return " ".join(value.split())[:limit].strip() if isinstance(value, str) else ""


def _related_matches(value: object, symbol: str) -> bool:
    raw = _clean_text(value, 120)
    if not raw:
        return False
    tickers = {_symbol(part) for part in raw.split(",") if part.strip()}
    return 1 <= len(tickers) <= 5 and symbol in tickers


def _get_articles(
    api_key: str,
    symbol: str,
    first: date,
    today: date,
    now: datetime,
) -> _Result:
    with requests.get(
        _ENDPOINT,
        params={"symbol": symbol, "from": first.isoformat(), "to": today.isoformat()},
        headers={"X-Finnhub-Token": api_key, "Accept": "application/json"},
        timeout=(2.0, 4.0),
        allow_redirects=False,
        stream=True,
    ) as response:
        if response.status_code != 200:
            error = {401: "Unauthorized", 403: "AccessDenied", 429: "RateLimited"}.get(
                response.status_code, "UpstreamError",
            )
            return (), error
        body = bytearray()
        deadline = monotonic() + 5
        for chunk in response.iter_content(chunk_size=16_384):
            if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                return (), "ResponseTooLarge"
            if monotonic() >= deadline:
                return (), "Timeout"
            body.extend(chunk)
    payload = json.loads(body)
    if not isinstance(payload, list):
        return (), "InvalidResponse"

    candidates: list[_Article] = []
    for row in payload:
        if not isinstance(row, dict) or not _related_matches(row.get("related"), symbol):
            continue
        timestamp = row.get("datetime")
        if type(timestamp) is not int:
            continue
        try:
            published = datetime.fromtimestamp(timestamp, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            continue
        if published > now or not first <= published.astimezone(_US_EASTERN).date() <= today:
            continue
        title = _clean_text(row.get("headline"), 240)
        publisher = _clean_text(row.get("source"), 100).replace("（", "(").replace("）", ")")
        url = public_report_news_url(row.get("url"))
        if title and publisher and url:
            candidates.append((published, title, publisher, _clean_text(row.get("summary"), 220), url))

    accepted = []
    seen_urls = set()
    for article in sorted(candidates, key=lambda item: item[0], reverse=True):
        key = normalize_report_news_url(article[-1])
        if key in seen_urls:
            continue
        seen_urls.add(key)
        accepted.append(article)
        if len(accepted) == _MAX_ARTICLES:
            break
    if accepted:
        return tuple(accepted), None
    return (), "NoUsableNews" if payload else "NoNewsResults"


def _fetch_with_cache(
    api_key: str, symbol: str, first: date, today: date, now: datetime,
) -> tuple[_Result, bool] | None:
    global _cooldown_until

    key = (sha256(api_key.encode("utf-8")).digest(), symbol, first, today)
    with _state:
        _state.wait_for(
            lambda: key not in _active and len(_active) < _MAX_CONCURRENT_REQUESTS,
            timeout=2.0,
        )
        current = monotonic()
        cached = _cache.get(key)
        if cached and cached[0] > current:
            _cache.move_to_end(key)
            return cached[1], True
        while _request_times and _request_times[0] <= current - 60.0:
            _request_times.popleft()
        if (
            key in _active or len(_active) >= _MAX_CONCURRENT_REQUESTS
            or current < _cooldown_until or len(_request_times) >= _MAX_REQUESTS_PER_MINUTE
        ):
            return None
        _active.add(key)
        _request_times.append(current)

    try:
        try:
            result = _get_articles(api_key, symbol, first, today, now)
        except requests.Timeout:
            result = (), "Timeout"
        except requests.RequestException:
            result = (), "UpstreamError"
        except (ValueError, RecursionError):
            result = (), "InvalidResponse"

        articles, error = result
        with _state:
            current = monotonic()
            if error == "RateLimited":
                _cooldown_until = current + 60
            ttl = 900 if articles else 180 if error in {"NoUsableNews", "NoNewsResults"} else 60
            _cache[key] = current + ttl, result
            _cache.move_to_end(key)
            if len(_cache) > _MAX_CACHE_ENTRIES:
                _cache.popitem(last=False)
    finally:
        with _state:
            _active.remove(key)
            _state.notify_all()
    return result, False


def get_finnhub_company_news_context(config, *, code: str, market: str) -> str | None:
    """Return dated original links for this report. Failures leave other news available."""
    if scheduled_news_search_only():
        return None
    api_key = (getattr(config, "finnhub_api_key", None) or "").strip()
    display_code = code.strip().upper()
    symbol = _symbol(display_code)
    if market != "us" or not api_key or not is_us_stock_code(symbol):
        return None

    started_at = monotonic()
    try:
        today_now = datetime.now(_US_EASTERN)
        today = today_now.date()
        days = max(1, min(365, int(config.get_effective_news_window_days() or 1)))
        first = today - timedelta(days=days - 1)
        fetched = _fetch_with_cache(api_key, symbol, first, today, today_now)
    except Exception as error:  # noqa: BLE001 - news evidence must not fail the report.
        logger.debug("Finnhub company news could not be read (%s)", type(error).__name__)
        return None
    if fetched is None:
        return None

    (articles, error), cache_hit = fetched
    record_provider_run(
        data_type="news_search",
        provider="finnhub",
        operation="search_stock_news",
        success=bool(articles),
        latency_ms=int((monotonic() - started_at) * 1000),
        error_type=error,
        cache_hit=cache_hit,
        record_count=len(articles),
    )
    if not articles:
        return None

    lines = [f"## {FINNHUB_NEWS_SECTION}（{symbol}/{display_code}）"]
    for index, (published, title, publisher, summary, url) in enumerate(articles, 1):
        lines.append(f"{index}. {title}（Finnhub · {publisher} / {published.isoformat()}）")
        if summary:
            lines.append(f"   摘要：{summary}")
        lines.append(f"   来源：{url}")
    return "\n".join(lines)
