"""Bounded public @unusual_whales timeline reads through the documented FxTwitter API."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from html import unescape
import json
import re
from time import monotonic, sleep
from urllib.parse import urlsplit

import httpx

from data_provider.us_index_mapping import is_us_stock_code
from src.data.stock_mapping import STOCK_ENGLISH_NAME_MAP

UNUSUAL_WHALES_PROFILE_URL = "https://x.com/unusual_whales"
UNUSUAL_WHALES_TIMELINE_URL = "https://api.fxtwitter.com/2/profile/unusual_whales/statuses"
_AUTHOR_HANDLE = "unusual_whales"
_AUTHOR_ID = "1200616796295847936"
_MAX_RESPONSE = 512 * 1024
_MAX_COUNT = 50
_MAX_EXCERPT = 180
_MAX_WORDS = 24
_MAX_RETRY_AFTER_SECONDS = 9_999_999
_MAX_AGE = timedelta(days=7)
_HEADERS = {
    "Accept": "application/json",
    "Accept-Encoding": "identity",
    "User-Agent": "DailyStockAnalysis News Reader (https://github.com/ZhuLinsen/daily_stock_analysis)",
}
_STATUS_ID = re.compile(r"[1-9][0-9]{15,19}")
_URL = re.compile(r"https?://[^\s<>]+", re.I)
_TAG = re.compile(r"</?[A-Za-z][^>]*>")
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_CASHTAG = re.compile(r"(?<![\w$])\$([A-Za-z]{1,5}(?:[.-][A-Za-z])?)(?!\w|[.-][A-Za-z0-9])")


class UnusualWhalesSocialError(ValueError):
    """The documented public timeline could not provide a valid response."""

    def __init__(self, message: str, *, reason: str = "invalid_response", status_code: int | None = None,
                 retry_after_seconds: int | None = None):
        super().__init__(message)
        self.reason = reason
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class UnusualWhalesPost:
    post_id: str
    title: str
    summary: str
    url: str
    published_at: datetime
    symbols: tuple[str, ...]


def _retry_after(value: str, now: datetime) -> int | None:
    value = value.strip()
    try:
        if value.isascii() and value.isdigit() and len(value) <= 10:
            seconds = int(value)
        else:
            stamp = parsedate_to_datetime(value)
            if stamp.utcoffset() is None:
                return None
            seconds = (stamp - now).total_seconds()
        return max(1, min(int(seconds), _MAX_RETRY_AFTER_SECONDS)) if seconds > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _status_error(status: int, retry_after: int | None = None) -> UnusualWhalesSocialError:
    return UnusualWhalesSocialError(
        f"Unusual Whales public timeline returned HTTP {status}", reason="http_status",
        status_code=status, retry_after_seconds=retry_after,
    )


def _download_once(limit: int, deadline: float) -> dict:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise UnusualWhalesSocialError("Unusual Whales public timeline timed out", reason="transport")
    try:
        with httpx.stream(
            "GET", UNUSUAL_WHALES_TIMELINE_URL, params={"count": limit}, headers=_HEADERS,
            timeout=min(3.5, remaining), follow_redirects=False,
        ) as response:
            if response.status_code != 200:
                delay = _retry_after(response.headers.get("Retry-After", ""), datetime.now(timezone.utc))
                raise _status_error(response.status_code, delay)
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=16_384):
                if monotonic() >= deadline:
                    raise UnusualWhalesSocialError("Unusual Whales public timeline timed out", reason="transport")
                if len(body) + len(chunk) > _MAX_RESPONSE:
                    raise UnusualWhalesSocialError("Unusual Whales public timeline exceeds read limit", reason="read_limit")
                body.extend(chunk)
        document = json.loads(body)
    except UnusualWhalesSocialError:
        raise
    except (httpx.TransportError, OSError):
        raise UnusualWhalesSocialError("Unusual Whales public timeline connection failed", reason="transport") from None
    except (httpx.HTTPError, ValueError, RecursionError):
        raise UnusualWhalesSocialError("Invalid Unusual Whales public timeline") from None
    if not isinstance(document, dict):
        raise UnusualWhalesSocialError("Invalid Unusual Whales public timeline")
    status = document.get("code")
    if type(status) is int and 400 <= status <= 599:
        delay = _retry_after(response.headers.get("Retry-After", ""), datetime.now(timezone.utc))
        raise _status_error(status, delay)
    return document


def _retryable(error: UnusualWhalesSocialError) -> bool:
    status = error.status_code
    return not error.retry_after_seconds and (error.reason == "transport" or status in (404, 408, 425)
                                               or (status is not None and 500 <= status <= 599))


def _download(limit: int) -> dict:
    deadline = monotonic() + 8
    try:
        return _download_once(limit, deadline)
    except UnusualWhalesSocialError as error:
        if not _retryable(error) or deadline - monotonic() <= 0.5:
            raise
    sleep(0.2)
    return _download_once(limit, deadline)


def _canonical_url(value: object, identifier: str) -> str | None:
    if not isinstance(value, str) or any(char.isspace() for char in value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if (parsed.scheme != "https" or parsed.netloc not in {"x.com", "twitter.com", "www.twitter.com"}
            or parsed.path.casefold().rstrip("/") != f"/{_AUTHOR_HANDLE}/status/{identifier}"):
        return None
    return f"{UNUSUAL_WHALES_PROFILE_URL}/status/{identifier}"


def _published_at(raw: dict, cutoff: datetime) -> datetime | None:
    epoch = raw.get("created_timestamp")
    value = raw.get("created_at")
    if type(epoch) is not int or not isinstance(value, str) or len(value) > 45:
        return None
    try:
        stamp = datetime.fromtimestamp(epoch, timezone.utc)
        try:
            recorded = datetime.strptime(value, "%a %b %d %H:%M:%S %z %Y")
        except ValueError:
            recorded = datetime.fromisoformat(value)
        if recorded != stamp or not cutoff - _MAX_AGE <= stamp <= cutoff:
            return None
    except (ValueError, OSError, OverflowError):
        return None
    return stamp


def _title(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip() or raw.lstrip().startswith("RT @"):
        return ""
    text = _URL.sub(" ", _TAG.sub(" ", unescape(raw[:8192])))
    plain = " ".join(_CONTROLS.sub("", text).split())
    words = plain.split(" ")
    if len(plain) <= _MAX_EXCERPT and len(words) <= _MAX_WORDS:
        return plain
    clipped = " ".join(words[:_MAX_WORDS])
    if len(clipped) >= _MAX_EXCERPT:
        clipped = clipped[:_MAX_EXCERPT - 1].rsplit(" ", 1)[0].strip() or clipped[:_MAX_EXCERPT - 1]
    return clipped.rstrip(" .…") + "…"


@lru_cache(maxsize=1)
def _issuer_aliases() -> tuple[tuple[str, re.Pattern], ...]:
    from src.search_service import SearchService

    owners: dict[str, set[str]] = {}
    for code, names in STOCK_ENGLISH_NAME_MAP.items():
        if not is_us_stock_code(code):
            continue
        for name in names:
            label = name.casefold()
            if len(label) < 4 or label == code.casefold() or label in SearchService._AMBIGUOUS_EN_COMPANY_NAMES:
                continue
            owners.setdefault(label, set()).add(code)
    return tuple(
        (next(iter(codes)), re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.I))
        for name, codes in owners.items() if len(codes) == 1
    )


def _symbols(text: str) -> tuple[str, ...]:
    codes = {symbol for item in _CASHTAG.finditer(text)
             if is_us_stock_code(symbol := item[1].upper().replace("-", "."))}
    codes.update(code for code, name in _issuer_aliases() if name.search(text))
    return tuple(sorted(codes)[:12])


def _post(raw: object, cutoff: datetime) -> UnusualWhalesPost | None:
    if not isinstance(raw, dict) or raw.get("type") != "status" or raw.get("provider") != "twitter":
        return None
    author = raw.get("author")
    if (not isinstance(author, dict) or author.get("id") != _AUTHOR_ID
            or str(author.get("screen_name") or "").casefold() != _AUTHOR_HANDLE or author.get("protected") is not False
            or raw.get("reposted_by") is not None or raw.get("replying_to") is not None):
        return None
    identifier = raw.get("id")
    if not isinstance(identifier, str) or not _STATUS_ID.fullmatch(identifier):
        return None
    url = _canonical_url(raw.get("url"), identifier)
    published = _published_at(raw, cutoff)
    title = _title(raw.get("text"))
    if not url or not published or not title:
        return None
    return UnusualWhalesPost(identifier, title, "", url, published, _symbols(title))


def fetch_unusual_whales_posts(
    *, limit: int = 40, now: datetime | None = None,
) -> tuple[UnusualWhalesPost, ...]:
    """Read one recent page, keeping brief original public content and exact source links."""
    if type(limit) is not int or limit < 1:
        raise UnusualWhalesSocialError("Invalid Unusual Whales public timeline limit", reason="invalid_request")
    if now is not None and now.utcoffset() is None:
        raise UnusualWhalesSocialError("Unusual Whales observation time must include a timezone", reason="invalid_request")
    limit = min(limit, _MAX_COUNT)
    payload = _download(limit)
    cutoff = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
    rows = payload.get("results") if payload.get("code") == 200 else None
    if not isinstance(rows, list) or len(rows) > 100:
        raise UnusualWhalesSocialError("Invalid Unusual Whales public timeline")
    items: dict[str, UnusualWhalesPost] = {}
    conflicting = set()
    for row in rows:
        if (item := _post(row, cutoff)) is None:
            continue
        if items.setdefault(item.post_id, item) != item:
            conflicting.add(item.post_id)
    accepted = [item for key, item in items.items() if key not in conflicting]
    return tuple(sorted(accepted, key=lambda item: (item.published_at, item.post_id), reverse=True)[:limit])
