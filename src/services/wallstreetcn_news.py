"""Read headline metadata from the public WallstreetCN live channels."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from html import unescape
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit

import httpx

_API = "https://api-one-wscn.awtmt.com/apiv1/content/lives"
_CHANNELS = {"us-stock": "us-stock-channel", "global": "global-channel"}
_MAX_ITEMS = 50
_MAX_BODY = 512 * 1024
_EARLIEST = datetime(2000, 1, 1, tzinfo=timezone.utc)
_TAGS = re.compile(r"</?[A-Za-z][^>]*>")
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HEADERS = {"Accept": "application/json", "Accept-Encoding": "identity",
            "User-Agent": "DailyStockAnalysis News Reader (https://github.com/ZhuLinsen/daily_stock_analysis)"}


class WallstreetCNNewsError(ValueError):
    """The public feed is unavailable or returned an unexpected response."""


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


def _download(channel: str, limit: int) -> dict:
    deadline = monotonic() + 8
    params = {"channel": channel, "client": "pc", "limit": limit}
    try:
        with httpx.stream("GET", _API, params=params, headers=_HEADERS, timeout=4.0, follow_redirects=False) as response:
            if response.status_code != 200:
                raise WallstreetCNNewsError("WallstreetCN public feed unavailable")
            length = response.headers.get("Content-Length")
            if length is not None and int(length) > _MAX_BODY:
                raise WallstreetCNNewsError("WallstreetCN public feed exceeds size limit")
            content = bytearray()
            for chunk in response.iter_bytes(chunk_size=16_384):
                if monotonic() >= deadline or len(content) + len(chunk) > _MAX_BODY:
                    raise WallstreetCNNewsError("WallstreetCN public feed exceeds read limit")
                content.extend(chunk)
            try:
                document = json.loads(content)
            except (ValueError, RecursionError):
                raise WallstreetCNNewsError("Invalid WallstreetCN public feed") from None
    except WallstreetCNNewsError:
        raise
    except (httpx.HTTPError, OSError, ValueError):
        raise WallstreetCNNewsError("WallstreetCN public feed unavailable") from None
    if not isinstance(document, dict):
        raise WallstreetCNNewsError("Invalid WallstreetCN public feed")
    return document


def fetch_wallstreetcn_news(
    channel: Literal["us-stock", "global"], *, limit: int = 30, now: datetime | None = None,
) -> tuple[WallstreetCNNewsItem, ...]:
    """Fetch one page for a named public channel, using only source publication times."""
    if not isinstance(channel, str) or channel not in _CHANNELS or type(limit) is not int or limit < 1:
        raise WallstreetCNNewsError("Unsupported WallstreetCN public channel or limit")
    if now is not None and (not isinstance(now, datetime) or now.utcoffset() is None):
        raise WallstreetCNNewsError("WallstreetCN observation time must include a timezone")
    limit = min(limit, _MAX_ITEMS)
    payload = _download(_CHANNELS[channel], limit)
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
