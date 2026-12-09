# -*- coding: utf-8 -*-
"""Configurable compliant news / intelligence source service."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import socket
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from xml.etree import ElementTree as ET

import requests
from sqlalchemy.exc import IntegrityError

from src.config import Config, get_config
from src.repositories.intelligence_repo import IntelligenceRepository, _MONITORED_SOURCE_TYPES
from src.storage import IntelligenceSource, INTELLIGENCE_ITEM_NULL_SCOPE_VALUE
from src.services.run_diagnostics import sanitize_diagnostic_text

logger = logging.getLogger(__name__)
_ALLOWED_SOURCE_TYPES = {"rss", "atom", "newsnow", *_MONITORED_SOURCE_TYPES}
_ALLOWED_SCOPE_TYPES = {"symbol", "market", "sector"}
_ALLOWED_MARKETS = {"cn", "hk", "us", "jp", "kr", "tw", "global"}
_PRIVATE_HOSTNAMES = {"localhost", "localhost.localdomain"}
_MAX_FEED_BYTES = 2 * 1024 * 1024
_MAX_FEED_REDIRECTS = 5
_UPSTREAM_FETCH_FAILURE_MESSAGE = "fetch failed: upstream request failed"
_REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}
_DISABLE_REQUEST_PROXIES = {"http": None, "https": None}
_DNS_GUARD_LOCK = threading.Lock()
_DNS_GUARD_TLS = threading.local()
_dns_guard_active = 0
_dns_guard_original = None


def _guarded_socket_getaddrinfo(host: Any, port: Any, *args: Any, **inner_kwargs: Any) -> Any:
    with _DNS_GUARD_LOCK:
        original = _dns_guard_original
    if original is None or original is _guarded_socket_getaddrinfo:
        raise IntelligenceServiceError("DNS validation resolver unavailable")
    addrinfos = original(host, port, *args, **inner_kwargs)
    targets = getattr(_DNS_GUARD_TLS, "targets", None)
    if targets and IntelligenceService._normalize_hostname(host) in targets:
        IntelligenceService._validate_addrinfos(addrinfos)
    return addrinfos
_AUTO_FETCH_MIN_INTERVAL_SECONDS = 60 * 60
_MONITOR_INTERVAL = timedelta(minutes=15)
_MONITOR_TRANSIENT_INTERVAL = timedelta(minutes=2)
_MONITOR_POLL_SECONDS = 60
_MONITOR_UNAVAILABLE = {
    "wallstreetcn": "fetch failed: official WallstreetCN feed unavailable",
    "unusual_whales": "fetch failed: official Unusual Whales profile timeline unavailable",
}
_MONITOR_RETRY_AFTER = re.compile(r"; provider retry after ([0-9]{1,7})s\)$")
_WALLSTREETCN_TEMPLATE_SPECS = (
    ("us-stock", "华尔街见闻美股快讯", "us", "华尔街见闻官方美股快讯，仅保存公开标题、简短摘要和原文链接。"),
    ("global", "华尔街见闻全球快讯", "global", "华尔街见闻官方全球快讯，仅保存公开标题、简短摘要和原文链接。"),
)
_WALLSTREETCN_TEMPLATES = tuple({
    "template_id": f"wallstreetcn-{channel}", "name": name, "source_type": "wallstreetcn",
    "url": f"https://wallstreetcn.com/live/{channel}", "scope_type": "market", "market": market, "description": description,
} for channel, name, market, description in _WALLSTREETCN_TEMPLATE_SPECS)
_WALLSTREETCN_CHANNELS = {f"https://wallstreetcn.com/live/{channel}": (channel, market)
                         for channel, _, market, _ in _WALLSTREETCN_TEMPLATE_SPECS}
_UNUSUAL_WHALES_PROFILE = "https://x.com/unusual_whales"
_MONITORED_TEMPLATES = (*_WALLSTREETCN_TEMPLATES, {
    "template_id": "unusual-whales-x", "name": "Unusual Whales (X)", "source_type": "unusual_whales",
    "url": _UNUSUAL_WHALES_PROFILE, "scope_type": "market", "market": "us",
    "description": "通过 FxTwitter 读取 @unusual_whales 官方公开动态，保留原文链接和帖内明确标注的股票代码。",
})
_BUILTIN_SOURCE_TEMPLATES = [
    {
        "template_id": "sec-company-news",
        "name": "SEC Latest Filings",
        "source_type": "rss",
        "url": "https://www.sec.gov/news/pressreleases.rss",
        "scope_type": "market",
        "market": "us",
        "description": "SEC official press release RSS feed for US market evidence.",
    },
    {
        "template_id": "hkex-news",
        "name": "HKEX Market News",
        "source_type": "rss",
        "url": "https://www.hkex.com.hk/Services/RSS-Feeds/News-Releases?sc_lang=en",
        "scope_type": "market",
        "market": "hk",
        "description": "HKEX public news entry for Hong Kong market evidence. Test before enabling.",
    },
    {
        "template_id": "global-marketwatch",
        "name": "MarketWatch Top Stories",
        "source_type": "rss",
        "url": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
        "scope_type": "market",
        "market": "global",
        "description": "Public market news RSS for global market context. Test before enabling.",
    },
]
_NEWSNOW_DEFAULT_SOURCE_DEFS = [
    {
        "template_id": "newsnow-cls-hot",
        "name": "NewsNow 财联社热门",
        "source_id": "cls-hot",
        "market": "cn",
        "description": "NewsNow 财联社热门财经资讯，适合 A 股大盘和题材热点。",
    },
    {
        "template_id": "newsnow-xueqiu-hotstock",
        "name": "NewsNow 雪球热门股票",
        "source_id": "xueqiu-hotstock",
        "market": "cn",
        "description": "NewsNow 雪球热门股票，适合捕捉 A 股和港美股散户关注度。",
    },
    {
        "template_id": "newsnow-wallstreetcn-quick",
        "name": "NewsNow 华尔街见闻快讯",
        "source_id": "wallstreetcn-quick",
        "market": "cn",
        "description": "NewsNow 华尔街见闻快讯，适合宏观、商品和市场事件上下文。",
    },
    {
        "template_id": "newsnow-jin10",
        "name": "NewsNow 金十数据",
        "source_id": "jin10",
        "market": "global",
        "description": "NewsNow 金十数据实时财经消息，适合全球宏观和外盘事件。",
    },
    {
        "template_id": "newsnow-gelonghui",
        "name": "NewsNow 格隆汇事件",
        "source_id": "gelonghui",
        "market": "hk",
        "description": "NewsNow 格隆汇事件资讯，适合港股和中概股市场上下文。",
    },
]


class IntelligenceServiceError(ValueError):
    """User-facing validation error for intelligence operations."""


@dataclass(frozen=True)
class FeedEntry:
    title: str
    summary: str
    url: str
    source: str
    published_at: Optional[datetime]
    raw_payload: Dict[str, Any]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _monitor_failure(source_type: str, exc: Exception) -> IntelligenceServiceError:
    message = _MONITOR_UNAVAILABLE[source_type]
    status = getattr(exc, "status_code", None)
    status = status if type(status) is int and 400 <= status <= 599 else None
    reason = getattr(exc, "reason", None)
    retry_after = getattr(exc, "retry_after_seconds", None)
    if status == 429 or reason == "rate_limited":
        classification = "rate limited"
    elif status in {401, 403} or reason == "restricted":
        classification = "access restricted"
    elif (status in {404, 408, 425} or (status is not None and status >= 500)
          or (status is None and reason in ("timeout", "network_error", "transport"))):
        classification = "transient upstream error"
    elif reason in ("invalid_response", "read_limit"):
        classification = "invalid upstream response"
    elif reason in ("unsupported", "invalid_request"):
        classification = "unsupported request"
    else:
        classification = "upstream error"
    status_text = f"; HTTP {status}" if status else ""
    retry_text = f"; provider retry after {retry_after}s" if type(retry_after) is int and 0 < retry_after <= 9_999_999 else ""
    return IntelligenceServiceError(f"{message} ({classification}{status_text}{retry_text})")


def _monitor_interval(source: IntelligenceSource, *, scheduled: bool) -> timedelta:
    interval = _MONITOR_INTERVAL if scheduled else timedelta()
    if source.last_status != "failed" or not (error := source.last_error):
        return interval
    message = _MONITOR_UNAVAILABLE[source.source_type]
    if scheduled and (error == message or error.startswith(f"{message} (transient upstream error")):
        interval = _MONITOR_TRANSIENT_INTERVAL
    if error.startswith((f"{message} (rate limited", f"{message} (access restricted")):
        interval = max(interval, _MONITOR_INTERVAL)
    if error.startswith(f"{message} (") and (delay := _MONITOR_RETRY_AFTER.search(error)):
        interval = max(interval, timedelta(seconds=int(delay[1])))
    return interval


class IntelligenceService:
    """Fetch, validate, persist and query configurable intelligence sources."""

    _auto_fetch_lock = threading.Lock()
    _auto_fetch_condition = threading.Condition(_auto_fetch_lock)
    _auto_fetch_in_progress = False
    _auto_fetch_last_run_at: Optional[datetime] = None
    _auto_fetch_last_result: Optional[Dict[str, Any]] = None

    def __init__(
        self,
        repository: Optional[IntelligenceRepository] = None,
        config: Optional[Config] = None,
    ):
        self.repo = repository or IntelligenceRepository()
        self.config = config or get_config()

    @classmethod
    def reset_auto_fetch_state(cls) -> None:
        with cls._auto_fetch_condition:
            cls._auto_fetch_in_progress = False
            cls._auto_fetch_last_run_at = None
            cls._auto_fetch_last_result = None
            cls._auto_fetch_condition.notify_all()

    def create_source(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        fields = self._normalize_source_fields(payload)
        if fields["source_type"] not in _MONITORED_SOURCE_TYPES:
            self._validate_url(fields["url"])
        try:
            return self._source_to_dict(self.repo.create_source(fields))
        except IntegrityError as exc:
            raise IntelligenceServiceError(f"intelligence source name already exists: {fields['name']}") from exc

    def list_sources(self, **filters: Any) -> Dict[str, Any]:
        rows, total = self.repo.list_sources(**filters)
        return {
            "items": [self._source_to_dict(row) for row in rows],
            "total": total,
            "page": max(1, int(filters.get("page") or 1)),
            "page_size": max(1, min(int(filters.get("page_size") or 50), 100)),
        }

    def list_source_templates(self, **filters: Any) -> Dict[str, Any]:
        market = str(filters.get("market") or "").strip().lower()
        source_type = str(filters.get("source_type") or "").strip().lower()
        templates = []
        for template in self._builtin_source_templates():
            if market and template["market"] != market:
                continue
            if source_type and template["source_type"] != source_type:
                continue
            templates.append(dict(template))
        return {"items": templates, "total": len(templates)}

    def create_source_from_template(self, template_id: str, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        selected = next(
            (dict(template) for template in self._builtin_source_templates() if template["template_id"] == template_id),
            None,
        )
        if selected is None:
            raise IntelligenceServiceError(f"Intelligence source template not found: {template_id}")
        payload = {key: value for key, value in selected.items() if key != "template_id"}
        payload.update({key: value for key, value in (overrides or {}).items() if value is not None})
        return self.create_source(payload)

    def create_default_sources(self, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        request_fields = dict(overrides or {})
        request_fields.setdefault("enabled", False)
        created_count = 0
        items = []
        for template in self._builtin_source_templates(include_monitored=False):
            payload = {key: value for key, value in template.items() if key != "template_id"}
            payload.update({key: value for key, value in request_fields.items() if value is not None})
            existing = self.repo.get_source_by_name(str(payload["name"]))
            if existing is not None:
                items.append({"created": False, "source": self._source_to_dict(existing)})
                continue
            source = self.create_source(payload)
            created_count += 1
            items.append({"created": True, "source": source})
        return {"items": items, "created_count": created_count, "total": len(items)}

    def ensure_default_sources_enabled(self) -> Dict[str, Any]:
        """Create missing built-in sources and enable existing built-ins for auto mode."""
        created_count = 0
        enabled_count = 0
        errors = []
        templates = self._builtin_source_templates(include_monitored=False)
        for template in templates:
            name = str(template["name"])
            try:
                existing = self.repo.get_source_by_name(name)
                if existing is not None:
                    if not existing.enabled:
                        self.repo.update_source_enabled(existing.id, True)
                        enabled_count += 1
                    continue
                payload = {key: value for key, value in template.items() if key != "template_id"}
                payload["enabled"] = True
                self.create_source(payload)
                created_count += 1
            except Exception as exc:
                errors.append({"source": name, "error": self._sanitize_error(exc)})
        return {
            "created_count": created_count,
            "enabled_count": enabled_count,
            "error_count": len(errors),
            "errors": errors,
            "total": len(templates),
        }

    def list_items(self, **filters: Any) -> Dict[str, Any]:
        rows, total = self.repo.list_items(**filters)
        return {
            "items": [self._item_to_dict(row) for row in rows],
            "total": total,
            "page": max(1, int(filters.get("page") or 1)),
            "page_size": max(1, min(int(filters.get("page_size") or 50), 100)),
        }

    def test_source(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        fields = self._normalize_source_fields(payload)
        entries = self._fetch_feed_entries(fields, limit=min(5, self.config.news_intel_max_items_per_source))
        return {
            "ok": True,
            "source": self._redact_source_fields(fields),
            "fetched_count": len(entries),
            "sample_items": [self._feed_entry_to_dict(entry) for entry in entries[:5]],
        }

    def fetch_source(self, source_id: int, *, dry_run: bool = False, respect_monitor_interval: bool = False) -> Dict[str, Any]:
        source = self.repo.get_source(source_id)
        if source is None:
            raise IntelligenceServiceError(f"Intelligence source not found: {source_id}")
        if not source.enabled:
            raise IntelligenceServiceError(f"Intelligence source is disabled: {source_id}")
        monitored = source.source_type in _MONITORED_SOURCE_TYPES
        now = _utc_now() if monitored else datetime.now()
        if monitored and not dry_run and not self.repo.claim_monitored_fetch(
            source, now=now, interval=_monitor_interval(source, scheduled=respect_monitor_interval),
        ):
            return {"ok": True, "source_id": source.id, "skipped": True, "reason": "not_due_or_in_flight", "saved_count": 0}
        try:
            entries = self._fetch_feed_entries(self._source_to_fields(source), limit=self.config.news_intel_max_items_per_source)
            fetched_at = _utc_now() if monitored else now
            item_fields = [self._entry_to_item_fields(entry, source, fetched_at) for entry in entries]
            saved = 0 if dry_run else self.repo.upsert_items(item_fields)
            deleted = 0 if dry_run else self.repo.apply_retention(self.config.news_intel_retention_days)
            if not dry_run:
                if monitored:
                    self.repo.finish_monitored_fetch(source.id, claimed_at=now, now=fetched_at)
                else:
                    self.repo.update_source_status(source.id, status="success", error=None, fetched_at=now)
            return {
                "ok": True,
                "source_id": source.id,
                "fetched_count": len(entries),
                "saved_count": saved,
                "retention_deleted": deleted,
                "dry_run": dry_run,
                "sample_items": [self._feed_entry_to_dict(entry) for entry in entries[:5]],
            }
        except Exception as exc:
            error = self._sanitize_error(exc)
            if not dry_run:
                if monitored:
                    self.repo.finish_monitored_fetch(source.id, claimed_at=now, now=_utc_now(), error=error)
                else:
                    self.repo.update_source_status(source.id, status="failed", error=error)
            logger.warning("Intelligence source fetch failed id=%s name=%s: %s", source.id, source.name, error)
            raise

    def fetch_enabled_sources(self) -> Dict[str, Any]:
        rows, total = self.repo.list_sources(enabled=True, page=1, page_size=100)
        results = []
        page = 1
        source_count = 0
        while True:
            for row in rows:
                source_count += 1
                try:
                    results.append(self.fetch_source(row.id, respect_monitor_interval=True) if row.source_type in _MONITORED_SOURCE_TYPES
                                   else self.fetch_source(row.id))
                except Exception as exc:
                    results.append({"ok": False, "source_id": row.id, "error": self._sanitize_error(exc)})
            if source_count >= total:
                break
            page += 1
            rows, _ = self.repo.list_sources(enabled=True, page=page, page_size=100)
            if not rows:
                break
        return {
            "ok": True,
            "source_count": source_count,
            "results": results,
            "saved_count": sum(int(item.get("saved_count") or 0) for item in results),
        }

    def refresh_auto_sources(self, *, force: bool = False) -> Dict[str, Any]:
        """Fail-open runtime refresh for opt-in local intelligence evidence."""
        if not getattr(self.config, "news_intel_auto_fetch_enabled", False):
            return {"ok": True, "skipped": True, "reason": "disabled"}

        now = datetime.now()
        cls = type(self)
        with cls._auto_fetch_condition:
            waited_for_in_progress = False
            while cls._auto_fetch_in_progress:
                waited_for_in_progress = True
                cls._auto_fetch_condition.wait()
            if waited_for_in_progress and cls._auto_fetch_last_result is not None:
                return dict(cls._auto_fetch_last_result)
            if (
                not force
                and cls._auto_fetch_last_run_at is not None
                and (now - cls._auto_fetch_last_run_at).total_seconds() < _AUTO_FETCH_MIN_INTERVAL_SECONDS
            ):
                return {"ok": True, "skipped": True, "reason": "cooldown"}
            cls._auto_fetch_in_progress = True

        result: Dict[str, Any]
        try:
            bootstrap = self.ensure_default_sources_enabled()
            fetch = self.fetch_enabled_sources()
            result = {
                "ok": True,
                "skipped": False,
                "bootstrap": bootstrap,
                "fetch": fetch,
                "saved_count": int(fetch.get("saved_count") or 0),
            }
            logger.info(
                "Intelligence auto fetch completed: sources=%s saved=%s created=%s enabled=%s errors=%s",
                fetch.get("source_count"),
                result["saved_count"],
                bootstrap.get("created_count"),
                bootstrap.get("enabled_count"),
                bootstrap.get("error_count"),
            )
        except Exception as exc:
            error = self._sanitize_error(exc)
            logger.warning("Intelligence auto fetch failed (fail-open): %s", error)
            result = {"ok": False, "skipped": False, "error": error}
        finally:
            with cls._auto_fetch_condition:
                cls._auto_fetch_last_run_at = datetime.now()
                cls._auto_fetch_last_result = dict(result)
                cls._auto_fetch_in_progress = False
                cls._auto_fetch_condition.notify_all()
        return result

    def refresh_due_monitored_sources(self) -> Dict[str, Any]:
        """Monitor the configured built-in feeds without an active report or browser."""
        if not getattr(self.config, "news_intel_auto_fetch_enabled", False):
            return {"fetched_count": 0, "saved_count": 0, "error_count": 0}
        result = {"fetched_count": 0, "saved_count": 0, "error_count": 0}
        for template in _MONITORED_TEMPLATES:
            name = template["name"]
            try:
                source = self.repo.get_source_by_name(name)
                if source is None:
                    try:
                        payload = {k: v for k, v in template.items() if k != "template_id"}
                        self.create_source(payload)
                    except IntelligenceServiceError:
                        if self.repo.get_source_by_name(name) is None:
                            raise
                    source = self.repo.get_source_by_name(name)
                if source is None or not source.enabled:
                    continue
                if (source.source_type, source.url, source.scope_type, source.market) != (
                    template["source_type"], template["url"], "market", template["market"],
                ) or source.scope_value:
                    raise IntelligenceServiceError("built-in monitored source conflicts with an existing source name")
                fetched = self.fetch_source(source.id, respect_monitor_interval=True)
                if not fetched.get("skipped"):
                    result["fetched_count"] += 1
                    result["saved_count"] += int(fetched.get("saved_count") or 0)
            except Exception as exc:
                result["error_count"] += 1
                logger.warning("News monitor failed for %s (%s)", template["template_id"], type(exc).__name__)
        if any(result.values()):
            logger.info("News monitor completed: sources=%s saved=%s errors=%s", *result.values())
        return result

    def _normalize_source_fields(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        url = str(payload.get("url") or "").strip()
        source_type = str(payload.get("source_type") or "rss").strip().lower()
        scope_type = str(payload.get("scope_type") or "market").strip().lower()
        scope_value = str(payload.get("scope_value") or "").strip() or None
        market = str(payload.get("market") or "cn").strip().lower()
        enabled = bool(payload.get("enabled", True))
        description = str(payload.get("description") or "").strip() or None
        if not name:
            raise IntelligenceServiceError("source name is required")
        if not url:
            raise IntelligenceServiceError("source url is required")
        if source_type not in _ALLOWED_SOURCE_TYPES:
            raise IntelligenceServiceError(f"unsupported source_type: {source_type}")
        if scope_type not in _ALLOWED_SCOPE_TYPES:
            raise IntelligenceServiceError(f"unsupported scope_type: {scope_type}")
        if scope_type in {"symbol", "sector"} and not scope_value:
            raise IntelligenceServiceError(f"scope_value is required when scope_type={scope_type}")
        if market not in _ALLOWED_MARKETS:
            raise IntelligenceServiceError(f"unsupported market: {market}")
        if source_type == "wallstreetcn":
            self._wallstreetcn_channel(url, market, scope_type, scope_value)
        elif source_type == "unusual_whales":
            self._validate_unusual_whales_source(url, market, scope_type, scope_value)
        return {
            "name": name[:100],
            "source_type": source_type,
            "url": url,
            "enabled": enabled,
            "scope_type": scope_type,
            "scope_value": scope_value[:64] if scope_value else None,
            "market": market,
            "description": description,
        }

    def _validate_url(self, raw_url: str, *, allow_no_url: bool = False) -> None:
        if allow_no_url and raw_url.startswith("no-url:intel:"):
            return
        parsed = urlparse(raw_url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise IntelligenceServiceError("source url must be an absolute http(s) URL")
        if parsed.username or parsed.password:
            raise IntelligenceServiceError("source url must not contain credentials")
        hostname = (parsed.hostname or "").strip().lower().rstrip(".")
        if not hostname:
            raise IntelligenceServiceError("source url host is required")
        if hostname in _PRIVATE_HOSTNAMES or hostname.endswith(".local"):
            raise IntelligenceServiceError("source url host is not allowed")
        has_public_address = False
        try:
            ip = ipaddress.ip_address(hostname)
        except ValueError:
            ip = None
        if ip is not None:
            if self._is_blocked_ip(ip):
                raise IntelligenceServiceError("source url must not target private or local network addresses")
            return
        try:
            addr_infos = socket.getaddrinfo(hostname, None)
        except OSError as exc:
            raise IntelligenceServiceError(f"source url host DNS resolution failed: {hostname}") from exc
        if not addr_infos:
            raise IntelligenceServiceError(f"source url host DNS resolution failed: {hostname}")
        for info in addr_infos:
            try:
                ip = ipaddress.ip_address(info[4][0])
            except (IndexError, ValueError):
                continue
            if self._is_blocked_ip(ip):
                raise IntelligenceServiceError("source url must not target private or local network addresses")
            has_public_address = True
        if not has_public_address:
            raise IntelligenceServiceError(f"source url host DNS resolution failed: {hostname}")

    @staticmethod
    def _is_blocked_ip(ip: ipaddress._BaseAddress) -> bool:
        return (
            not ip.is_global
            or ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
        )

    def _fetch_feed_entries(self, fields: Dict[str, Any], *, limit: int) -> List[FeedEntry]:
        if fields["source_type"] == "newsnow":
            return self._fetch_newsnow_entries(fields, limit=limit)
        if fields["source_type"] == "wallstreetcn":
            return self._fetch_wallstreetcn_entries(fields, limit=limit)
        if fields["source_type"] == "unusual_whales":
            return self._fetch_unusual_whales_entries(fields, limit=limit)

        timeout = max(1, min(float(self.config.news_intel_fetch_timeout_sec), 30.0))
        headers = {"User-Agent": "daily-stock-analysis-intel/1.0"}
        self._validate_url(fields["url"])
        request_url = fields["url"]
        response = None
        try:
            for _ in range(_MAX_FEED_REDIRECTS + 1):
                response = self._get_with_validated_dns(
                    request_url,
                    timeout=timeout,
                    headers=headers,
                    allow_redirects=False,
                    stream=True,
                )
                status_code = int(getattr(response, "status_code", 200))
                if status_code in _REDIRECT_STATUS_CODES:
                    location = getattr(response, "headers", {}).get("Location")
                    if not location:
                        raise IntelligenceServiceError("feed redirect missing Location header")
                    response.close()
                    request_url = urljoin(request_url, location)
                    self._validate_url(request_url)
                    continue
                response.raise_for_status()
                break
            else:
                raise IntelligenceServiceError(f"feed redirect chain exceeds {_MAX_FEED_REDIRECTS}")

            self._validate_url(response.url or request_url)

            if hasattr(response, "iter_content") and callable(response.iter_content):
                chunks = []
                total = 0
                for chunk in response.iter_content(chunk_size=8192):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > _MAX_FEED_BYTES:
                        raise IntelligenceServiceError("feed response is too large")
                    chunks.append(chunk)
                content = b"".join(chunks)
            else:
                content = response.content[: _MAX_FEED_BYTES + 1]
                if len(content) > _MAX_FEED_BYTES:
                    raise IntelligenceServiceError("feed response is too large")
            return self._parse_feed(content, source_name=fields["name"], limit=limit)
        except IntelligenceServiceError:
            raise
        except Exception as exc:
            raise IntelligenceServiceError(_UPSTREAM_FETCH_FAILURE_MESSAGE) from exc
        finally:
            if response is not None:
                response.close()

    @staticmethod
    def _wallstreetcn_channel(url: str, market: str, scope_type: str, scope_value: Optional[str]) -> str:
        match = _WALLSTREETCN_CHANNELS.get(url)
        if not match or market != match[1] or scope_type != "market" or scope_value:
            raise IntelligenceServiceError("WallstreetCN sources must use an official channel URL and its market scope")
        return match[0]

    def _fetch_wallstreetcn_entries(self, fields: Dict[str, Any], *, limit: int) -> List[FeedEntry]:
        from src.services.wallstreetcn_news import WallstreetCNNewsError, fetch_wallstreetcn_news

        channel = self._wallstreetcn_channel(fields["url"], fields["market"], fields["scope_type"], fields["scope_value"])
        try:
            records = fetch_wallstreetcn_news(channel, limit=limit)
        except WallstreetCNNewsError as exc:
            raise _monitor_failure("wallstreetcn", exc) from exc
        return [FeedEntry(record.title, record.summary, record.url, fields["name"],
                          record.published_at.astimezone(timezone.utc).replace(tzinfo=None),
                          {"source": "wallstreetcn", "item_id": record.item_id, "channel": record.channel}) for record in records]

    @staticmethod
    def _validate_unusual_whales_source(url: str, market: str, scope_type: str, scope_value: Optional[str]) -> None:
        if url != _UNUSUAL_WHALES_PROFILE or market != "us" or scope_type != "market" or scope_value:
            raise IntelligenceServiceError("Unusual Whales sources must use the official X profile URL and US market scope")

    def _fetch_unusual_whales_entries(self, fields: Dict[str, Any], *, limit: int) -> List[FeedEntry]:
        from src.services.unusual_whales_social import UnusualWhalesSocialError, fetch_unusual_whales_posts

        self._validate_unusual_whales_source(fields["url"], fields["market"], fields["scope_type"], fields["scope_value"])
        try:
            records = fetch_unusual_whales_posts(limit=limit)
        except UnusualWhalesSocialError as exc:
            raise _monitor_failure("unusual_whales", exc) from exc
        return [FeedEntry(record.title, record.summary, record.url, fields["name"],
                          record.published_at.astimezone(timezone.utc).replace(tzinfo=None),
                          {"source": "unusual_whales", "post_id": record.post_id, "symbols": list(record.symbols)}) for record in records]

    def _fetch_newsnow_entries(self, fields: Dict[str, Any], *, limit: int) -> List[FeedEntry]:
        timeout = max(1, min(float(self.config.news_intel_fetch_timeout_sec), 30.0))
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 daily-stock-analysis-intel/1.0"
            ),
            "Accept": "application/json",
        }
        self._validate_url(fields["url"])
        response = None
        try:
            response = self._get_with_validated_dns(
                fields["url"],
                timeout=timeout,
                headers=headers,
                allow_redirects=False,
                stream=True,
            )
            status_code = int(getattr(response, "status_code", 200))
            if status_code in _REDIRECT_STATUS_CODES:
                raise IntelligenceServiceError("NewsNow API redirects are not followed")
            response.raise_for_status()
            self._validate_url(response.url or fields["url"])

            content = self._read_limited_response(response)
            try:
                payload = json.loads(content.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise IntelligenceServiceError(f"invalid NewsNow JSON response: {exc}") from exc
            return self._parse_newsnow_payload(payload, source_name=fields["name"], limit=limit)
        except IntelligenceServiceError:
            raise
        except Exception as exc:
            raise IntelligenceServiceError(_UPSTREAM_FETCH_FAILURE_MESSAGE) from exc
        finally:
            if response is not None:
                response.close()

    def _read_limited_response(self, response: requests.Response) -> bytes:
        if hasattr(response, "iter_content") and callable(response.iter_content):
            chunks = []
            total = 0
            for chunk in response.iter_content(chunk_size=8192):
                if not chunk:
                    continue
                total += len(chunk)
                if total > _MAX_FEED_BYTES:
                    raise IntelligenceServiceError("feed response is too large")
                chunks.append(chunk)
            return b"".join(chunks)
        content = response.content[: _MAX_FEED_BYTES + 1]
        if len(content) > _MAX_FEED_BYTES:
            raise IntelligenceServiceError("feed response is too large")
        return content

    @classmethod
    def _get_with_validated_dns(
        cls, raw_url: str, *, session: Optional[requests.Session] = None, **kwargs: Any
    ) -> requests.Response:
        global _dns_guard_active, _dns_guard_original

        parsed = urlparse(raw_url)
        target_hostname = cls._normalize_hostname(parsed.hostname)
        request_kwargs = dict(kwargs)
        request_kwargs.setdefault("proxies", _DISABLE_REQUEST_PROXIES)
        get = session.get if session is not None else requests.get

        targets = getattr(_DNS_GUARD_TLS, "targets", None)
        if targets is None:
            targets = []
            _DNS_GUARD_TLS.targets = targets

        with _DNS_GUARD_LOCK:
            if _dns_guard_active == 0:
                _dns_guard_original = socket.getaddrinfo
                socket.getaddrinfo = _guarded_socket_getaddrinfo
            _dns_guard_active += 1
        targets.append(target_hostname)
        try:
            return get(raw_url, **request_kwargs)
        finally:
            targets.pop()
            with _DNS_GUARD_LOCK:
                _dns_guard_active -= 1
                if _dns_guard_active == 0:
                    if _dns_guard_original is not None:
                        socket.getaddrinfo = _dns_guard_original
                    _dns_guard_original = None

    @staticmethod
    def _normalize_hostname(hostname: Any) -> str:
        if isinstance(hostname, bytes):
            hostname = hostname.decode("ascii", errors="ignore")
        normalized = str(hostname or "").strip().lower().rstrip(".")
        try:
            return normalized.encode("idna").decode("ascii")
        except UnicodeError:
            return normalized

    @staticmethod
    def _validate_addrinfos(addr_infos: Any) -> None:
        for info in addr_infos or []:
            try:
                ip = ipaddress.ip_address(info[4][0])
            except (IndexError, TypeError, ValueError):
                continue
            if IntelligenceService._is_blocked_ip(ip):
                raise IntelligenceServiceError("source url must not target private or local network addresses")

    def _parse_feed(self, content: bytes, *, source_name: str, limit: int) -> List[FeedEntry]:
        try:
            root = ET.fromstring(content)
        except ET.ParseError as exc:
            raise IntelligenceServiceError(f"invalid RSS/Atom feed: {exc}") from exc
        tag = self._strip_ns(root.tag).lower()
        if tag == "rss":
            nodes = root.findall("./channel/item")
            return [entry for entry in (self._parse_rss_item(node, source_name) for node in nodes[:limit]) if entry]
        if tag == "feed":
            nodes = root.findall("./{*}entry") or root.findall("./entry")
            return [entry for entry in (self._parse_atom_entry(node, source_name) for node in nodes[:limit]) if entry]
        raise IntelligenceServiceError("unsupported feed format; expected RSS or Atom")

    def _parse_newsnow_payload(self, payload: Any, *, source_name: str, limit: int) -> List[FeedEntry]:
        if not isinstance(payload, dict):
            raise IntelligenceServiceError("invalid NewsNow response: expected object")
        items = payload.get("items")
        if not isinstance(items, list):
            raise IntelligenceServiceError("invalid NewsNow response: missing items")
        entries = []
        for item in items[:limit]:
            if not isinstance(item, dict):
                continue
            extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
            published_raw = item.get("pubDate") or extra.get("date")
            entries.append(self._build_entry(
                str(item.get("title") or ""),
                str(extra.get("info") or extra.get("hover") or ""),
                str(item.get("url") or item.get("mobileUrl") or ""),
                source_name,
                self._parse_datetime_or_timestamp(published_raw),
            ))
        return [entry for entry in entries if entry]

    def _parse_rss_item(self, node: ET.Element, source_name: str) -> Optional[FeedEntry]:
        return self._build_entry(
            self._text(node, "title"),
            self._text(node, "description") or self._text(node, "summary"),
            self._text(node, "link"),
            source_name,
            self._parse_datetime(self._text(node, "pubDate") or self._text(node, "published")),
        )

    def _parse_atom_entry(self, node: ET.Element, source_name: str) -> Optional[FeedEntry]:
        url = ""
        for link in node.findall("./{*}link") or node.findall("./link"):
            if (link.attrib.get("rel") or "alternate").lower() == "alternate" and link.attrib.get("href"):
                url = link.attrib["href"].strip()
                break
        return self._build_entry(
            self._text(node, "title"),
            self._text(node, "summary") or self._text(node, "content"),
            url,
            source_name,
            self._parse_datetime(self._text(node, "published") or self._text(node, "updated")),
        )

    def _build_entry(self, title: str, summary: str, url: str, source_name: str, published_at: Optional[datetime]) -> Optional[FeedEntry]:
        title = self._clean_text(title)[:300]
        summary = self._clean_text(summary)[:2000]
        url = url.strip()
        if not title and not url:
            return None
        if url:
            try:
                self._validate_url(url, allow_no_url=True)
            except IntelligenceServiceError:
                return None
            url_key = url
        else:
            digest = hashlib.sha256(f"{source_name}|{title}|{published_at}".encode("utf-8")).hexdigest()[:24]
            url_key = f"no-url:intel:{digest}"
        return FeedEntry(title or url_key, summary, url_key, source_name, published_at, {"source": source_name})

    def _entry_to_item_fields(self, entry: FeedEntry, source: IntelligenceSource, now: datetime) -> Dict[str, Any]:
        return {
            "source_id": source.id,
            "source_name": source.name,
            "source_type": source.source_type,
            "title": entry.title,
            "summary": entry.summary,
            "url": entry.url,
            "source": entry.source,
            "published_at": entry.published_at,
            "fetched_at": now,
            "scope_type": source.scope_type,
            "scope_value": source.scope_value,
            "market": source.market,
            "raw_payload": json.dumps(entry.raw_payload, ensure_ascii=False),
        }

    @staticmethod
    def _source_to_fields(source: IntelligenceSource) -> Dict[str, Any]:
        return {
            "name": source.name,
            "source_type": source.source_type,
            "url": source.url,
            "enabled": source.enabled,
            "scope_type": source.scope_type,
            "scope_value": source.scope_value,
            "market": source.market,
            "description": source.description,
        }

    @staticmethod
    def _source_to_dict(source: IntelligenceSource) -> Dict[str, Any]:
        return {
            "id": source.id,
            "name": source.name,
            "source_type": source.source_type,
            "url": source.url,
            "enabled": bool(source.enabled),
            "scope_type": source.scope_type,
            "scope_value": source.scope_value,
            "market": source.market,
            "description": source.description,
            "last_status": source.last_status,
            "last_error": source.last_error,
            "last_fetched_at": IntelligenceService._iso(source.last_fetched_at, utc=source.source_type in _MONITORED_SOURCE_TYPES),
            "created_at": IntelligenceService._iso(source.created_at),
            "updated_at": IntelligenceService._iso(source.updated_at),
        }

    @staticmethod
    def _item_to_dict(item: Any) -> Dict[str, Any]:
        return {
            "id": item.id,
            "source_id": item.source_id,
            "source_name": item.source_name,
            "source_type": item.source_type,
            "title": item.title,
            "summary": item.summary,
            "url": item.url,
            "source": item.source,
            "published_at": IntelligenceService._iso(item.published_at, utc=item.source_type in _MONITORED_SOURCE_TYPES),
            "fetched_at": IntelligenceService._iso(item.fetched_at, utc=item.source_type in _MONITORED_SOURCE_TYPES),
            "scope_type": item.scope_type,
            "scope_value": None if (
                item.scope_type == "market" and item.scope_value == INTELLIGENCE_ITEM_NULL_SCOPE_VALUE
            ) else item.scope_value,
            "market": item.market,
            "symbols": IntelligenceService._verified_symbols(item),
        }

    @staticmethod
    def _verified_symbols(item: Any) -> List[str]:
        if item.source_type != "unusual_whales" or not item.raw_payload:
            return []
        try:
            payload = json.loads(item.raw_payload)
        except (TypeError, ValueError):
            return []
        symbols = payload.get("symbols") if isinstance(payload, dict) and payload.get("source") == "unusual_whales" else None
        if not isinstance(symbols, list) or len(symbols) > 20:
            return []
        return [symbol for symbol in symbols if isinstance(symbol, str) and re.fullmatch(r"[A-Z][A-Z0-9]{0,5}(?:[.-][A-Z]{1,2})?", symbol)]

    @staticmethod
    def _feed_entry_to_dict(entry: FeedEntry) -> Dict[str, Any]:
        return {
            "title": entry.title,
            "summary": entry.summary,
            "url": entry.url,
            "source": entry.source,
            "published_at": IntelligenceService._iso(entry.published_at, utc=entry.raw_payload.get("source") in _MONITORED_SOURCE_TYPES),
        }

    @staticmethod
    def _redact_source_fields(fields: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in fields.items() if k not in {"headers", "token", "api_key"}}

    @staticmethod
    def _sanitize_error(exc: Exception) -> str:
        return sanitize_diagnostic_text(str(exc), max_length=500) or "internal intelligence service error"

    @staticmethod
    def _strip_ns(tag: str) -> str:
        return tag.rsplit("}", 1)[-1] if "}" in tag else tag

    @classmethod
    def _text(cls, node: ET.Element, name: str) -> str:
        found = node.find(f"./{{*}}{name}")
        if found is None:
            found = node.find(f"./{name}")
        return "" if found is None or found.text is None else found.text.strip()

    @staticmethod
    def _clean_text(value: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", value or "")).strip()

    @staticmethod
    def _parse_datetime(value: str) -> Optional[datetime]:
        raw = (value or "").strip()
        if not raw:
            return None
        try:
            parsed = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                return None
        if parsed.tzinfo is not None and parsed.utcoffset() is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed

    @classmethod
    def _parse_datetime_or_timestamp(cls, value: Any) -> Optional[datetime]:
        if isinstance(value, (int, float)):
            timestamp = float(value)
            if timestamp > 10_000_000_000:
                timestamp = timestamp / 1000
            try:
                return datetime.fromtimestamp(timestamp, tz=timezone.utc).replace(tzinfo=None)
            except (OSError, OverflowError, ValueError):
                return None
        raw = str(value or "").strip()
        if raw.isdigit():
            return cls._parse_datetime_or_timestamp(float(raw))
        return cls._parse_datetime(raw)

    def _builtin_source_templates(self, *, include_monitored: bool = True) -> List[Dict[str, Any]]:
        templates = [dict(template) for template in _BUILTIN_SOURCE_TEMPLATES]
        if include_monitored:
            templates.extend(dict(template) for template in _MONITORED_TEMPLATES)
        for item in _NEWSNOW_DEFAULT_SOURCE_DEFS:
            templates.append({
                "template_id": item["template_id"],
                "name": item["name"],
                "source_type": "newsnow",
                "url": self._build_newsnow_url(item["source_id"]),
                "scope_type": "market",
                "market": item["market"],
                "description": item["description"],
            })
        return templates

    def _build_newsnow_url(self, source_id: str) -> str:
        base_url = (self.config.newsnow_base_url or "https://newsnow.busiyi.world").strip().rstrip("/")
        parsed = urlparse(f"{base_url}/api/s")
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        query["id"] = source_id
        return urlunparse(parsed._replace(query=urlencode(query)))


    @staticmethod
    def _iso(value: Optional[datetime], *, utc: bool = False) -> Optional[str]:
        if value and utc and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat() if value else None


async def run_news_monitor_worker() -> None:
    while True:
        try:
            config = get_config()
            if getattr(config, "news_intel_auto_fetch_enabled", False):
                await asyncio.to_thread(lambda: IntelligenceService(config=config).refresh_due_monitored_sources())
        except Exception as exc:
            logger.warning("News monitor worker tick failed (%s)", type(exc).__name__)
        await asyncio.sleep(_MONITOR_POLL_SECONDS)
