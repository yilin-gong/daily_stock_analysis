"""Combine verifiable current and historical inputs for cash-adjusted P/B."""

import logging
from datetime import date, datetime, timezone
from typing import Any

from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.services.operating_book_history import load_operating_book_history
from src.services.operating_book_math import calculate_operating_book
from src.services.stock_valuation import _FINANCIAL_SECTORS, _FUND_TYPES, _proven_metrics, _share_basis_unverified
from src.services.us_valuation_inputs import get_us_valuation_inputs


logger = logging.getLogger(__name__)
_LEDGER = {"book_value": "book_value", "cash": "cash", "revenue": "revenue_ttm"}
_CURRENT_METRICS = {*_LEDGER, "price", "shares_outstanding", "market_cap", "preferred_equity"}


def _day(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _proven_ledger(metrics: dict, latest: dict, *, today: date) -> tuple[dict, str | None]:
    current_books = {key: metrics[key] for key in _LEDGER if key in metrics}
    periods = {_day(item.get("period_end")) for item in current_books.values()}
    book_period = _day(current_books.get("book_value", {}).get("period_end"))
    preferred = metrics.get("preferred_equity") or {}
    explicit_zero = preferred.get("value") == 0 and _day(preferred.get("period_end")) == book_period
    basis = (current_books.get("book_value", {}).get("basis") or "").casefold()
    latest_day = _day(latest.get("fiscal_end"))
    current_verified = (
        book_period and periods == {book_period} and len(current_books) == len(_LEDGER) and book_period <= today
        and (explicit_zero or any(scope in basis for scope in ("common equity", "common shareholders", "ordinary equity")))
    )
    if current_verified and (latest_day is None or latest_day <= book_period):
        return current_books, None
    preferred_day = _day(preferred.get("period_end"))
    if preferred.get("value", 0) > 0 and preferred_day and (latest_day is None or preferred_day > latest_day):
        return (current_books, None) if current_verified else ({}, "common_book_unverified")
    if latest_day and latest_day <= today:
        confirmed = _proven_metrics({
            key: {
                "value": latest.get(field), "source": "SEC EDGAR", "url": latest.get("sec_url"),
                "period_end": latest_day, "known_by": latest.get("filed_at"),
                "basis": "Verified common equity" if key == "book_value" else (
                    "Trailing four verified fiscal quarters" if key == "revenue" else "Reported cash and cash equivalents"
                ),
            }
            for key, field in _LEDGER.items()
        })
        if set(confirmed) == set(_LEDGER):
            return confirmed, "earlier_verified_common_book" if book_period and latest_day < book_period else None
    if current_verified:
        return current_books, None
    if len(current_books) == len(_LEDGER) and len(periods) > 1:
        return {}, "mismatched_fiscal_periods"
    return {}, "common_book_unverified" if "book_value" in current_books else "missing_book_value"


def _latest_shares(latest: dict, *, quote_date: date | None) -> dict:
    shares_date = _day(latest.get("share_date"))
    if not shares_date or not quote_date or _day(latest.get("shares_session")) != quote_date or shares_date > quote_date:
        return {}
    return _proven_metrics({"shares_outstanding": {
        "value": latest.get("shares_outstanding"), "source": "SEC EDGAR", "url": latest.get("share_url"),
        "period_end": shares_date, "basis": f"Verified issuer common shares on the {quote_date} split basis",
    }})


def build_operating_book_valuation(stock_code: str, *, assumptions: dict, db_manager=None) -> dict:
    """Return a separate operating-book scenario without running or modifying stock analysis."""
    now = datetime.now(timezone.utc)
    symbol = alpaca_volume_symbol(stock_code)
    if symbol is None:
        return {"symbol": stock_code.strip().upper()[:24], "as_of": now, "assumptions": assumptions,
                "status": "unsupported", "reason": "unsupported_symbol"}

    data = get_us_valuation_inputs(symbol, as_of=now, db_manager=db_manager)
    metrics = _proven_metrics({key: value for key, value in (data.get("metrics") or {}).items() if key in _CURRENT_METRICS})
    warnings = list(data.get("warnings") or [])
    view = {
        "symbol": symbol, "company_name": data.get("company_name"), "currency": data.get("currency"),
        "as_of": data.get("as_of") or now, "price_date": data.get("price_date"), "assumptions": assumptions,
        "metrics": metrics, "warnings": warnings,
    }
    if data.get("status") == "unsupported" or (data.get("asset_type") or "").casefold() in _FUND_TYPES:
        return {**view, "status": "unsupported", "reason": data.get("reason") or "unsupported_instrument"}
    if data.get("status") == "pending" and not metrics:
        return {**view, "status": "pending", "reason": data.get("reason") or "provider_pending"}
    if data.get("currency") not in (None, "USD"):
        return {**view, "status": "unsupported", "reason": "financial_currency_unverified"}
    if data.get("is_financial") or (data.get("sector") or "").casefold() in _FINANCIAL_SECTORS:
        return {**view, "status": "unsupported", "reason": "financial_company_book_unsupported"}

    now = datetime.now(timezone.utc)
    try:
        history = load_operating_book_history(symbol, as_of=now, db_manager=db_manager)
    except Exception as exc:
        logger.warning("Operating-book history unavailable: %s", type(exc).__name__)
        history = {"samples": [], "reason": "history_provider_unavailable"}
    latest = history.get("latest") or {}
    ledger, book_reason = _proven_ledger(metrics, latest, today=now.date())
    if ledger:
        metrics.update(ledger)
        if book_reason:
            warnings.append(book_reason)
        if "shares_outstanding" not in metrics:
            metrics.update(_latest_shares(latest, quote_date=_day(view["price_date"])))
        view["currency"] = "USD"
        view["as_of"] = now

    values = {key: value["value"] for key, value in metrics.items() if key not in _LEDGER or key in ledger}
    if history.get("reason") == "unverified_share_scope" or _share_basis_unverified(values):
        values.pop("shares_outstanding", None)
        metrics.pop("shares_outstanding", None)
        warnings.append("share_basis_unverified")
    model = calculate_operating_book(values, history.get("samples") or [], **assumptions)
    if not ledger:
        model["reason"] = book_reason
    model["history"]["reason"] = history.get("reason") if model["history"]["count"] < model["history"]["minimum"] else None
    return {**view, **model}
