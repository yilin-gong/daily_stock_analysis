"""Assemble current company evidence and run on-demand valuation scenarios."""

from datetime import datetime, timezone
from itertools import product
from math import isfinite
from urllib.parse import urlsplit

from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.services.us_valuation_inputs import get_us_valuation_inputs
from src.services.us_valuation_math import compute_multiples, evaluate_dcf


_MODEL_DEFAULTS = {
    "revenue_growth": 0.08,
    "long_run_revenue_growth": 0.03,
    "ebitda_growth": 0.08,
    "long_run_ebitda_growth": 0.03,
    "target_ebitda_margin": None,
    "depreciation_pct": None,
    "capex_pct": None,
    "nwc_pct": 0.10,
    "tax_rate": 0.25,
    "wacc": 0.10,
    "terminal_growth": 0.025,
    "exit_ebitda_multiple": 15.0,
    "exit_revenue_multiple": 3.0,
    "exit_net_debt": None,
}
_FLOW_ASSUMPTIONS = {
    "target_ebitda_margin": ("ebitda", -1.0, 1.0),
    "depreciation_pct": ("depreciation", 0.0, 2.0),
    "capex_pct": ("capex", 0.0, 2.0),
}
_MOMENTUM_ASSUMPTIONS = {
    "revenue_growth": "revenue_growth_yoy",
    "ebitda_growth": "ebitda_growth_yoy",
}
_FUND_TYPES = {"etf", "etp", "mutualfund", "mutual_fund", "fund", "index", "cryptocurrency", "currency"}
_FINANCIAL_SECTORS = {"financial", "financials", "financial services", "financial_services"}


def _defaults(values: dict) -> tuple[dict, dict, list[str]]:
    assumptions = dict(_MODEL_DEFAULTS)
    sources = {key: "model_default" for key in assumptions}
    warnings: list[str] = []
    revenue = values.get("revenue")
    if revenue is not None and revenue > 0:
        for key, (metric, lower, upper) in _FLOW_ASSUMPTIONS.items():
            actual = values.get(metric)
            if actual is not None and lower <= actual / revenue <= upper:
                assumptions[key] = actual / revenue
                sources[key] = "ttm_ratio"
    for key, metric in _MOMENTUM_ASSUMPTIONS.items():
        growth = values.get(metric)
        if growth is not None:
            assumptions[key] = min(0.35, max(-0.30, growth))
            sources[key] = "ttm_growth"
            if assumptions[key] != growth:
                warnings.append(f"{key}_anchor_capped")
    return assumptions, sources, warnings


def _proven_metrics(items: dict) -> dict:
    def verified_url(value):
        if not isinstance(value, str):
            return False
        try:
            parsed = urlsplit(value)
            return parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None
        except ValueError:
            return False

    result = {}
    for key, item in items.items():
        if not isinstance(item, dict):
            continue
        value = item.get("value")
        source = item.get("source")
        if type(value) not in (int, float) or not isfinite(value) or not isinstance(source, str) or not source.strip():
            continue
        links = item.get("source_urls") or []
        result[key] = {**item, "url": item["url"] if verified_url(item.get("url")) else None,
                       "source_urls": list(dict.fromkeys(link for link in links if verified_url(link)))[:12]}
    return result


def _share_basis_unverified(values: dict) -> bool:
    price, shares, market_cap = (values.get(key) for key in ("price", "shares_outstanding", "market_cap"))
    return all(value is not None and value > 0 for value in (price, shares, market_cap)) and (
        abs(price * shares / market_cap - 1) > 0.15
    )


def build_stock_valuation(stock_code: str, *, overrides: dict | None = None, db_manager=None) -> dict:
    """Return latest evidence, multiples, and each five- or ten-year DCF case."""
    now = datetime.now(timezone.utc)
    symbol = alpaca_volume_symbol(stock_code)
    if symbol is None:
        return {"symbol": stock_code.strip().upper()[:24], "status": "unsupported", "reason": "unsupported_symbol", "as_of": now}

    data = get_us_valuation_inputs(symbol, as_of=now, db_manager=db_manager)
    return evaluate_stock_valuation({**data, "symbol": symbol}, overrides=overrides)


def evaluate_stock_valuation(data: dict, *, overrides: dict | None = None) -> dict:
    """Evaluate evidence retrieved for one issuer, including offline snapshots."""
    view = {key: data[key] for key in ("company_name", "status", "reason", "currency", "as_of", "price_date") if key in data}
    view["symbol"] = data["symbol"]
    view["as_of"] = view.get("as_of") or datetime.now(timezone.utc)
    metrics = _proven_metrics(data.get("metrics") or {})
    asset_type = (data.get("asset_type") or "").lower()
    if asset_type in _FUND_TYPES:
        return {**view, "status": "unsupported", "reason": "unsupported_instrument", "metrics": metrics}
    if data.get("status") in {"unsupported", "pending", "unavailable"} and not metrics:
        return {**view, "status": data["status"], "warnings": data.get("warnings") or []}

    values = {key: metric["value"] for key, metric in metrics.items()}
    defaults, assumption_sources, warnings = _defaults(values)
    warnings = [*(data.get("warnings") or []), *warnings]
    changes = {key: value for key, value in (overrides or {}).items() if key in defaults and value is not None}
    assumptions = {**defaults, **changes}
    assumption_sources.update(dict.fromkeys(changes, "user"))
    output = {
        **view, "metrics": metrics, "assumptions": assumptions, "default_assumptions": defaults,
        "assumption_sources": assumption_sources, "warnings": warnings,
    }
    if data.get("currency") != "USD":
        return {**output, "status": "partial" if metrics else "unavailable", "reason": "financial_currency_unverified"}

    multiples = compute_multiples(values)
    if data.get("is_financial") or (data.get("sector") or "").lower() in _FINANCIAL_SECTORS:
        multiples = {key: value for key, value in multiples.items() if key.startswith("price_to_")}
        return {**output, "multiples": multiples, "status": "partial", "reason": "financial_company_dcf_unsupported"}

    if _share_basis_unverified(values):
        warnings.append("share_basis_unverified")
        values.pop("shares_outstanding", None)
    if multiples.get("enterprise_value") is not None:
        warnings.extend(f"{key}_assumed_zero" for key in ("preferred_equity", "minority_interest") if key not in values)
    models = [
        evaluate_dcf(values, assumptions, years=years, driver=driver, terminal_method=method)
        for years, driver, method in product((5, 10), ("revenue", "ebitda"), ("ev_ebitda", "ev_revenue", "perpetual_growth"))
    ]
    if any(model.get("status") == "available" for model in models):
        return {**output, "multiples": multiples, "models": models, "status": "available", "reason": None}
    return {
        **output, "multiples": multiples, "models": models,
        "status": "partial" if metrics else "unavailable", "reason": data.get("reason") or "missing_valuation_inputs",
    }
