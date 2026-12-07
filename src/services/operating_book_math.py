"""Cash-adjusted common-book valuation on verified, time-aligned issuer inputs."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import Any

from src.utils.data_processing import normalize_non_finite_json_values


_MINIMUM_SAMPLES = 8
_MAXIMUM_SAMPLES = 20
_PERCENTILES = (25, 50, 75)
_VALUATION_FIELDS = (
    "operating_cash_reserve", "excess_cash", "recognized_cash", "operating_book", "operating_value",
    "selected_multiple", "multiple_source", "equity_value", "fair_value", "upside_pct", "low", "high",
)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _cash_components(cash: float, revenue: float, months: float, realization: float) -> dict[str, float]:
    reserve = min(cash, revenue / 12 * months)
    excess = cash - reserve
    return {"operating_cash_reserve": reserve, "excess_cash": excess, "recognized_cash": excess * realization}


def _fiscal_end(raw: Any) -> date | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == raw else None


def _file_order(raw: Any) -> datetime:
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00")) if isinstance(raw, str) else raw
        if isinstance(parsed, datetime) and parsed.utcoffset() is not None:
            return parsed.astimezone(timezone.utc)
        if isinstance(parsed, datetime) and _fiscal_end(raw) is not None:
            return parsed.replace(tzinfo=timezone.utc)
    except (OverflowError, ValueError):
        pass
    return datetime.min.replace(tzinfo=timezone.utc)


def _history_samples(
    candidates: Sequence[Mapping], months: float, realization: float,
) -> list[dict[str, Any]]:
    # Resolve one source revision per fiscal date before applying the ratio filter.
    by_date: dict[date, tuple[datetime, Mapping]] = {}
    for row in candidates:
        if not isinstance(row, Mapping):
            continue
        fiscal_end = _fiscal_end(row.get("fiscal_end"))
        if fiscal_end is None:
            continue
        filed = _file_order(row.get("filed_at"))
        previous = by_date.get(fiscal_end)
        if previous is None or filed > previous[0]:
            by_date[fiscal_end] = (filed, row)

    records = []
    for fiscal_end in sorted(by_date, reverse=True):
        _, row = by_date[fiscal_end]
        book, cash, revenue, cap = (_number(row.get(key)) for key in ("book_value", "cash", "revenue_ttm", "market_cap"))
        if book is None or cash is None or cash < 0 or revenue is None or revenue < 0 or cap is None:
            continue
        parts = _cash_components(cash, revenue, months, realization)
        operating_book = _number(book - parts["excess_cash"])
        adjusted_market_cap = cap - parts["recognized_cash"]
        if operating_book is None or operating_book <= 0 or adjusted_market_cap <= 0:
            continue
        ratio = _number(adjusted_market_cap / operating_book)
        if ratio is None or ratio <= 0:
            continue
        record = normalize_non_finite_json_values(dict(row))
        records.append({**record, **parts, "operating_book": operating_book,
                        "adjusted_market_cap": adjusted_market_cap, "adjusted_pb": ratio})
        if len(records) == _MAXIMUM_SAMPLES:
            break
    return records


def _percentile(sorted_values: list[float], percent: int) -> float:
    index = (len(sorted_values) - 1) * percent / 100
    left = math.floor(index)
    part = index - left
    if not part:
        return sorted_values[left]
    return sorted_values[left] + (sorted_values[left + 1] - sorted_values[left]) * part


def calculate_operating_book(
    current: Mapping,
    samples: Sequence[Mapping],
    *,
    reserve_months: float = 1,
    cash_realization: float = 1,
    percentile: int = 50,
    manual_multiple: float | None = None,
) -> dict[str, Any]:
    """Price noncash equity at a comparable historical or explicitly entered multiple."""
    valuation = dict.fromkeys(_VALUATION_FIELDS)
    percentiles = dict.fromkeys(f"p{value}" for value in _PERCENTILES)
    history = {"count": 0, "minimum": _MINIMUM_SAMPLES, "percentiles": percentiles, "samples": []}
    output = {"status": "unavailable", "reason": None, "valuation": valuation, "history": history}

    months = _number(reserve_months)
    realization = _number(cash_realization)
    manual = _number(manual_multiple)
    if months is None or months < 0 or realization is None or not 0 <= realization <= 1:
        return {**output, "reason": "invalid_assumptions"}
    if type(percentile) is not int or percentile not in _PERCENTILES:
        return {**output, "reason": "invalid_assumptions"}
    if manual_multiple is not None and (manual is None or manual <= 0):
        return {**output, "reason": "invalid_manual_multiple"}

    records = _history_samples(samples, months, realization)
    history.update(count=len(records), samples=records)
    if len(records) >= _MINIMUM_SAMPLES:
        values = sorted(row["adjusted_pb"] for row in records)
        percentiles.update((f"p{value}", _percentile(values, value)) for value in _PERCENTILES)
    historical_multiple = percentiles[f"p{percentile}"]
    selected = manual if manual is not None else historical_multiple
    valuation["selected_multiple"] = selected
    valuation["multiple_source"] = "manual" if manual is not None else "historical" if historical_multiple is not None else None

    book = _number(current.get("book_value"))
    cash = _number(current.get("cash"))
    revenue = _number(current.get("revenue"))
    if cash is None or cash < 0:
        return {**output, "reason": "missing_cash"}
    if revenue is None or revenue < 0:
        return {**output, "reason": "missing_revenue"}
    parts = _cash_components(cash, revenue, months, realization)
    valuation.update(parts)
    if book is None:
        return {**output, "reason": "missing_book_value"}
    operating_book = _number(book - parts["excess_cash"])
    valuation["operating_book"] = operating_book
    if operating_book is None:
        return {**output, "reason": "nonfinite_valuation"}
    if operating_book <= 0:
        return {**output, "reason": "nonpositive_operating_book"}
    if selected is None:
        return {**output, "status": "partial", "reason": "insufficient_history"}

    recognized = parts["recognized_cash"]
    operating_value = _number(operating_book * selected)
    equity = _number(operating_value + recognized) if operating_value is not None else None
    valuation.update(operating_value=operating_value, equity_value=equity)
    if equity is None:
        return {**output, "status": "partial", "reason": "nonfinite_valuation"}
    shares = _number(current.get("shares_outstanding"))
    if shares is None or shares <= 0:
        return {**output, "status": "partial", "reason": "missing_shares"}
    fair = _number(equity / shares)
    if fair is None:
        return {**output, "status": "partial", "reason": "nonfinite_valuation"}
    valuation["fair_value"] = fair
    price = _number(current.get("price"))
    if price is not None and price > 0:
        valuation["upside_pct"] = _number((fair / price - 1) * 100)
    if percentiles["p25"] is not None and percentiles["p75"] is not None:
        valuation["low"] = _number((operating_book * percentiles["p25"] + recognized) / shares)
        valuation["high"] = _number((operating_book * percentiles["p75"] + recognized) / shares)
    return {**output, "status": "available"}
