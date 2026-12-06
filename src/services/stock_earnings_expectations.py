"""Attach dated analyst estimates and comparable earnings outcomes to disclosed fiscal quarters."""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from src.services.stock_earnings_forecast import _MARKET, analyst_count, collect_earnings_forecasts
from src.services.stock_earnings_history import _public_url
from src.services.us_quarterly_earnings import _date, _instant, _number

logger = logging.getLogger(__name__)
_DATED = Path(__file__).with_name("us_dated_earnings_consensus.json")
_METRICS = {"eps", "revenue"}
_BASES = {"reported", "adjusted", "provider_comparable"}
_SOURCE_NAMES = {"marketbeat": "MarketBeat", "nasdaq": "Nasdaq", "finnhub": "Finnhub"}


@lru_cache(maxsize=1)
def _articles_by_symbol() -> dict[str, list[dict]]:
    result = defaultdict(list)
    for row in json.loads(_DATED.read_text(encoding="utf-8")):
        result[row["symbol"]].append(row)
    return dict(result)


def _estimate(row: dict, *, symbol: str, cutoff: datetime, periods: set[str]) -> dict | None:
    period, metric = row.get("period_end"), row.get("metric")
    if row.get("symbol") != symbol or period not in periods or metric not in _METRICS:
        return None
    end, report, known = _date(period), _date(row.get("report_date")), _instant(row.get("known_by"))
    if not end or not known or known > cutoff:
        return None
    # A forecast captured by quarter-end remains useful after the filing arrives.
    observed_forecast = (row.get("observed_pre_release") is True and row.get("actual") is None
                         and known.astimezone(_MARKET).date() <= end)
    if not observed_forecast and (not report or not end <= report <= known.date()):
        return None
    basis, currency = row.get("basis"), row.get("currency")
    label, url = row.get("source"), row.get("source_url")
    if (basis not in _BASES or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
            or not isinstance(label, str) or not label.strip() or not _public_url(url)):
        return None
    estimate = _number(row.get("estimate"))
    if estimate is None:
        return None
    return {"estimate": estimate, "basis": basis, "currency": currency,
            "source_label": _SOURCE_NAMES.get(label.strip(), label.strip()), "source_url": url,
            "known_by": known.isoformat(), **analyst_count(row)}


def _comparison(actual, forecast, *, method="provider_pair", actual_source_url=None):
    # Compare at the precision published by the source, including losses and zero estimates.
    consensus = Decimal(str(forecast["estimate"]))
    diff = Decimal(str(actual)) - consensus
    delta = _number(float(diff))
    if delta is None:
        return None
    pct = _number(float(diff / abs(consensus) * 100)) if consensus else None
    return {**forecast, "actual": actual, "delta": delta, "surprise_pct": pct,
            "outcome": "beat" if diff > 0 else "miss" if diff < 0 else "met",
            "comparison_method": method, "actual_source_url": actual_source_url}


def _signature(estimate):
    return estimate["estimate"], estimate["currency"], estimate["basis"]


def _add(rows, estimates, comparisons, *, symbol, cutoff, periods):
    grouped = defaultdict(list)
    for row in rows:
        if isinstance(row, dict):
            forecast = _estimate(row, symbol=symbol, cutoff=cutoff, periods=periods)
            if forecast:
                grouped[row["period_end"], row["metric"]].append((forecast, _number(row.get("actual"))))

    for key, choices in grouped.items():
        # Keep the latest verified edition within each provider, respecting source priority.
        choices.sort(key=lambda entry: entry[0]["known_by"], reverse=True)
        if key not in estimates:
            latest = [forecast for forecast, _ in choices if forecast["known_by"] == choices[0][0]["known_by"]]
            if len({_signature(item) for item in latest}) != 1:
                continue
            estimates[key] = min(latest, key=lambda item: item["source_url"])
        if key in comparisons:
            continue
        pairs = [(forecast, actual) for forecast, actual in choices
                 if actual is not None and forecast["source_url"] == estimates[key]["source_url"]
                 and forecast["source_label"] == estimates[key]["source_label"]
                 and _signature(forecast) == _signature(estimates[key])]
        if pairs:
            latest_pairs = [entry for entry in pairs if entry[0]["known_by"] == pairs[0][0]["known_by"]]
            if len({actual for _, actual in latest_pairs}) == 1:
                forecast, actual = min(latest_pairs, key=lambda entry: entry[0]["source_url"])
                result = _comparison(actual, forecast)
                if result:
                    comparisons[key] = result


def _reported_revenue_comparison(quarter, forecast, cutoff):
    # A company's diluted EPS and consensus per-share figure may use different share bases.
    # Revenue has a common unit when both sources explicitly report in the same currency.
    if forecast["basis"] != "reported" or forecast["currency"] != quarter.get("currency"):
        return None
    actual = _number((quarter.get("metrics") or {}).get("revenue"))
    filings = (quarter.get("metric_filings") or {}).get("revenue") or []
    if actual is None or not filings:
        return None
    evidence = []
    for filing in filings:
        # The prospectus adapter exposes rounded narrative revenue at its published precision.
        if filing.get("form") == "424B4":
            return None
        stamp = _instant(filing.get("known_by") or filing.get("accepted_at") or filing.get("published_at"))
        if not stamp or stamp > cutoff or not _public_url(filing.get("url")):
            return None
        evidence.append((stamp, filing["url"]))
    latest, url = max(evidence)
    return _comparison(actual, {**forecast, "known_by": max(latest, _instant(forecast["known_by"])).isoformat()},
                       method="company_vs_estimate", actual_source_url=url)


