"""Deterministic equity multiples and FCFF scenarios for normalized US financials."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any


_GROWTH_FIELDS = (
    "revenue_growth", "long_run_revenue_growth", "ebitda_growth", "long_run_ebitda_growth", "terminal_growth",
)
_OTHER_ASSUMPTIONS = (
    "target_ebitda_margin", "depreciation_pct", "capex_pct", "nwc_pct", "tax_rate", "wacc",
    "exit_ebitda_multiple", "exit_revenue_multiple",
)
_DRIVERS = {"revenue", "ebitda"}
_TERMINAL_ASSUMPTION = {
    "ev_ebitda": "exit_ebitda_multiple",
    "ev_revenue": "exit_revenue_multiple",
    "perpetual_growth": "terminal_growth",
}
_RATE_TOLERANCE = 1e-12


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _positive_ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or numerator <= 0 or denominator <= 0:
        return None
    return _number(numerator / denominator)


def _market_cap(metrics: Mapping[str, float | None]) -> float | None:
    cap = _number(metrics.get("market_cap"))
    if metrics.get("market_cap") is not None:
        return cap
    price = _number(metrics.get("price"))
    shares = _number(metrics.get("shares_outstanding"))
    return _number(price * shares) if price is not None and shares is not None and price > 0 and shares > 0 else None


def _equity_bridge(metrics: Mapping[str, float | None]) -> tuple[float, float, float] | None:
    cash = _number(metrics.get("cash"))
    debt = _number(metrics.get("debt"))
    if cash is None or debt is None or cash < 0 or debt < 0:
        return None
    raw_preferred = metrics.get("preferred_equity")
    raw_minority = metrics.get("minority_interest")
    preferred = 0.0 if raw_preferred is None else _number(raw_preferred)
    minority = 0.0 if raw_minority is None else _number(raw_minority)
    if preferred is None or minority is None or preferred < 0:
        return None
    # Reported non-controlling interests may be negative on a consolidated balance sheet.
    return debt - cash, preferred, minority


def _positive_fallback(value: Any, inputs: tuple[Any, ...]) -> float | None:
    for item in inputs:
        if item is not None:
            number = _number(item)
            if number is None or number <= 0:
                return None
    fallback = _number(value)
    return fallback if fallback is not None and fallback > 0 else None


def compute_multiples(metrics: Mapping[str, float | None]) -> dict[str, float | None]:
    """Calculate the six multiples without substituting for unverified balance-sheet inputs."""
    cap = _market_cap(metrics)
    price = _number(metrics.get("price"))
    revenue = _number(metrics.get("revenue"))
    net_income = _number(metrics.get("net_income"))
    diluted_eps = _number(metrics.get("diluted_eps"))
    book_value = _number(metrics.get("book_value"))

    price_to_earnings = None
    # An explicit loss precludes P/E even if another provider advertises a positive value.
    if (net_income is None or net_income > 0) and (diluted_eps is None or diluted_eps > 0):
        price_to_earnings = _positive_ratio(price, diluted_eps) or _positive_ratio(cap, net_income)
        if price_to_earnings is None:
            price_to_earnings = _positive_fallback(metrics.get("pe_ratio"), (
                metrics.get("price"), metrics.get("market_cap"), metrics.get("net_income"), metrics.get("diluted_eps"),
            ))
    price_to_book = _positive_ratio(cap, book_value)
    if price_to_book is None:
        price_to_book = _positive_fallback(metrics.get("pb_ratio"), (
            metrics.get("price"), metrics.get("market_cap"), metrics.get("book_value"),
        ))

    bridge = _equity_bridge(metrics)
    enterprise_value = _number(cap + sum(bridge)) if cap is not None and cap > 0 and bridge is not None else None
    return {
        "price_to_sales": _positive_ratio(cap, revenue),
        "price_to_earnings": price_to_earnings,
        "price_to_book": price_to_book,
        "ev_to_ebit": _positive_ratio(enterprise_value, _number(metrics.get("ebit"))),
        "ev_to_ebitda": _positive_ratio(enterprise_value, _number(metrics.get("ebitda"))),
        "ev_to_revenue": _positive_ratio(enterprise_value, revenue),
        "enterprise_value": enterprise_value,
    }


def _read_assumptions(assumptions: Mapping[str, float | None]) -> dict[str, float] | None:
    model: dict[str, float] = {}
    for key in _GROWTH_FIELDS + _OTHER_ASSUMPTIONS:
        value = _number(assumptions.get(key))
        if value is None:
            return None
        model[key] = value
    if (
        any(model[key] <= -1 for key in _GROWTH_FIELDS)
        or model["target_ebitda_margin"] > 1
        or model["depreciation_pct"] < 0
        or model["capex_pct"] < 0
        or not 0 <= model["tax_rate"] <= 1
        or min(model["wacc"], model["exit_ebitda_multiple"], model["exit_revenue_multiple"]) <= 0
    ):
        return None
    if assumptions.get("exit_net_debt") is not None:
        exit_net_debt = _number(assumptions["exit_net_debt"])
        if exit_net_debt is None:
            return None
        model["exit_net_debt"] = exit_net_debt
    return model


def _projections(
    revenue: float, ebitda: float | None, model: Mapping[str, float], years: int, driver: str,
) -> list[dict[str, float | int]]:
    target_margin = model["target_ebitda_margin"]
    current_margin = ebitda / revenue if ebitda is not None else target_margin
    next_ebitda = ebitda
    projections = []
    for year in range(1, years + 1):
        growth_fade = (year - 1) / (years - 1)
        revenue_growth = model["revenue_growth"] * (1 - growth_fade) + model["long_run_revenue_growth"] * growth_fade
        next_revenue = revenue * (1 + revenue_growth)
        if driver == "ebitda" and next_ebitda is not None:
            ebitda_growth = model["ebitda_growth"] * (1 - growth_fade) + model["long_run_ebitda_growth"] * growth_fade
            next_ebitda *= 1 + ebitda_growth
        else:
            margin_fade = year / years
            margin = current_margin * (1 - margin_fade) + target_margin * margin_fade
            next_ebitda = next_revenue * margin
        depreciation = next_revenue * model["depreciation_pct"]
        ebit = next_ebitda - depreciation
        taxes = max(ebit, 0.0) * model["tax_rate"]
        capex = next_revenue * model["capex_pct"]
        change_in_nwc = (next_revenue - revenue) * model["nwc_pct"]
        fcff = ebit - taxes + depreciation - capex - change_in_nwc
        projections.append({
            "year": year, "revenue": next_revenue, "ebitda": next_ebitda, "depreciation": depreciation,
            "ebit": ebit, "taxes": taxes, "capex": capex, "change_in_nwc": change_in_nwc, "fcff": fcff,
        })
        revenue = next_revenue
    return projections


def _discounted_value(
    projections: list[dict[str, float | int]], method: str, terminal_assumption: float, wacc: float,
) -> tuple[float, float, list[float]] | None:
    last = projections[-1]
    if wacc <= 0:
        return None
    if method == "perpetual_growth":
        spread = wacc - terminal_assumption
        # Percentage-point shocks can leave a tiny roundoff spread between equal rates.
        if terminal_assumption <= -1 or spread <= _RATE_TOLERANCE or last["fcff"] <= 0:
            return None
        terminal_ev = last["fcff"] * (1 + terminal_assumption) / spread
    else:
        measure = last["ebitda"] if method == "ev_ebitda" else last["revenue"]
        if measure <= 0 or terminal_assumption <= 0:
            return None
        terminal_ev = measure * terminal_assumption
    try:
        discounted_flows = [row["fcff"] / ((1 + wacc) ** row["year"]) for row in projections]
        ev = sum(discounted_flows) + terminal_ev / ((1 + wacc) ** len(projections))
    except OverflowError:
        return None
    if not math.isfinite(ev) or not math.isfinite(terminal_ev):
        return None
    return ev, terminal_ev, discounted_flows


def _sensitivity(
    projections: list[dict[str, float | int]], method: str,
    terminal_assumption: float, wacc: float, equity_adjustment: float, shares: float,
) -> tuple[float | None, float | None]:
    if method == "perpetual_growth":
        alternatives = (terminal_assumption - 0.01, terminal_assumption, terminal_assumption + 0.01)
    else:
        alternatives = (terminal_assumption * 0.8, terminal_assumption, terminal_assumption * 1.2)
    prices = []
    for discount_rate in (wacc - 0.02, wacc, wacc + 0.02):
        for terminal_value in alternatives:
            valuation = _discounted_value(projections, method, terminal_value, discount_rate)
            if valuation is not None:
                price = _number((valuation[0] - equity_adjustment) / shares)
                if price is not None:
                    prices.append(max(0.0, price))
    return (min(prices), max(prices)) if prices else (None, None)


def evaluate_dcf(
    metrics: Mapping[str, float | None],
    assumptions: Mapping[str, float | None],
    *,
    years: int,
    driver: str,
    terminal_method: str,
) -> dict[str, Any]:
    """Discount yearly FCFF to today and separately price the common equity at exit."""
    result = {
        "years": years, "driver": driver, "terminal_method": terminal_method,
        "status": "unavailable", "reason": None, "fair_value": None, "exit_price": None,
        "implied_upside_pct": None, "enterprise_value": None, "terminal_enterprise_value": None,
        "sensitivity_low": None, "sensitivity_high": None, "projections": [], "warnings": [],
        "net_debt": None, "exit_net_debt": None, "common_equity_value": None, "terminal_common_equity_value": None,
    }
    if type(years) is not int or years not in (5, 10) or driver not in _DRIVERS or terminal_method not in _TERMINAL_ASSUMPTION:
        return {**result, "reason": "unsupported_model"}
    model = _read_assumptions(assumptions)
    if model is None:
        return {**result, "reason": "invalid_assumptions"}
    revenue = _number(metrics.get("revenue"))
    ebitda = _number(metrics.get("ebitda"))
    shares = _number(metrics.get("shares_outstanding"))
    bridge = _equity_bridge(metrics)
    if revenue is None or revenue <= 0:
        return {**result, "reason": "missing_positive_revenue"}
    if driver == "ebitda" and (ebitda is None or ebitda <= 0):
        return {**result, "reason": "missing_positive_ebitda"}
    if shares is None or shares <= 0:
        return {**result, "reason": "missing_positive_shares"}
    if bridge is None:
        return {**result, "reason": "missing_equity_bridge"}

    net_debt, preferred, minority = bridge
    exit_net_debt = model.get("exit_net_debt", net_debt)
    terminal_assumption = model[_TERMINAL_ASSUMPTION[terminal_method]]
    wacc = model["wacc"]
    if terminal_method == "perpetual_growth" and wacc - terminal_assumption <= _RATE_TOLERANCE:
        return {**result, "reason": "invalid_terminal_spread"}
    projections = _projections(revenue, ebitda, model, years, driver)
    if any(not math.isfinite(value) for row in projections for value in row.values()):
        return {**result, "reason": "nonfinite_model"}
    if terminal_method == "perpetual_growth" and projections[-1]["fcff"] <= 0:
        return {**result, "reason": "nonpositive_terminal_fcff"}
    if terminal_method == "ev_ebitda" and projections[-1]["ebitda"] <= 0:
        return {**result, "reason": "nonpositive_terminal_ebitda"}
    values = _discounted_value(projections, terminal_method, terminal_assumption, wacc)
    if values is None:
        return {**result, "reason": "nonfinite_model"}

    ev, terminal_ev, discounted_flows = values
    current_equity_adjustment = net_debt + preferred + minority
    exit_equity_adjustment = exit_net_debt + preferred + minority
    common_equity = ev - current_equity_adjustment
    terminal_common_equity = terminal_ev - exit_equity_adjustment
    fair_value = _number(common_equity / shares)
    exit_price = _number(terminal_common_equity / shares)
    if fair_value is None or exit_price is None:
        return {**result, "reason": "nonfinite_model"}
    fair_value = max(0.0, fair_value)
    exit_price = max(0.0, exit_price)
    price = _number(metrics.get("price"))
    upside = _number((fair_value / price - 1) * 100) if price is not None and price > 0 else None
    low, high = _sensitivity(projections, terminal_method, terminal_assumption, wacc, current_equity_adjustment, shares)

    warnings = []
    for key in ("preferred_equity", "minority_interest"):
        if metrics.get(key) is None:
            warnings.append(f"{key}_assumed_zero")
    if "exit_net_debt" not in model:
        warnings.append("exit_net_debt_assumed_constant")
    if driver == "revenue" and ebitda is None:
        warnings.append("target_margin_used_as_start")
    if fair_value <= 0:
        warnings.append("nonpositive_present_equity")
    if exit_price <= 0:
        warnings.append("nonpositive_exit_equity")

    return {
        **result, "status": "available", "fair_value": fair_value, "exit_price": exit_price,
        "implied_upside_pct": upside, "enterprise_value": ev, "terminal_enterprise_value": terminal_ev,
        "sensitivity_low": low, "sensitivity_high": high, "warnings": warnings, "net_debt": net_debt,
        "exit_net_debt": exit_net_debt,
        "common_equity_value": common_equity, "terminal_common_equity_value": terminal_common_equity,
        "projections": [{**row, "pv_fcff": discounted} for row, discounted in zip(projections, discounted_flows)],
    }
