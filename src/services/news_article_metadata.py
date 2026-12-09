"""Read publisher-supplied metadata for an already opened news article."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from urllib.parse import urljoin, urlsplit

import requests
from lxml import etree

from src.services.intelligence_service import IntelligenceService, IntelligenceServiceError
from src.services.report_news_evidence import normalize_report_news_url, public_report_news_url


_MAX_ARTICLE_BYTES = 1024 * 1024
_PUBLISHED_META_KEYS = (
    "article:published_time",
    "og:article:published_time",
    "datepublished",
    "parsely-pub-date",
    "sailthru.date",
    "cxenseparse:recs:publishtime",
    "dc.date.issued",
    "pubdate",
    "publish-date",
    "datecreated",
)


def _clean(value: object, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _schema_articles(value):
    nodes = value if isinstance(value, list) else [value]
    for item in nodes:
        if not isinstance(item, dict):
            continue
        graph = item.get("@graph")
        if isinstance(graph, list):
            yield from (child for child in graph if isinstance(child, dict) and _is_article(child))
        if _is_article(item):
            yield item


def _canonical_identity(url: str) -> tuple:
    host, path, query = normalize_report_news_url(url)
    return host.removeprefix("www."), path, query


def _article_references(item: dict) -> list[str]:
    refs = []
    for field in ("mainEntityOfPage", "url", "@id"):
        reference = item.get(field)
        if isinstance(reference, dict):
            reference = reference.get("@id") or reference.get("url")
        if isinstance(reference, str) and reference.strip():
            refs.append(reference.strip())
    return refs


def _page_article(items: list, url: str) -> dict:
    identity = _canonical_identity(url)
    for item in items:
        references = _article_references(item)
        if references:
            for reference in references:
                target = public_report_news_url(urljoin(url, reference))
                if target and _canonical_identity(target) == identity:
                    return item
        elif len(items) == 1:
            return item
    return {}


def _is_article(item):
    kinds = item.get("@type")
    kinds = kinds if isinstance(kinds, list) else [kinds]
    return any(isinstance(k, str) and (k.endswith("Article") or k == "BlogPosting") for k in kinds)


def _publisher_date(value: str) -> str | None:
    if not value:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:Z|[+-]\d{2}:\d{2})?", value):
            # Some publishers use an XML Schema date with an explicit zone.
            return date.fromisoformat(value[:10]).isoformat()
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.isoformat() if stamp.tzinfo is not None else stamp.date().isoformat()
    except ValueError:
        try:
            stamp = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return stamp.isoformat() if stamp.utcoffset() is not None else None


def _parse_metadata(content: bytes, url: str, encoding: str | None) -> dict | None:
    try:
        root = etree.fromstring(content, etree.HTMLParser(encoding=encoding, no_network=True))
    except (LookupError, ValueError, etree.LxmlError):
        return None
    if root is None:
        return None
    meta = {}
    for tag in root.xpath("//head/meta"):
        key = tag.get("property") or tag.get("name") or tag.get("itemprop") or ""
        if value := tag.get("content"):
            meta.setdefault(key.lower(), value)
    articles = []
    for script in root.xpath('//script[@type="application/ld+json"]')[:20]:
        try:
            articles.extend(_schema_articles(json.loads(script.text or "")))
        except (ValueError, RecursionError):
            continue
    article = _page_article(articles, url)
    meta_date = next((meta[key] for key in _PUBLISHED_META_KEYS if key in meta), "")
    date_value = _clean(article.get("datePublished") or meta_date, 64)
    if not date_value and (article or not articles):
        times = root.xpath('//time[@itemprop="datePublished"]/@datetime')
        if len(set(times)) == 1:
            date_value = _clean(times[0], 64)
    title = _clean(article.get("headline") or meta.get("og:title") or root.findtext(".//title"), 240)
    published = _publisher_date(date_value)
    if not title or not published:
        return None
    publisher = article.get("publisher")
    name = publisher.get("name") if isinstance(publisher, dict) else publisher
    modified = _clean(article.get("dateModified") or meta.get("article:modified_time") or meta.get("datemodified"), 64)
    return {
        "title": title,
        "publisher": _clean(name or meta.get("og:site_name") or urlsplit(url).hostname, 100),
        "summary": _clean(article.get("description") or meta.get("og:description") or meta.get("description"), 500),
        "published_at": published,
        **({"updated_at": _publisher_date(modified) or modified} if modified else {}),
        "url": url,
    }


def get_article_metadata(url: str, *, deadline: float) -> dict | None:
    """Read bounded HTML from one HTTPS article without redirects or session credentials."""
    url = public_report_news_url(url)
    if not url:
        return None
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.port not in (None, 443) or parsed.path in ("", "/"):
        return None
    timeout = min(3.0, deadline - monotonic())
    if timeout <= 0:
        return None
    try:
        with requests.Session() as session:
            session.trust_env = False
            with IntelligenceService._get_with_validated_dns(
                url, session=session, timeout=timeout, stream=True, allow_redirects=False,
                headers={"User-Agent": "daily-stock-analysis-intel/1.0", "Accept": "text/html"},
            ) as response:
                mime = response.headers.get("Content-Type", "").lower().split(";")[0].strip()
                if response.status_code != 200 or mime not in {"text/html", "application/xhtml+xml"}:
                    return None
                body = bytearray()
                for chunk in response.iter_content(chunk_size=8192):
                    if monotonic() >= deadline:
                        return None
                    body.extend(chunk[:_MAX_ARTICLE_BYTES - len(body)])
                    if len(body) >= _MAX_ARTICLE_BYTES:
                        break
                encoding = response.encoding if "charset=" in response.headers.get("Content-Type", "").lower() else None
                return _parse_metadata(bytes(body), url, encoding)
    except (OSError, ValueError, requests.RequestException, IntelligenceServiceError):
        return None
