"""Coherent closed-session US stock, market and sector price comparisons."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
from math import isfinite
from typing import Literal

from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.services.screening_scorecard_prices import (
    SCORECARD_DAILY_BAR_DELAY,
    ScorecardDailyBar,
    get_scorecard_prices,
)
from src.services.us_sector_snapshot import _SECTORS, _completed_window
from src.storage import DatabaseManager

logger = logging.getLogger(__name__)
_PRICE_BASIS = "split_dividend_adjusted"
_BENCHMARK = "SPY"
_YAHOO = "yfinance_adjusted"
_ALPACA = "alpaca_sip_all"
_SOURCE_URLS = {
    _YAHOO: "https://finance.yahoo.com/quote/{symbol}/history/",
    _ALPACA: "https://docs.alpaca.markets/reference/stockbars",
}
_SECTOR_ALIASES = {
    "technology": "information_technology", "financial_services": "financials",
    "consumer_cyclical": "consumer_discretionary", "consumer_defensive": "consumer_staples",
    "healthcare": "health_care", "basic_materials": "materials",
}
_SECTOR_ETFS = {key: (symbol, label) for key, label, symbol, _, _ in _SECTORS}
_ROLE = Literal["stock", "market", "sector"]


@dataclass(frozen=True)
class StockMoveSeries:
    role: _ROLE
    symbol: str
    label: str
    change_pct: float
    source: str
    source_url: str
    previous_close: float
    close: float
    price_basis: str = _PRICE_BASIS
    basis: Literal["completed_daily_close"] = "completed_daily_close"


@dataclass(frozen=True)
class StockMoveComparisons:
    session_date: date | None = None
    prior_session_date: date | None = None
    series: tuple[StockMoveSeries, ...] = ()
    refresh_pending: bool = False


def _sector_etf(sector: str) -> tuple[str, str] | None:
    if not isinstance(sector, str):
        return None
    key = re.sub(r"[ -]+", "_", sector.strip().lower())
    return _SECTOR_ETFS.get(_SECTOR_ALIASES.get(key, key))


def _verified_sector(context: Mapping | None) -> tuple[str, str] | None:
    if not isinstance(context, Mapping) or context.get("market") != "us" or context.get("provider") != "yfinance":
        return None
    boards = context.get("belong_boards")
    if not isinstance(boards, list):
        return None
    # The existing Yahoo fundamentals adapter marks sector rows as 行业 and
    # more specific industries as 概念. An industry label alone is insufficient.
    matches = {
        classified for board in boards if isinstance(board, Mapping) and board.get("type") == "行业"
        and (classified := _sector_etf(board.get("name"))) is not None
    }
    return next(iter(matches)) if len(matches) == 1 else None


def _close(value: object) -> float | None:
    return float(value) if isinstance(value, (float, int)) and not isinstance(value, bool) and isfinite(value) and value > 0 else None


def _pair(
    bars: Mapping[date, ScorecardDailyBar], sessions: tuple[date, date], *,
    role: _ROLE, symbol: str, label: str,
) -> StockMoveSeries | None:
    old, new = (bars.get(day) for day in sessions)
    if old is None or new is None or old.source != new.source or new.source not in _SOURCE_URLS:
        return None
    previous, current = _close(old.close), _close(new.close)
    if previous is None or current is None:
        return None
    change_pct = (current / previous - 1.0) * 100.0
    if not isfinite(change_pct):
        return None
    link = _SOURCE_URLS[new.source].format(symbol=symbol.replace(".", "-"))
    return StockMoveSeries(role, symbol, label, change_pct, new.source, link, previous, current)


def get_stock_move_comparisons(
    stock_code: str, *, db_manager: DatabaseManager, now: datetime | None = None,
    sector: str | None = None, fundamental_context: Mapping | None = None,
    target_session: date | str | None = None,
) -> StockMoveComparisons:
    """Compare one confirmed US ticker against SPY and its verified sector ETF.

    The caller supplies an aware report clock and, when known, the date of
    its completed stock bar. Sector labels passed explicitly are trusted
    instrument metadata. Otherwise use the existing verified US fundamentals.
    """
    stamp = now or datetime.now(timezone.utc)
    code = alpaca_volume_symbol(stock_code) if isinstance(stock_code, str) else None
    if code is None or code == _BENCHMARK or stamp.utcoffset() is None:
        return StockMoveComparisons()
    window = _completed_window(stamp)
    if window is None:
        return StockMoveComparisons()
    if target_session is not None and target_session not in (window.latest, window.latest.isoformat()):
        return StockMoveComparisons()
    sessions = (window.previous, window.latest)
    empty = StockMoveComparisons(window.latest, window.previous)
    if stamp < window.latest_close + SCORECARD_DAILY_BAR_DELAY:
        return empty

    sector_etf = _sector_etf(sector) if sector is not None else _verified_sector(fundamental_context)
    comparators: list[tuple[_ROLE, str, str]] = [("market", _BENCHMARK, "S&P 500 ETF (SPY)")]
    if sector_etf and sector_etf[0] != code:
        symbol, sector_name = sector_etf
        comparators.append(("sector", symbol, f"{sector_name} ETF ({symbol})"))
    try:
        result = get_scorecard_prices(db_manager, [code, *(symbol for _, symbol, _ in comparators)], sessions=sessions)
    except Exception as exc:
        logger.debug("US stock comparison cache unavailable (%s)", type(exc).__name__)
        return empty
    if result.price_basis != _PRICE_BASIS:
        return empty

    stock = _pair(result.bars.get(code, {}), sessions, role="stock", symbol=code, label=code)
    if stock is None:
        return StockMoveComparisons(window.latest, window.previous, refresh_pending=result.refresh_pending)
    matches = []
    for role, symbol, label in comparators:
        candidate = _pair(result.bars.get(symbol, {}), sessions, role=role, symbol=symbol, label=label)
        if candidate is not None and candidate.source == stock.source:
            matches.append(candidate)
    return StockMoveComparisons(
        window.latest, window.previous, (stock, *matches) if matches else (), result.refresh_pending,
    )
