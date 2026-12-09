"""Completed-session returns for the 11 U.S. Select Sector SPDR ETFs."""

from __future__ import annotations

import asyncio
import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

import httpx

from src.core import trading_calendar
from src.services.alpaca_volume_data import _credentials, _read_page
from src.services.portfolio_market_quotes import _download_us_close_history
from src.services.watchlist_quotes import _refresh_lock, _save_snapshot

logger = logging.getLogger(__name__)
_ET = ZoneInfo("America/New_York")
_PUBLICATION_DELAY = timedelta(minutes=16)
_RETRY_DELAY = timedelta(minutes=5)
_ALPACA_SECONDS = 4.0
_YAHOO_SECONDS = 8.0
_ALPACA_URL = "https://data.alpaca.markets/v2/stocks/bars"
_ALPACA_REFERENCE = "https://docs.alpaca.markets/reference/stockbars"
_SSGA_URL = "https://www.ssga.com/us/en/intermediary/etfs/state-street-{}-select-sector-spdr-etf-{}"

# Stable GICS sector identifiers, labels, and listed ETF symbols.
_SECTORS = (
    ("communication_services", "Communication Services", "XLC", "communication-services", "通信服务"),
    ("consumer_discretionary", "Consumer Discretionary", "XLY", "consumer-discretionary", "可选消费"),
    ("consumer_staples", "Consumer Staples", "XLP", "consumer-staples", "必需消费"),
    ("energy", "Energy", "XLE", "energy", "能源"),
    ("financials", "Financials", "XLF", "financial", "金融"),
    ("health_care", "Health Care", "XLV", "health-care", "医疗保健"),
    ("industrials", "Industrials", "XLI", "industrial", "工业"),
    ("information_technology", "Information Technology", "XLK", "technology", "信息技术"),
    ("materials", "Materials", "XLB", "materials", "材料"),
    ("real_estate", "Real Estate", "XLRE", "real-estate", "房地产"),
    ("utilities", "Utilities", "XLU", "utilities", "公用事业"),
)
_SYMBOLS = tuple(sector[2] for sector in _SECTORS)
_YAHOO_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="us-sector-yahoo")
_REFRESH_LOCK = Lock()
_yahoo_pending: Future | None = None
_memo: tuple[Path, dict] | None = None


@dataclass(frozen=True)
class _CloseWindow:
    previous: date
    latest: date
    latest_close: datetime


def _completed_window(now: datetime) -> _CloseWindow | None:
    """Resolve consecutive completed NYSE sessions, including early closes."""
    if not trading_calendar._XCALS_AVAILABLE:
        return None
    try:
        calendar = trading_calendar.xcals.get_calendar(trading_calendar.MARKET_EXCHANGE["us"])
        session = calendar.date_to_session(now.astimezone(_ET).date(), direction="previous")
        session_close = calendar.session_close(session).to_pydatetime()
        if now < session_close:
            session = calendar.previous_session(session)
            session_close = calendar.session_close(session).to_pydatetime()
        previous = calendar.previous_session(session)
        return _CloseWindow(previous.date(), session.date(), session_close.astimezone(_ET))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        logger.info("U.S. sector calendar unavailable (%s)", type(exc).__name__)
        return None


def _close_price(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if isfinite(value) and value > 0 else None


def is_complete_us_sector_review_snapshot(
    snapshot: object, expected_session: date, *, review_time: datetime, allow_partial: bool = False,
) -> bool:
    """Verify the consecutive closes, all ETF identities and the price coverage claimed."""
    if not isinstance(snapshot, dict) or review_time.utcoffset() is None:
        return False
    window = _completed_window(review_time)
    if window is None or window.latest != expected_session:
        return False
    try:
        observed_close = datetime.fromisoformat(snapshot.get("as_of") or "")
    except (TypeError, ValueError):
        return False
    expected = {(sector_id, symbol) for sector_id, _, symbol, _, _ in _SECTORS}
    rows, coverage = snapshot.get("sectors"), snapshot.get("coverage")
    if not (
        snapshot.get("market") == "us"
        and snapshot.get("as_of_date") == expected_session.isoformat()
        and snapshot.get("previous_session_date") == window.previous.isoformat()
        and observed_close == window.latest_close
        and isinstance(rows, list) and len(rows) == len(expected)
        and isinstance(coverage, dict) and coverage.get("total_sectors") == len(expected)
    ):
        return False
    priced = 0
    for row in rows:
        if not isinstance(row, dict):
            return False
        sector_id, symbol = row.get("sector_id"), row.get("symbol")
        if not isinstance(sector_id, str) or not isinstance(symbol, str) or (sector_id, symbol) not in expected:
            return False
        if row.get("as_of_date") != expected_session.isoformat():
            return False
        expected.remove((sector_id, symbol))
        if row.get("status") == "missing" and allow_partial:
            if any(row.get(key) is not None for key in ("close", "previous_close", "change_pct", "provider")):
                return False
            continue
        close = _close_price(row.get("close"))
        previous = _close_price(row.get("previous_close"))
        change = row.get("change_pct")
        if not isinstance(change, (int, float)) or isinstance(change, bool):
            return False
        try:
            change = float(change)
        except OverflowError:
            return False
        if not (
            row.get("status") == "available"
            and isinstance(row.get("provider"), str) and row["provider"]
            and close is not None and previous is not None
            and isfinite(change)
            and abs(change - (close / previous - 1) * 100) <= 0.001
        ):
            return False
        priced += 1
    actual_status = "ready" if priced == len(rows) else "partial" if priced else "unavailable"
    return not expected and coverage.get("priced_sectors") == priced and snapshot.get("status") == actual_status


def _alpaca_history(payload: dict, window: _CloseWindow) -> dict[str, dict[date, float]]:
    bars = payload.get("bars")
    if not isinstance(bars, dict) or payload.get("next_page_token") is not None:
        return {}
    result = {}
    for symbol in _SYMBOLS:
        rows = bars.get(symbol)
        if not isinstance(rows, list):
            continue
        prices: dict[date, float] = {}
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("t"), str):
                continue
            try:
                timestamp = datetime.fromisoformat(row["t"])
            except (ValueError, OverflowError):
                continue
            if timestamp.utcoffset() is None:
                continue
            session = timestamp.astimezone(_ET).date()
            price = _close_price(row.get("c"))
            if session in (window.previous, window.latest) and price is not None:
                if session in prices and prices[session] != price:
                    prices = {}
                    break
                prices[session] = price
        if prices:
            result[symbol] = prices
    return result


