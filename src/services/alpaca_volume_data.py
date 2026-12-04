"""Fetch delayed, raw Alpaca SIP minute bars for the US volume profile."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from zoneinfo import ZoneInfo

import httpx

from data_provider.us_index_mapping import is_us_stock_code
from src.core import trading_calendar

logger = logging.getLogger(__name__)
_STOCKS_URL = "https://data.alpaca.markets/v2/stocks"
_MARKET_TZ = ZoneInfo("America/New_York")
_SIP_DELAY = timedelta(minutes=15, seconds=30)
_MINUTE = timedelta(minutes=1)
_SESSIONS = 5
_PAGE_ROWS = 5_000
_MAX_PAGES = 3
_MAX_PAGE_BYTES = 1_500_000
_NETWORK_TIMEOUT_SECONDS = 4.5

Minute = tuple[datetime, float, float]
SessionWindows = dict[date, tuple[datetime, datetime]]


def _credentials() -> tuple[str, str]:
    return os.getenv("APCA_API_KEY_ID", "").strip(), os.getenv("APCA_API_SECRET_KEY", "").strip()


def alpaca_volume_configured() -> bool:
    """Report whether both Alpaca market-data credentials are present."""
    return all(_credentials())


def alpaca_volume_symbol(stock_code: str) -> str | None:
    """Normalize the caller's US stock code to the Alpaca symbol."""
    raw = (stock_code or "").strip()
    code = raw.upper().removesuffix(".US").replace("-", ".").replace("_", ".")
    return code if raw.isascii() and is_us_stock_code(code) else None


def _recent_sessions(now: datetime) -> SessionWindows:
    if not trading_calendar._XCALS_AVAILABLE:
        return {}
    # Alpaca's end parameter is inclusive and timestamps mark the start of bars.
    # Request only bars that had already completed by the Basic SIP cutoff.
    cutoff = (now.astimezone(timezone.utc) - _SIP_DELAY).replace(second=0, microsecond=0) - _MINUTE
    local_date = cutoff.astimezone(_MARKET_TZ).date()
    calendar = trading_calendar.xcals.get_calendar(trading_calendar.MARKET_EXCHANGE["us"])
    sessions = calendar.sessions_in_range(local_date - timedelta(days=16), local_date)
    bounds: SessionWindows = {}
    for session in sessions[-(_SESSIONS + 1):]:
        opened = calendar.session_open(session).to_pydatetime().astimezone(_MARKET_TZ)
        closed = calendar.session_close(session).to_pydatetime().astimezone(_MARKET_TZ)
        last_bar = min(closed - _MINUTE, cutoff).astimezone(_MARKET_TZ)
        if opened <= last_bar:
            bounds[session.date()] = (opened, last_bar)
    return dict(list(bounds.items())[-_SESSIONS:])


async def _read_page(client: httpx.AsyncClient, url: str, params: dict[str, str]) -> dict:
    async with client.stream("GET", url, params=params) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("Unexpected Alpaca HTTP response")
        buffer = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=16_384):
            buffer.extend(chunk)
            if len(buffer) > _MAX_PAGE_BYTES:
                raise ValueError("Oversized Alpaca bar page")
    page = json.loads(buffer)
    if not isinstance(page, dict):
        raise ValueError("Malformed Alpaca bar page")
    return page


def _read_bar(bar: object) -> Minute:
    if not isinstance(bar, dict):
        raise ValueError("Malformed Alpaca bar")
    raw_timestamp, raw_close, raw_volume = bar.get("t"), bar.get("c"), bar.get("v")
    if not isinstance(raw_timestamp, str) or not isinstance(raw_close, (int, float)) or not isinstance(raw_volume, (int, float)):
        raise ValueError("Malformed Alpaca bar fields")
    if isinstance(raw_close, bool) or isinstance(raw_volume, bool):
        raise ValueError("Malformed Alpaca bar values")
    timestamp = datetime.fromisoformat(raw_timestamp)
    close, volume = float(raw_close), float(raw_volume)
    if timestamp.tzinfo is None or timestamp.second or timestamp.microsecond:
        raise ValueError("Alpaca bar is missing an aligned timestamp")
    if not (isfinite(close) and close > 0 and isfinite(volume) and volume >= 0):
        raise ValueError("Alpaca bar has invalid price or volume")
    return timestamp.astimezone(_MARKET_TZ), close, volume


async def _fetch_pages(code: str, windows: SessionWindows, credentials: tuple[str, str]) -> list[Minute]:
    start = min(window[0] for window in windows.values())
    end = max(window[1] for window in windows.values())
    params = {
        "timeframe": "1Min",
        "feed": "sip",
        "adjustment": "raw",
        "start": start.astimezone(timezone.utc).isoformat(),
        "end": end.astimezone(timezone.utc).isoformat(),
        "sort": "asc",
        "limit": str(_PAGE_ROWS),
    }
    key_id, secret = credentials
    headers = {
        "APCA-API-KEY-ID": key_id,
        "APCA-API-SECRET-KEY": secret,
        "Accept-Encoding": "identity",
    }
    rows: dict[datetime, Minute] = {}
    tokens: set[str] = set()
    async with asyncio.timeout(_NETWORK_TIMEOUT_SECONDS), httpx.AsyncClient(
        headers=headers, timeout=2.5, follow_redirects=False,
    ) as client:
        for _ in range(_MAX_PAGES):
            response = await _read_page(client, f"{_STOCKS_URL}/{code}/bars", params)
            if response.get("symbol") != code or "bars" not in response or "next_page_token" not in response:
                raise ValueError("Unexpected Alpaca bar response")
            page = response["bars"]
            token = response["next_page_token"]
            if page is None and token is None:
                page = []
            if not isinstance(page, list) or len(page) > _PAGE_ROWS:
                raise ValueError("Unexpected Alpaca bar list")
            for bar in page:
                row = _read_bar(bar)
                timestamp = row[0]
                if not start <= timestamp <= end:
                    raise ValueError("Alpaca bar is outside the requested interval")
                window = windows.get(timestamp.date())
                if window is not None and window[0] <= timestamp <= window[1]:
                    previous = rows.setdefault(timestamp, row)
                    if previous != row:
                        raise ValueError("Alpaca returned conflicting bars")
            if token is None:
                return sorted(rows.values())
            if not isinstance(token, str) or not token or len(token) > 512 or token in tokens:
                raise ValueError("Invalid Alpaca pagination token")
            tokens.add(token)
            params["page_token"] = token
    raise ValueError("Alpaca bar response exceeded its page limit")


def fetch_alpaca_minutes(stock_code: str, now: datetime) -> list[Minute]:
    """Return complete paginated data with New York timestamps, or an empty list.

    The volume profile calls this synchronous wrapper inside its bounded worker.
    A failed page discards that whole sample so aggregation can use a single feed.
    """
    code = alpaca_volume_symbol(stock_code)
    credentials = _credentials()
    if code is None or not all(credentials) or now.tzinfo is None:
        return []
    try:
        windows = _recent_sessions(now)
        if windows:
            return asyncio.run(_fetch_pages(code, windows, credentials))
    except (httpx.HTTPError, OSError, ValueError, OverflowError, RecursionError) as exc:
        # Library exceptions can retain request details. Log only their class.
        logger.info("Alpaca SIP minute data unavailable (%s)", type(exc).__name__)
    return []
