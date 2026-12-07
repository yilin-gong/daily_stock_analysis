"""Attribute the last completed U.S. session's marked P&L to sectors."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, ROUND_FLOOR
from math import fsum, isfinite
from typing import Any

from src.core.trading_calendar import get_market_now
from src.repositories.portfolio_repo import PortfolioReplayEvents, PortfolioRepository
from src.services.portfolio_market_quotes import (
    completed_us_session, get_us_portfolio_history_with_splits, get_us_portfolio_raw_history,
)
from src.services.portfolio_sectors import get_us_portfolio_sectors
from src.services.portfolio_service import PortfolioService


_QUANTITY_EPSILON = 1e-7
_MAX_ACCOUNTS = 400
_MAX_EVENTS = 2000
_MAX_LOOKBACK_DAYS = 14
_PRICE_WAIT_SECONDS = 1.0
_EXCLUSION_REASONS = ("missing_prices", "missing_fx", "stale_fx", "unsupported_events")


@dataclass
class _PositionWindow:
    snapshot_quantity: float = 0.0
    later_delta: float = 0.0
    session_delta: float = 0.0
    trade_cash: list[float] = field(default_factory=list)
    dividend_per_share: list[float] = field(default_factory=list)
    session_traded: bool = False
    unsupported: bool = False

    @property
    def closing_quantity(self) -> float:
        return self.snapshot_quantity - self.later_delta

    @property
    def opening_quantity(self) -> float:
        return self.closing_quantity - self.session_delta

    @property
    def participates(self) -> bool:
        return (
            abs(self.opening_quantity) > _QUANTITY_EPSILON
            or abs(self.closing_quantity) > _QUANTITY_EPSILON
            or self.session_traded
        )


def empty_sector_daily_pnl(currency: str, reason: str) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "reason": reason,
        "refresh_pending": False,
        "market": "us",
        "currency": currency,
        "session_date": None,
        "reference_date": None,
        "price_source": None,
        "total_pnl_base": None,
        "position_count": 0,
        "priced_count": 0,
        "classified_count": 0,
        "rows": [],
        "exclusions": dict.fromkeys(_EXCLUSION_REASONS, 0),
    }


def _symbol_key(symbol: str) -> str:
    return symbol.strip().upper().removesuffix(".US").replace("-", ".")


def _position_key(account_id: int, symbol: str, currency: str) -> tuple[int, str, str]:
    return account_id, _symbol_key(symbol), currency.strip().upper()


def _record_trade(window: _PositionWindow, trade: Any, session: date) -> None:
    window.session_traded |= trade.trade_date <= session
    quantity, price = float(trade.quantity), float(trade.price)
    fee, tax = float(trade.fee or 0), float(trade.tax or 0)
    sign = {"buy": 1, "sell": -1}.get(trade.side)
    if sign is None or not all(isfinite(value) for value in (quantity, price, fee, tax)) or quantity <= 0 or price <= 0:
        window.unsupported = True
        return
    if trade.trade_date > session:
        window.later_delta += sign * quantity
        return
    window.session_delta += sign * quantity
    window.trade_cash.append(-sign * quantity * price - fee - tax)
    # Trades recorded between exchange sessions lack an execution time. A
    # weekend/holiday entry cannot safely be assigned to the target close.
    window.unsupported |= trade.trade_date != session


def _record_corporate_action(window: _PositionWindow, action: Any, session: date) -> None:
    if action.action_type == "split_adjustment":
        # Yahoo's Close series can use a different share basis across splits.
        # Leave these lots out until we can verify settlement on both sides.
        window.unsupported |= action.split_ratio != 1
    elif action.effective_date <= session:
        if action.action_type == "cash_dividend" and action.effective_date == session:
            per_share = float(action.cash_dividend_per_share or 0)
            if isfinite(per_share) and per_share >= 0:
                window.dividend_per_share.append(per_share)
                return
        window.unsupported = True


def build_sector_daily_pnl(
    snapshot: dict[str, Any], *, as_of: date, repo: PortfolioRepository, portfolio_service: PortfolioService,
    replay_events: dict[int, PortfolioReplayEvents],
) -> dict[str, Any]:
    """Mark portfolio trades and holdings at two actual exchange closes.

    Opening and closing shares come from the scoped position snapshot and
    dated trade lots. A position sold in full can contribute. Net execution
    cash and recorded dividends belong to their security; account cash
    movements are outside this stock attribution. Convert each closing mark
    and cash flow using FX effective on that date.
    """
    currency = snapshot.get("currency") or "CNY"
    result = empty_sector_daily_pnl(currency, "no_positions")
    accounts = snapshot.get("accounts", [])
    if not accounts:
        return result
    if any(
        position.get("market", account.get("market")) != "us"
        for account in accounts for position in account.get("positions", [])
    ):
        return {**result, "reason": "unsupported_market"}
    if not any(account.get("market") == "us" or account.get("positions") for account in accounts):
        return {**result, "reason": "unsupported_market"}

    session = completed_us_session(as_of)
    latest_session = completed_us_session(get_market_now("us").date())
    reference = completed_us_session(session - timedelta(days=1)) if session else None
    if session is None or reference is None or latest_session is None:
        return {**result, "reason": "market_calendar_unavailable"}
    historical = session < latest_session
    result.update(session_date=session.isoformat(), reference_date=reference.isoformat())
    account_ids = {int(account["account_id"]) for account in accounts}
    if len(account_ids) > _MAX_ACCOUNTS or (as_of - reference).days > _MAX_LOOKBACK_DAYS:
        return {**result, "reason": "unsupported_events"}
    if not account_ids.issubset(replay_events):
        return {**result, "reason": "incomplete_coverage"}
    ledger = [replay_events[account_id] for account_id in sorted(account_ids)]
    trades = [trade for account in ledger for trade in account.trades if trade.trade_date > reference]
    actions = [action for account in ledger for action in account.actions if action.effective_date > reference]
    if not historical:
        actions.extend(split for account in ledger for split in account.later_splits)
    if len(trades) + len(actions) > _MAX_EVENTS:
        return {**result, "reason": "unsupported_events"}
    if any(trade.market != "us" and trade.trade_date <= session for trade in trades):
        return {**result, "reason": "unsupported_market"}

    windows: dict[tuple[int, str, str], _PositionWindow] = {}
    for account in accounts:
        for position in account.get("positions", []):
            key = _position_key(account["account_id"], position["symbol"], position["currency"])
            windows.setdefault(key, _PositionWindow()).snapshot_quantity += float(position["quantity"])
    for trade in trades:
        if trade.market == "us":
            key = _position_key(trade.account_id, trade.symbol, trade.currency)
            _record_trade(windows.setdefault(key, _PositionWindow()), trade, session)
    for action in actions:
        if action.market == "us":
            key = _position_key(action.account_id, action.symbol, action.currency)
            _record_corporate_action(windows.setdefault(key, _PositionWindow()), action, session)

    participants = {key: window for key, window in windows.items() if window.participates}
    if not participants:
        return result
    return _price_contributions(
        result, participants, reference, session, portfolio_service, repo=repo,
        account_ids=account_ids, cost_method=snapshot["cost_method"], historical=historical,
    )


def _cached_closes(
    repo: PortfolioRepository, account_ids: set[int], *, dates: tuple[date, date], cost_method: str,
) -> dict[tuple[str, date], float]:
    marks: dict[tuple[str, date], float] = {}
    conflicts: set[tuple[str, date]] = set()
    for day, raw in repo.list_sector_pnl_snapshot_payloads(account_ids, dates=dates, cost_method=cost_method):
        try:
            snapshot = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("positions"), list):
            continue
        for position in snapshot["positions"]:
            if not isinstance(position, dict) or (
                position.get("market") != "us"
                or position.get("price_provider") != "yfinance"
                or position.get("price_source") != "history_close"
                or position.get("price_available") is not True
                or position.get("price_stale") is not False
                or position.get("price_date") != day.isoformat()
            ):
                continue
            symbol, price = position.get("symbol"), position.get("last_price")
            if not isinstance(symbol, str) or not symbol or not _valid_close(price):
                continue
            key = _symbol_key(symbol), day
            if key in marks and marks[key] != price:
                conflicts.add(key)
            marks[key] = price
    return {key: price for key, price in marks.items() if key not in conflicts}


def _price_contributions(
    result: dict[str, Any],
    participants: dict[tuple[int, str, str], _PositionWindow],
    reference: date,
    session: date,
    portfolio_service: PortfolioService,
    *,
    repo: PortfolioRepository,
    account_ids: set[int],
    cost_method: str,
    historical: bool,
) -> dict[str, Any]:
    symbols = sorted({
        symbol for (_, symbol, _), window in participants.items()
        if not window.unsupported and (
            window.opening_quantity > _QUANTITY_EPSILON or window.closing_quantity > _QUANTITY_EPSILON
        )
    })
    read_history = get_us_portfolio_raw_history if historical else get_us_portfolio_history_with_splits
    history = read_history(symbols, reference, session, wait_seconds=_PRICE_WAIT_SECONDS) if symbols else None
    split_history = history
    if historical and history and (history.closes or history.pending):
        # Raw bars avoid rescaling from later splits. We still need evidence
        # about a split during the actual holding interval.
        split_history = get_us_portfolio_history_with_splits(symbols, reference, session, wait_seconds=0.0)
    prices = history.closes if history else {}
    closed_marks = (
        _cached_closes(repo, account_ids, dates=(reference, session), cost_method=cost_method)
        if not historical and any(
            reference not in prices.get(symbol, {}) or session not in prices.get(symbol, {}) for symbol in symbols
        )
        else {}
    )
    currency = result["currency"]
    fx: dict[tuple[str, date], tuple[float, str | None]] = {}

    def convert(amount: float, source_currency: str, day: date) -> tuple[float, str | None]:
        if not isfinite(amount):
            return 0.0, "unsupported_events"
        if amount == 0:
            return 0.0, None
        key = source_currency, day
        if key not in fx:
            rate, stale, source = portfolio_service.convert_amount(
                amount=1.0, from_currency=source_currency, to_currency=currency, as_of_date=day,
            )
            reason = None
            if source == "missing_rate" or not isfinite(rate) or rate <= 0:
                reason = "missing_fx"
            elif stale:
                reason = "stale_fx"
            fx[key] = rate, reason
        rate, reason = fx[key]
        return amount * rate, reason

    priced: list[tuple[str, float]] = []
    uses_price = False
    for (_, symbol, trade_currency), window in participants.items():
        opening, closing = window.opening_quantity, window.closing_quantity
        splits = split_history.splits.get(symbol, ()) if split_history else ()
        if (
            window.unsupported
            or any(day > reference and (not historical or day <= session) for day in splits)
            or not all(isfinite(qty) and qty >= -_QUANTITY_EPSILON for qty in (opening, closing))
        ):
            result["exclusions"]["unsupported_events"] += 1
            continue
        opening = 0.0 if opening <= _QUANTITY_EPSILON else opening
        closing = 0.0 if closing <= _QUANTITY_EPSILON else closing
        reference_close = prices.get(symbol, {}).get(reference, closed_marks.get((symbol, reference), 0.0))
        target_close = prices.get(symbol, {}).get(session, closed_marks.get((symbol, session), 0.0))
        if (
            (opening and not _valid_close(reference_close)) or (closing and not _valid_close(target_close))
            or (
                historical and (opening or closing) and (
                    not split_history or session not in split_history.split_checked_dates.get(symbol, ())
                )
            )
        ):
            result["exclusions"]["missing_prices"] += 1
            continue
        settlement = fsum(window.trade_cash) + opening * fsum(window.dividend_per_share)
        values = [
            convert(closing * target_close if closing else 0.0, "USD", session),
            convert(-opening * reference_close if opening else 0.0, "USD", reference),
            convert(settlement, trade_currency, session),
        ]
        reason = next((error for _, error in values if error), None)
        if reason:
            result["exclusions"][reason] += 1
            continue
        pnl = fsum(value for value, _ in values)
        if not isfinite(pnl):
            result["exclusions"]["unsupported_events"] += 1
            continue
        priced.append((symbol, pnl))
        uses_price |= bool(opening or closing)

    result.update(
        position_count=len(participants),
        priced_count=len(priced),
        price_source=("alpaca_daily_close" if historical else "yfinance_daily_close") if uses_price else None,
        refresh_pending=bool((history and history.pending) or (split_history and split_history.pending)),
    )
    if not priced:
        reasons = [name for name, count in result["exclusions"].items() if count]
        return {**result, "reason": reasons[0] if len(reasons) == 1 else "incomplete_coverage"}

    sectors = get_us_portfolio_sectors(sorted({symbol for symbol, _ in priced}), wait_seconds=0.0)
    contributions: dict[str | None, list[float]] = {}
    for symbol, pnl in priced:
        item = sectors.get(symbol)
        sector = item.name if item is not None and item.status == "available" else None
        contributions.setdefault(sector, []).append(pnl)
    total = sum(Decimal(str(value)) for _, value in priced).quantize(Decimal("0.01"))
    rows = _reconcile_sector_amounts(contributions, total)
    rows.sort(key=lambda row: (row["sector"] is None, -row["pnl_base"], row["sector"] or ""))
    is_complete = len(priced) == len(participants)
    return {
        **result,
        "status": "available" if is_complete else "partial",
        "reason": None if is_complete else "incomplete_coverage",
        "refresh_pending": result["refresh_pending"] or any(item.status == "pending" for item in sectors.values()),
        "total_pnl_base": float(total) or 0.0,
        "classified_count": len(priced) - len(contributions.get(None, [])),
        "rows": rows,
    }


def _reconcile_sector_amounts(contributions: dict[str | None, list[float]], total: Decimal) -> list[dict[str, Any]]:
    """Allocate cent residual using fractional cents, keeping the aggregate independent of categories."""
    group_cents = {sector: sum(Decimal(str(value)) for value in values) * 100 for sector, values in contributions.items()}
    rounded_down = {sector: int(value.to_integral_value(rounding=ROUND_FLOOR)) for sector, value in group_cents.items()}
    outstanding = int(total * 100) - sum(rounded_down.values())
    remainders = sorted(
        group_cents,
        key=lambda sector: (-(group_cents[sector] - rounded_down[sector]), sector is None, sector or ""),
    )
    for sector in remainders[:outstanding]:
        rounded_down[sector] += 1
    return [
        {"sector": sector, "pnl_base": cents / 100, "position_count": len(contributions[sector])}
        for sector, cents in rounded_down.items()
    ]


def _valid_close(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value) and value > 0