async def _request_alpaca(window: _CloseWindow, credentials: tuple[str, str]) -> dict:
    params = {
        "symbols": ",".join(_SYMBOLS), "timeframe": "1Day", "feed": "sip",
        "adjustment": "split", "sort": "asc", "limit": "100",
        "start": datetime.combine(window.previous, time.min, tzinfo=_ET).astimezone(timezone.utc).isoformat(),
        "end": window.latest_close.astimezone(timezone.utc).isoformat(),
    }
    key_id, secret = credentials
    headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret, "Accept-Encoding": "identity"}
    async with asyncio.timeout(_ALPACA_SECONDS), httpx.AsyncClient(
        headers=headers, timeout=2.5, follow_redirects=False,
    ) as client:
        return await _read_page(client, _ALPACA_URL, params)


def _fetch_alpaca(window: _CloseWindow) -> dict[str, dict[date, float]]:
    credentials = _credentials()
    if not all(credentials):
        return {}
    try:
        return _alpaca_history(asyncio.run(_request_alpaca(window, credentials)), window)
    except (httpx.HTTPError, OSError, ValueError, OverflowError, RecursionError) as exc:
        # HTTP errors can retain headers and URLs. Log only the exception type.
        logger.info("Alpaca U.S. sector closes unavailable (%s)", type(exc).__name__)
        return {}


def _download_yahoo_sector_closes(
    symbols: tuple[str, ...], window: _CloseWindow,
) -> dict[str, dict[date, float]]:
    history = dict(_download_us_close_history(symbols, window.previous, window.latest))
    # Yahoo batch downloads occasionally drop 1-3 ETFs under concurrent threads.
    # Retry only the missing subset once so a single transient drop does not degrade
    # the entire snapshot into partial_close and abort the US market review.
    missing = tuple(
        symbol for symbol in symbols
        if _close_price(history.get(symbol, {}).get(window.previous)) is None
        or _close_price(history.get(symbol, {}).get(window.latest)) is None
    )
    if history and 0 < len(missing) <= 4 and len(missing) < len(symbols):
        try:
            recovered = _download_us_close_history(missing, window.previous, window.latest)
            for symbol, prices in recovered.items():
                if _close_price(prices.get(window.previous)) is not None and _close_price(prices.get(window.latest)) is not None:
                    history[symbol] = prices
        except Exception as exc:
            logger.info("Yahoo U.S. sector missing-symbol retry unavailable (%s)", type(exc).__name__)
    return history


def _fetch_yahoo(symbols: tuple[str, ...], window: _CloseWindow) -> dict[str, dict[date, float]]:
    global _yahoo_pending
    if not symbols or (_yahoo_pending is not None and not _yahoo_pending.done()):
        return {}
    # Yahoo's historical Close is split-adjusted. Adj Close also includes
    # distributions, which would change the price-return definition here.
    _yahoo_pending = _YAHOO_POOL.submit(_download_yahoo_sector_closes, symbols, window)
    try:
        return _yahoo_pending.result(timeout=_YAHOO_SECONDS)
    except Exception as exc:
        logger.info("Yahoo U.S. sector closes unavailable (%s)", type(exc).__name__)
        return {}


