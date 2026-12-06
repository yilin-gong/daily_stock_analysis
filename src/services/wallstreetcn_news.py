"""Read headline metadata from the public WallstreetCN live channels."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit

import httpx

_API = "https://api-one-wscn.awtmt.com/apiv1/content/lives"
_CHANNELS = {"us-stock": "us-stock-channel", "global": "global-channel"}
_MAX_ITEMS = 50
_GLOBAL_PAGE_ITEMS = 20
_RECOVERY_PAGE_ITEMS = 12
_REQUEST_BUDGET = 8.0
_MAX_BODY = 512 * 1024
_EARLIEST = datetime(2000, 1, 1, tzinfo=timezone.utc)
_TAGS = re.compile(r"</?[A-Za-z][^>]*>")
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HEADERS = {"Accept": "application/json", "Accept-Encoding": "identity",
            "User-Agent": "DailyStockAnalysis News Reader (https://github.com/ZhuLinsen/daily_stock_analysis)"}


class WallstreetCNNewsError(ValueError):
    """The public feed is unavailable or returned an unexpected response."""

    def __init__(self, message: str, *, reason: str = "invalid_response", status_code: int | None = None,
                 retry_after_seconds: int | None = None):
        super().__init__(message)
        self.reason = reason
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds

    @property
    def retryable(self) -> bool:
        if self.retry_after_seconds is not None:
            return False
        status = self.status_code
        return (self.reason in {"timeout", "network_error"} or status in {408, 425}
                or (status is not None and 500 <= status <= 599))


@dataclass(frozen=True)
class WallstreetCNNewsItem:
    item_id: int
    channel: Literal["us-stock", "global"]
    title: str
    summary: str
    url: str
    published_at: datetime


def _permalink(value: object, item_id: int) -> str | None:
    if not isinstance(value, str) or not value or any(character.isspace() for character in value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    path = f"/livenews/{item_id}"
    if parsed.scheme != "https" or parsed.netloc != "wallstreetcn.com" or parsed.path.rstrip("/") != path:
        return None
    return f"https://wallstreetcn.com{path}"


def _title(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = _TAGS.sub(" ", unescape(value))
    return " ".join(_CONTROLS.sub("", text).split())[:240]


def _item(raw: object, channel: Literal["us-stock", "global"], now: datetime) -> WallstreetCNNewsItem | None:
    if not isinstance(raw, dict) or raw.get("type") != "live" or raw.get("is_priced") is not False:
        return None
    if any(raw.get(flag) not in (None, False) for flag in ("is_vip", "vip", "is_paid", "paywalled")):
        return None
    channels, item_id, timestamp = (raw.get(field) for field in ("channels", "id", "display_time"))
    if not isinstance(channels, list) or _CHANNELS[channel] not in channels:
        return None
    if type(item_id) is not int or not 0 < item_id < 10**15 or type(timestamp) is not int:
        return None
    try:
        published_at = datetime.fromtimestamp(timestamp, timezone.utc)
    except (OverflowError, ValueError, OSError):
        return None
    if not _EARLIEST <= published_at <= now:
        return None
    url = _permalink(raw.get("uri"), item_id)
    title = _title(raw.get("title")) or _title(raw.get("highlight_title"))
    if not url or not title:
        return None
    # Keep only public headline metadata. Content bodies and provider payloads
    # stay out of the cache, report prompts, and published intelligence items.
    return WallstreetCNNewsItem(item_id, channel, title, "", url, published_at)


def _retry_after(value: str | None) -> int | None:
    if not value:
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,10}", value):
        return min(int(value), 7 * 86400)
    try:
        stamp = parsedate_to_datetime(value)
        seconds = (stamp - datetime.now(timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return None
    return min(max(0, int(seconds)), 7 * 86400)


def _http_error(status: int, retry_after: str | None) -> WallstreetCNNewsError:
    reason = {401: "restricted", 403: "restricted", 429: "rate_limited"}.get(status, "http_error")
    return WallstreetCNNewsError(f"WallstreetCN public feed unavailable (HTTP {status})", reason=reason,
                                 status_code=status, retry_after_seconds=_retry_after(retry_after))


def _download(channel: str, limit: int, *, deadline: float, timeout: float) -> dict:
    params = {"channel": channel, "client": "pc", "limit": limit}
    try:
        with httpx.stream("GET", _API, params=params, headers=_HEADERS, timeout=timeout, follow_redirects=False) as response:
            if response.status_code != 200:
                raise _http_error(response.status_code, response.headers.get("Retry-After"))
            length = response.headers.get("Content-Length")
            if length is not None and int(length) > _MAX_BODY:
                raise WallstreetCNNewsError("WallstreetCN public feed exceeds size limit")
            content = bytearray()
            for chunk in response.iter_bytes(chunk_size=16_384):
                if monotonic() >= deadline:
                    raise WallstreetCNNewsError("WallstreetCN public feed exceeded its deadline", reason="timeout")
                if len(content) + len(chunk) > _MAX_BODY:
                    raise WallstreetCNNewsError("WallstreetCN public feed exceeds read limit")
                content.extend(chunk)
            document = json.loads(content)
    except WallstreetCNNewsError:
        raise
    except httpx.TimeoutException:
        raise WallstreetCNNewsError("WallstreetCN public feed timed out", reason="timeout") from None
    except (httpx.TransportError, OSError):
        raise WallstreetCNNewsError("WallstreetCN public feed network failure", reason="network_error") from None
    except (httpx.HTTPError, ValueError, RecursionError):
        raise WallstreetCNNewsError("Invalid WallstreetCN public feed") from None
    if not isinstance(document, dict):
        raise WallstreetCNNewsError("Invalid WallstreetCN public feed")
    return document


def fetch_wallstreetcn_news(
    channel: Literal["us-stock", "global"], *, limit: int = 30, now: datetime | None = None,
) -> tuple[WallstreetCNNewsItem, ...]:
    """Fetch a bounded page of public headlines, with one smaller transient retry."""
    if not isinstance(channel, str) or channel not in _CHANNELS or type(limit) is not int or limit < 1:
        raise WallstreetCNNewsError("Unsupported WallstreetCN public channel or limit", reason="unsupported")
    if now is not None and (not isinstance(now, datetime) or now.utcoffset() is None):
        raise WallstreetCNNewsError("WallstreetCN observation time must include a timezone", reason="unsupported")
    limit = min(limit, _GLOBAL_PAGE_ITEMS if channel == "global" else _MAX_ITEMS)
    provider_channel = _CHANNELS[channel]
    deadline = monotonic() + _REQUEST_BUDGET
    try:
        payload = _download(provider_channel, limit, deadline=deadline, timeout=4.0)
    except WallstreetCNNewsError as exc:
        remaining = deadline - monotonic()
        if not exc.retryable or remaining < 0.5:
            raise
        payload = _download(provider_channel, min(limit, _RECOVERY_PAGE_ITEMS), deadline=deadline, timeout=min(2.5, remaining))
    cutoff = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
    data = payload.get("data") if payload.get("code") == 20000 else None
    rows = data.get("items") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) > _MAX_ITEMS:
        raise WallstreetCNNewsError("Invalid WallstreetCN public feed")

    items: dict[int, WallstreetCNNewsItem] = {}
    for row in rows:
        if (item := _item(row, channel, cutoff)) is not None:
            previous = items.get(item.item_id)
            if previous is None or item.published_at > previous.published_at:
                items[item.item_id] = item
    return tuple(sorted(items.values(), key=lambda item: (item.published_at, item.item_id), reverse=True)[:limit])
