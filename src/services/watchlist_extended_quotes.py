"""Bounded, free US extended-session prices and OHLCV evidence."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
from typing import Iterable, Literal, Mapping, Sequence
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from src.core import trading_calendar
from src.services.alpaca_volume_data import _credentials, _read_page, alpaca_volume_symbol

logger = logging.getLogger(__name__)
_ET = ZoneInfo("America/New_York")
_ALPACA = "https://data.alpaca.markets/v2/stocks"
_ALPACA_TRADES_DOC = "https://docs.alpaca.markets/us/reference/stocklatesttrades-1"
_ALPACA_BARS_DOC = "https://docs.alpaca.markets/us/reference/stockbars"
_YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart"
_SIP_DELAY = timedelta(minutes=15)
_SIP_BARS_DELAY = timedelta(minutes=15, seconds=30)
_REGULAR_CLOSE_SETTLEMENT = timedelta(minutes=16)
_MAX_SYMBOLS = 64
_YAHOO_BATCH = 16
_YAHOO_PARALLEL = 8
_BAR_FIELDS = ("open", "high", "low", "close", "volume")
SessionPhase = Literal["premarket", "regular", "postmarket"]
PriceSource = Literal["alpaca_iex", "alpaca_sip_delayed", "yfinance"]
ChartSource = Literal["alpaca_sip_delayed", "yfinance"]
_DEFAULT_PROVIDERS: tuple[ChartSource, ...] = ("alpaca_sip_delayed", "yfinance")


@dataclass(frozen=True)
class ExtendedSession:
    phase: SessionPhase
    session_date: date
    starts_at: datetime
    ends_at: datetime
    reference_session_date: date
    reference_close_at: datetime


@dataclass(frozen=True)
class WatchlistSessionBar:
    starts_at: datetime
    ends_at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None


@dataclass(frozen=True)
class WatchlistSessionSeries:
    stock_code: str
    source: ChartSource
    source_url: str
    bars: tuple[WatchlistSessionBar, ...]


@dataclass(frozen=True)
class ExtendedWatchlistQuote:
    stock_code: str
    session_date: date
    phase: SessionPhase
    current_price: float
    provider_timestamp: datetime
    provider_date: date
    source: PriceSource
    source_url: str
    price_kind: Literal["trade", "bar_close"]
    observed_through: datetime
    change_percent: float | None = None
    reference_price: float | None = None
    reference_date: date | None = None
    reference_source: ChartSource | None = None
    reference_source_url: str | None = None


def _calendar():
    if not trading_calendar._XCALS_AVAILABLE:
        return None
    return trading_calendar.xcals.get_calendar(trading_calendar.MARKET_EXCHANGE["us"])


def display_session_date(now: datetime) -> date | None:
    """Use the current US exchange date or the latest earlier trading date."""
    if now.utcoffset() is None:
        return None
    try:
        calendar = _calendar()
        local_date = now.astimezone(_ET).date()
        return calendar.date_to_session(local_date, direction="previous").date() if calendar is not None else None
    except (ValueError, IndexError, OverflowError):
        return None


def _session_for_date(calendar, session_date: date, phase: SessionPhase) -> ExtendedSession | None:
    if not calendar.is_session(session_date):
        return None
    session = calendar.date_to_session(session_date)
    opened = calendar.session_open(session).to_pydatetime().astimezone(_ET)
    closed = calendar.session_close(session).to_pydatetime().astimezone(_ET)
    if phase == "postmarket":
        # NYSE Group late sessions close at 17:00 ET on published shortened days.
        late_close = time(17) if closed.time() < time(16) else time(20)
        return ExtendedSession(phase, session_date, closed, datetime.combine(session_date, late_close, _ET), session_date, closed)
    if phase == "regular":
        return ExtendedSession(phase, session_date, opened, closed, session_date, closed)
    if phase == "premarket":
        prior = calendar.previous_session(session)
        prior_close = calendar.session_close(prior).to_pydatetime().astimezone(_ET)
        return ExtendedSession(phase, session_date, datetime.combine(session_date, time(4), _ET), opened, prior.date(), prior_close)
    return None


def extended_session_for_date(session_date: date, phase: SessionPhase) -> ExtendedSession | None:
    """Get official-date ET bounds for a watchlist chart or stored phase quote."""
    try:
        calendar = _calendar()
        return _session_for_date(calendar, session_date, phase) if calendar is not None else None
    except (ValueError, IndexError, OverflowError):
        return None


def extended_session(now: datetime) -> ExtendedSession | None:
    """Return the active premarket or after-hours session, if any."""
    if now.utcoffset() is None:
        return None
    now = now.astimezone(_ET)
    try:
        calendar = _calendar()
        if calendar is None:
            return None
        for phase in ("premarket", "postmarket"):
            window = _session_for_date(calendar, now.date(), phase)
            if window and window.starts_at <= now < window.ends_at:
                return window
    except (ValueError, IndexError, OverflowError):
        pass
    return None


def _codes(symbols: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(code for raw in symbols if (code := alpaca_volume_symbol(raw))))[:_MAX_SYMBOLS]


def _number(value: object, *, zero: bool = False) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if isfinite(number) and (number >= 0 if zero else number > 0) else None


def _stamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(_ET) if stamp.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _epoch(value: object) -> datetime | None:
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    try:
        return datetime.fromtimestamp(value, _ET)
    except (OverflowError, OSError, ValueError):
        return None


def _utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _yahoo_link(symbol: str) -> str:
    return f"https://finance.yahoo.com/quote/{quote(symbol.replace('.', '-'), safe='')}/"


def _rotated_yahoo(codes: tuple[str, ...], now: datetime) -> tuple[str, ...]:
    if len(codes) <= _YAHOO_BATCH:
        return codes
    offset = (int(now.timestamp()) // 300 * _YAHOO_BATCH) % len(codes)
    return (codes[offset:] + codes[:offset])[:_YAHOO_BATCH]


async def _read(client: httpx.AsyncClient, url: str, params: dict[str, str], provider: str) -> dict:
    try:
        async with asyncio.timeout(4.0):
            return await _read_page(client, url, params)
    except (httpx.HTTPError, OSError, ValueError, TimeoutError, RecursionError) as exc:
        logger.debug("%s watchlist quote request unavailable (%s)", provider, type(exc).__name__)
        return {}


def _alpaca_headers(credentials: tuple[str, str]) -> dict[str, str]:
    key, secret = credentials
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret, "Accept-Encoding": "identity"}


def _parse_bars(
    rows: Iterable[tuple[datetime | None, Mapping]], *, session: ExtendedSession,
    through: datetime, interval: timedelta, source: ChartSource,
) -> tuple[WatchlistSessionBar, ...]:
    observed = {}
    for stamp, values in rows:
        if stamp is None or not session.starts_at <= stamp < session.ends_at or (stamp - session.starts_at) % interval:
            continue
        end = stamp + interval
        if end > through:
            continue
        opened, high, low, closed = (_number(values.get(field)) for field in _BAR_FIELDS[:4])
        if None in (opened, high, low, closed) or low > min(opened, closed) or high < max(opened, closed):
            continue
        volume = _number(values.get("volume"), zero=True)
        if volume == 0 and source == "yfinance" and session.phase != "regular":
            volume = None
        bar = WatchlistSessionBar(stamp, end, opened, high, low, closed, volume)
        previous = observed.setdefault(stamp, bar)
        if previous != bar:
            return ()
    return tuple(observed[stamp] for stamp in sorted(observed))


async def _alpaca_charts(
    client: httpx.AsyncClient, codes: tuple[str, ...], session: ExtendedSession,
    now: datetime, interval: timedelta,
) -> dict[str, WatchlistSessionSeries]:
    through = min(session.ends_at, now - _SIP_BARS_DELAY)
    slots = (through - session.starts_at) // interval
    if not codes or slots < 1:
        return {}
    batch_size = min(_MAX_SYMBOLS, max(1, 8_000 // slots))
    end = session.starts_at + interval * (slots - 1)
    interval_minutes = int(interval.total_seconds() // 60)
    params = {
        "timeframe": f"{interval_minutes}Min", "feed": "sip", "adjustment": "raw", "currency": "USD",
        "asof": session.session_date.isoformat(), "start": _utc(session.starts_at), "end": _utc(end), "limit": "10000",
    }
    batches = [codes[offset:offset + batch_size] for offset in range(0, len(codes), batch_size)]
    pages = await asyncio.gather(*(
        _read(client, f"{_ALPACA}/bars", {**params, "symbols": ",".join(batch)}, "Alpaca SIP") for batch in batches
    ))
    results = {}
    for batch, page in zip(batches, pages):
        data = page.get("bars")
        if page.get("next_page_token") or not isinstance(data, dict):
            continue
        for code in batch:
            raw = data.get(code)
            if not isinstance(raw, list):
                continue
            rows = (
                (_stamp(bar.get("t")), dict(zip(_BAR_FIELDS, (bar.get(key) for key in ("o", "h", "l", "c", "v")))))
                for bar in raw if isinstance(bar, dict)
            )
            bars = _parse_bars(rows, session=session, through=through, interval=interval, source="alpaca_sip_delayed")
            if bars:
                results[code] = WatchlistSessionSeries(code, "alpaca_sip_delayed", _ALPACA_BARS_DOC, bars)
    return results


async def _yahoo_chart(client: httpx.AsyncClient, code: str, start: datetime, end: datetime, interval: str) -> dict:
    ticker = code.replace(".", "-")
    payload = await _read(client, f"{_YAHOO_CHART}/{quote(ticker, safe='')}", {
        "period1": str(int(start.timestamp())), "period2": str(int(end.timestamp())),
        "interval": interval, "includePrePost": "true" if interval != "1d" else "false",
    }, "Yahoo Finance")
    chart = payload.get("chart")
    results = chart.get("result") if isinstance(chart, dict) and not chart.get("error") else None
    result = results[0] if isinstance(results, list) and len(results) == 1 and isinstance(results[0], dict) else None
    meta = result.get("meta") if result else None
    if (
        not isinstance(meta, dict) or meta.get("symbol") != ticker or meta.get("currency") != "USD"
        or meta.get("dataGranularity", interval) != interval
    ):
        return {}
    return result


def _yahoo_rows(chart: dict) -> Iterable[tuple[datetime | None, dict]]:
    stamps, indicators = chart.get("timestamp"), chart.get("indicators")
    quotes = indicators.get("quote") if isinstance(indicators, dict) else None
    rows = quotes[0] if isinstance(quotes, list) and len(quotes) == 1 else None
    if not isinstance(stamps, list) or not isinstance(rows, dict):
        return
    for index, stamp in enumerate(stamps):
        yield _epoch(stamp), {
            field: values[index] for field in _BAR_FIELDS
            if isinstance(values := rows.get(field), list) and index < len(values)
        }


async def _yahoo_charts(
    client: httpx.AsyncClient, codes: tuple[str, ...], session: ExtendedSession,
    now: datetime, interval: timedelta,
) -> dict[str, WatchlistSessionSeries]:
    through = min(session.ends_at, now)
    if not codes or through - session.starts_at < interval:
        return {}
    throttle = asyncio.Semaphore(_YAHOO_PARALLEL)
    interval_minutes = int(interval.total_seconds() // 60)

    async def fetch(code: str):
        async with throttle:
            chart = await _yahoo_chart(client, code, session.starts_at, through, f"{interval_minutes}m")
        bars = _parse_bars(_yahoo_rows(chart), session=session, through=through, interval=interval, source="yfinance")
        return code, WatchlistSessionSeries(code, "yfinance", _yahoo_link(code), bars)

    rows = await asyncio.gather(*(fetch(code) for code in _rotated_yahoo(codes, now)))
    return {code: series for code, series in rows if series.bars}


async def _session_charts(
    alpaca: httpx.AsyncClient | None, yahoo: httpx.AsyncClient, codes: tuple[str, ...],
    session: ExtendedSession, now: datetime, interval: timedelta, providers: Sequence[ChartSource],
) -> dict[str, WatchlistSessionSeries]:
    result = {}
    for provider in providers:
        missing = tuple(code for code in codes if code not in result)
        if not missing:
            break
        if provider == "alpaca_sip_delayed" and alpaca is not None:
            result.update(await _alpaca_charts(alpaca, missing, session, now, interval))
        elif provider == "yfinance":
            result.update(await _yahoo_charts(yahoo, missing, session, now, interval))
    return result


async def _with_chart_clients(codes, session, now, interval, providers):
    credentials = _credentials()
    async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"}, timeout=2.5, follow_redirects=False) as yahoo:
        if all(credentials) and "alpaca_sip_delayed" in providers:
            async with httpx.AsyncClient(headers=_alpaca_headers(credentials), timeout=2.5, follow_redirects=False) as alpaca:
                return await _session_charts(alpaca, yahoo, codes, session, now, interval, providers)
        return await _session_charts(None, yahoo, codes, session, now, interval, providers)


def fetch_watchlist_session_bars(
    symbols: Sequence[str], *, session: ExtendedSession, now: datetime, interval_minutes: int = 5,
    config=None, provider_order: Sequence[ChartSource] = _DEFAULT_PROVIDERS,
) -> dict[str, WatchlistSessionSeries]:
    """Fetch a coherent single-provider bar series per symbol in a background worker."""
    if now.utcoffset() is None or interval_minutes not in {1, 5, 15, 30}:
        return {}
    if extended_session_for_date(session.session_date, session.phase) != session:
        return {}
    codes = _codes(symbols)
    if not codes or now <= session.starts_at:
        return {}
    return asyncio.run(_with_chart_clients(codes, session, now, timedelta(minutes=interval_minutes), provider_order))


def fetch_watchlist_day_bars(
    symbol: str, *, sessions: Sequence[ExtendedSession], now: datetime,
    provider_order: Sequence[ChartSource] = _DEFAULT_PROVIDERS,
) -> dict[SessionPhase, WatchlistSessionSeries]:
    """Fetch one 5-minute window per provider and split it into verified phases."""
    code = alpaca_volume_symbol(symbol)
    ordered = sorted(sessions, key=lambda session: session.starts_at)
    if code is None or now.utcoffset() is None or not 1 <= len(ordered) <= 3:
        return {}
    if len({session.phase for session in ordered}) != len(ordered) or any(
        session.session_date != ordered[0].session_date or extended_session_for_date(session.session_date, session.phase) != session
        for session in ordered
    ):
        return {}

    async def fetch() -> dict[SessionPhase, WatchlistSessionSeries]:
        result: dict[SessionPhase, WatchlistSessionSeries] = {}
        interval = timedelta(minutes=5)
        for provider in provider_order:
            missing = [session for session in ordered if session.phase not in result]
            if not missing:
                break
            # This temporary envelope only coalesces the call. The actual
            # session boundaries and quote volume semantics are applied below.
            envelope = replace(missing[0], phase="regular", ends_at=missing[-1].ends_at)
            series = (await _with_chart_clients((code,), envelope, now, interval, (provider,))).get(code)
            if series is None:
                continue
            rows = tuple((bar.starts_at, {field: getattr(bar, field) for field in _BAR_FIELDS}) for bar in series.bars)
            for session in missing:
                bars = _parse_bars(rows, session=session, through=now, interval=interval, source=series.source)
                if bars:
                    result[session.phase] = replace(series, bars=bars)
        return result

    return asyncio.run(fetch())


async def _alpaca_latest(client: httpx.AsyncClient, codes: tuple[str, ...], session: ExtendedSession, now: datetime):
    feeds: tuple[tuple[PriceSource, str, datetime], ...] = (
        ("alpaca_iex", "iex", now), ("alpaca_sip_delayed", "delayed_sip", now - _SIP_DELAY),
    )
    pages = await asyncio.gather(*(
        _read(client, f"{_ALPACA}/trades/latest", {"symbols": ",".join(codes), "feed": feed, "currency": "USD"}, "Alpaca")
        for _, feed, _ in feeds
    ))
    quotes = {}
    for (provider, _, cutoff), page in zip(feeds, pages):
        trades = page.get("trades")
        if not isinstance(trades, dict):
            continue
        for code in codes:
            trade = trades.get(code)
            if not isinstance(trade, dict):
                continue
            stamp, price = _stamp(trade.get("t")), _number(trade.get("p"))
            if stamp is None or price is None or not session.starts_at <= stamp < session.ends_at or stamp > cutoff:
                continue
            conditions = trade.get("c")
            closing_print = isinstance(conditions, list) and any(code in ("M", "6") for code in conditions)
            if session.phase == "postmarket" and (stamp == session.starts_at or closing_print):
                # Regular closing prints can arrive at the first after-hours timestamps.
                continue
            if code not in quotes or quotes[code][0] < stamp:
                quotes[code] = (stamp, price, provider)
    return quotes


async def _alpaca_reference(client: httpx.AsyncClient, codes: tuple[str, ...], session: ExtendedSession, now: datetime):
    if not codes or now < session.reference_close_at + _SIP_BARS_DELAY:
        return {}
    day = session.reference_session_date
    page = await _read(client, f"{_ALPACA}/bars", {
        "symbols": ",".join(codes), "timeframe": "1Day", "feed": "sip", "adjustment": "raw", "currency": "USD",
        "asof": day.isoformat(), "start": _utc(datetime.combine(day, time.min, _ET)),
        "end": _utc(session.reference_close_at), "limit": "10000",
    }, "Alpaca SIP")
    data = page.get("bars")
    if page.get("next_page_token") or not isinstance(data, dict):
        return {}
    closes = {}
    for code in codes:
        items = data.get(code)
        if not isinstance(items, list):
            continue
        prices = {
            _number(row.get("c")) for row in items if isinstance(row, dict)
            and (stamp := _stamp(row.get("t"))) is not None and stamp.date() == day and stamp.time() == time.min
        }
        if len(prices) == 1 and None not in prices:
            closes[code] = prices.pop()
    return closes


async def _yahoo_reference(client: httpx.AsyncClient, codes: tuple[str, ...], session: ExtendedSession, now: datetime):
    if not codes or now < session.reference_close_at + _REGULAR_CLOSE_SETTLEMENT:
        return {}
    day = session.reference_session_date
    start = datetime.combine(day, time.min, _ET)
    end = datetime.combine(day + timedelta(days=1), time.min, _ET)
    throttle = asyncio.Semaphore(_YAHOO_PARALLEL)

    async def fetch(code: str):
        async with throttle:
            chart = await _yahoo_chart(client, code, start, end, "1d")
        prices = {_number(row.get("close")) for stamp, row in _yahoo_rows(chart) if stamp is not None and stamp.date() == day}
        return code, prices.pop() if len(prices) == 1 and None not in prices else None

    references = await asyncio.gather(*(fetch(code) for code in _rotated_yahoo(codes, now)))
    return {code: price for code, price in references if price is not None}


async def _extended_quotes(alpaca, yahoo, codes, session, now) -> dict[str, ExtendedWatchlistQuote]:
    latest = await _alpaca_latest(alpaca, codes, session, now) if alpaca is not None and now < session.ends_at else {}
    missing = tuple(code for code in codes if code not in latest)
    charts = await _session_charts(alpaca, yahoo, missing, session, now, timedelta(minutes=5), _DEFAULT_PROVIDERS)
    alpaca_codes = tuple(code for code in codes if code in latest or code in charts and charts[code].source == "alpaca_sip_delayed")
    yahoo_codes = tuple(code for code, series in charts.items() if series.source == "yfinance")
    yahoo_task = _yahoo_reference(yahoo, yahoo_codes, session, now)
    if alpaca is not None:
        alpaca_ref, yahoo_ref = await asyncio.gather(_alpaca_reference(alpaca, alpaca_codes, session, now), yahoo_task)
    else:
        alpaca_ref, yahoo_ref = {}, await yahoo_task
    result = {}
    for code in codes:
        if code in latest:
            stamp, price, provider = latest[code]
            source_url, kind, through = _ALPACA_TRADES_DOC, "trade", stamp
        elif code in charts:
            series = charts[code]
            bar = series.bars[-1]
            stamp, price, provider = bar.starts_at, bar.close, series.source
            source_url, kind, through = series.source_url, "bar_close", bar.ends_at
        else:
            continue
        ref_source = "yfinance" if provider == "yfinance" else "alpaca_sip_delayed"
        reference = yahoo_ref.get(code) if provider == "yfinance" else alpaca_ref.get(code)
        change = (price / reference - 1) * 100 if reference is not None else None
        ref_url = _yahoo_link(code) if ref_source == "yfinance" else _ALPACA_BARS_DOC
        result[code] = ExtendedWatchlistQuote(
            code, session.session_date, session.phase, price, stamp, stamp.date(), provider, source_url, kind, through,
            change_percent=round(change, 4) if change is not None and isfinite(change) else None,
            reference_price=reference, reference_date=session.reference_session_date if reference is not None else None,
            reference_source=ref_source if reference is not None else None,
            reference_source_url=ref_url if reference is not None else None,
        )
    return result


async def _with_quote_clients(codes, session, now):
    credentials = _credentials()
    async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"}, timeout=2.5, follow_redirects=False) as yahoo:
        if all(credentials):
            async with httpx.AsyncClient(headers=_alpaca_headers(credentials), timeout=2.5, follow_redirects=False) as alpaca:
                return await _extended_quotes(alpaca, yahoo, codes, session, now)
        return await _extended_quotes(None, yahoo, codes, session, now)


def fetch_extended_watchlist_quotes(
    symbols: Sequence[str], *, session: ExtendedSession, now: datetime, config=None,
) -> dict[str, ExtendedWatchlistQuote]:
    """Fetch current trades or exact historical phase bars with a date-matched regular close."""
    if now.utcoffset() is None or session.phase not in {"premarket", "postmarket"}:
        return {}
    if extended_session_for_date(session.session_date, session.phase) != session:
        return {}
    codes = _codes(symbols)
    if not codes or now < session.starts_at:
        return {}
    return asyncio.run(_with_quote_clients(codes, session, now))