def _blank_snapshot(window: _CloseWindow | None, reason: str) -> dict:
    as_of_date = window.latest.isoformat() if window else None
    return {
        "market": "us",
        "as_of_date": as_of_date,
        "previous_session_date": window.previous.isoformat() if window else None,
        "as_of": window.latest_close.isoformat() if window else None,
        "retrieved_at": None,
        "provider": None,
        "status": "unavailable",
        "reason": reason,
        "missing_symbols": list(_SYMBOLS),
        "sectors": [
            {
                "sector_id": sector_id, "name": name, "name_zh": name_zh, "symbol": symbol, "as_of_date": as_of_date,
                "status": "missing", "change_pct": None, "previous_close": None, "close": None,
                "source_url": _SSGA_URL.format(slug, symbol.lower()), "price_source_url": None, "provider": None,
            }
            for sector_id, name, symbol, slug, name_zh in _SECTORS
        ],
    }


def unavailable_us_sector_snapshot(now: datetime) -> dict:
    """Keep the eleven ETF identities if a report cannot obtain prices."""
    window = _completed_window(now)
    return _blank_snapshot(window, "provider_unavailable" if window else "trading_calendar_unavailable")


def _apply_prices(snapshot: dict, history: dict[str, dict[date, float]], window: _CloseWindow, provider: str) -> None:
    for row in snapshot["sectors"]:
        if row["status"] != "missing":
            continue
        symbol = row["symbol"]
        prices = history.get(symbol, {})
        previous_close = _close_price(prices.get(window.previous))
        close = _close_price(prices.get(window.latest))
        if previous_close is None or close is None:
            continue
        change = (close / previous_close - 1) * 100
        if not isfinite(change):
            continue
        row.update(
            status="available", provider=provider, close=close, previous_close=previous_close,
            change_pct=round(change, 4),
            price_source_url=_ALPACA_REFERENCE if provider == "alpaca_sip" else f"https://finance.yahoo.com/quote/{symbol}/history/",
        )


def _refresh_snapshot(window: _CloseWindow, now: datetime) -> dict:
    snapshot = _blank_snapshot(window, "provider_unavailable")
    _apply_prices(snapshot, _fetch_alpaca(window), window, "alpaca_sip")
    missing = tuple(row["symbol"] for row in snapshot["sectors"] if row["status"] == "missing")
    if missing:
        _apply_prices(snapshot, _fetch_yahoo(missing, window), window, "yfinance")

    providers = {row["provider"] for row in snapshot["sectors"] if row["provider"]}
    missing_symbols = [row["symbol"] for row in snapshot["sectors"] if row["status"] == "missing"]
    snapshot.update(
        retrieved_at=now.isoformat(),
        provider="mixed" if len(providers) > 1 else next(iter(providers), None),
        missing_symbols=missing_symbols,
    )
    if not missing_symbols:
        snapshot.update(status="ready", reason=None)
    elif len(missing_symbols) < len(_SYMBOLS):
        snapshot.update(status="partial", reason="partial_daily_bars")
    return snapshot


def _cache_path() -> Path:
    from src.config import get_config

    database = Path(get_config().database_path)
    return database.with_name(f"{database.name}.us-sector-snapshot.json")


def _read_cache(path: Path, window: _CloseWindow, now: datetime) -> dict | None:
    def fresh(cached: dict) -> bool:
        if (
            cached["as_of_date"] == window.latest.isoformat()
            and cached["previous_session_date"] == window.previous.isoformat()
            and tuple(row["symbol"] for row in cached["sectors"]) == _SYMBOLS
        ):
            age = now - datetime.fromisoformat(cached["retrieved_at"])
            return age >= timedelta(0) and (cached["status"] == "ready" or age < _RETRY_DELAY)
        return False

    try:
        if _memo is not None and _memo[0] == path and fresh(_memo[1]):
            return _memo[1]
        cached = json.loads(path.read_text(encoding="utf-8"))
        if fresh(cached):
            return cached
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


def get_us_sector_snapshot(now: datetime | None = None) -> dict:
    """Return the same completed-session proxy snapshot to Web and reports."""
    global _memo
    now = trading_calendar.get_market_now("us", now).astimezone(timezone.utc)
    window = _completed_window(now)
    if window is None:
        return _blank_snapshot(None, "trading_calendar_unavailable")
    if now - window.latest_close < _PUBLICATION_DELAY:
        return _blank_snapshot(window, "awaiting_daily_bars")

    path = _cache_path()
    cached = _read_cache(path, window, now)
    if cached is not None:
        return deepcopy(cached)
    if not _REFRESH_LOCK.acquire(blocking=False):
        return _blank_snapshot(window, "refresh_in_progress")
    try:
        try:
            with _refresh_lock(path) as acquired:
                if not acquired:
                    cached = _read_cache(path, window, now)
                    return deepcopy(cached) if cached is not None else _blank_snapshot(window, "refresh_in_progress")
                cached = _read_cache(path, window, now)
                if cached is not None:
                    return deepcopy(cached)
                snapshot = _refresh_snapshot(window, now)
                try:
                    _save_snapshot(path, snapshot)
                except OSError as exc:
                    logger.info("U.S. sector cache write unavailable (%s)", type(exc).__name__)
        except OSError as exc:
            logger.info("U.S. sector cache lock unavailable (%s)", type(exc).__name__)
            snapshot = _refresh_snapshot(window, now)
        _memo = (path, snapshot)
        return deepcopy(snapshot)
    finally:
        _REFRESH_LOCK.release()