def _history_table(symbol, **kwargs):
    from src.services.us_historical_earnings_consensus import read_historical_earnings_consensus
    return read_historical_earnings_consensus(symbol, **kwargs)


def _dated_reports(symbol, **kwargs):
    return _articles_by_symbol().get(symbol, []), set()


def _eps_history(symbol, **kwargs):
    from src.services.us_eps_surprises import get_us_eps_surprises
    result = get_us_eps_surprises(symbol, **kwargs)
    bases = {"us_gaap": "reported", "ifrs": "reported", "adjusted": "adjusted",
             "provider_unspecified": "provider_comparable"}
    rows = [{**row, "metric": "eps", "report_date": row.get("reported_date"),
             "actual": row.get("eps_actual"), "estimate": row.get("eps_estimate"),
             "basis": bases.get(row.get("accounting_basis"))} for row in result["items"]]
    return rows, set(result["pending_periods"])


def add_earnings_expectations(history, *, symbol, as_of, db_manager=None, live=False, include_forward=False, config=None):
    """Fetch each source once per stock. A missing consensus never hides the company's results."""
    quarters = history.get("quarters") or []
    cutoff = _instant(as_of)
    if not quarters or not cutoff:
        return history
    periods = {q["period_end"] for q in quarters}
    recent = set(sorted(periods, reverse=True)[:4])
    estimates = {}
    selected = {}
    potential = set()
    params = {"as_of": cutoff, "db_manager": db_manager, "quarters": quarters, "live": live}
    sources = ((_dated_reports, ()), (_history_table, _METRICS), (_eps_history, ("eps",)))
    for reader, metrics in sources:
        if len(selected) == 2 * len(periods):
            break
        if reader is _eps_history:
            covered = {period for period in periods if (period, "eps") in selected}
            if covered == periods:
                break
            params["exclude_periods"] = covered
        try:
            rows, pending_periods = reader(symbol, **params)
            _add(rows, estimates, selected, symbol=symbol, cutoff=datetime.now(timezone.utc) if live else cutoff, periods=periods)
            # The historical table refresh covers the full chart. The EPS-only
            # fallback searches for missing recent periods when refreshed.
            eligible = recent if reader is _eps_history else periods
            potential.update((period, metric) for period in eligible & pending_periods for metric in metrics)
        except Exception as exc:
            logger.warning("Historical consensus %s unavailable for %s (%s)", reader.__name__, symbol, type(exc).__name__)
    result = []
    comparison_cutoff = datetime.now(timezone.utc) if live else cutoff
    forecasts_data = {}
    fallback_comparisons = {}
    missing = {(end, metric) for end in periods for metric in _METRICS if (end, metric) not in selected}
    historical = []
    if include_forward and live:
        forward, historical, forward_pending = collect_earnings_forecasts(
            symbol, as_of=comparison_cutoff, quarters=quarters, db_manager=db_manager, config=config, missing_history=missing,
            history_pending=bool(potential.difference(selected)),
        )
        comparison_cutoff = datetime.now(timezone.utc)
        forecasts_data = {"forward_estimates": forward, "forward_estimates_pending": forward_pending}
    elif missing:
        from src.services.us_tradytics_earnings import read_tradytics_earnings_consensus

        try:
            historical, _ = read_tradytics_earnings_consensus(symbol, as_of=comparison_cutoff, quarters=quarters,
                                                              missing_metrics=missing, db_manager=db_manager, config=config)
        except Exception as exc:
            logger.warning("Cached Tradytics earnings unavailable for %s (%s)", symbol, type(exc).__name__)
    # Keep free-source forecasts and comparisons ahead of later Tradytics observations.
    for tradytics in (False, True):
        rows = [row for row in historical if (row.get("source") == "Tradytics") == tradytics]
        _add(rows, estimates, selected, symbol=symbol, cutoff=comparison_cutoff, periods=periods)
        _add(rows, {}, fallback_comparisons, symbol=symbol, cutoff=comparison_cutoff, periods=periods)
    for quarter in quarters:
        end = quarter["period_end"]
        forecasts = {metric: estimates[end, metric] for metric in ("revenue", "eps") if (end, metric) in estimates}
        if "revenue" in forecasts and (end, "revenue") not in selected:
            comparison = _reported_revenue_comparison(quarter, forecasts["revenue"], comparison_cutoff)
            if comparison:
                selected[end, "revenue"] = comparison
        for metric in _METRICS:
            key = (end, metric)
            if key in fallback_comparisons:
                selected.setdefault(key, fallback_comparisons[key])
        outcomes = {metric: selected[end, metric] for metric in ("revenue", "eps") if (end, metric) in selected}
        result.append({**quarter, "analyst_estimates": forecasts, "expectations": outcomes})
    pending = live and bool(potential.difference(selected))
    return {**history, **forecasts_data, "expectations_pending": pending, "quarters": result}
