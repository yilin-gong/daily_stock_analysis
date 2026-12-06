"""Attach point-in-time, same-source analyst comparisons to disclosed fiscal quarters."""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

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


def _expectation(row: dict, *, symbol: str, cutoff: datetime, periods: set[str]) -> dict | None:
    period, metric = row.get("period_end"), row.get("metric")
    if row.get("symbol") != symbol or period not in periods or metric not in _METRICS:
        return None
    end, report, known = _date(period), _date(row.get("report_date")), _instant(row.get("known_by"))
    if not end or not report or not known or not end <= report <= known.date() or known > cutoff:
        return None
    basis, currency = row.get("basis"), row.get("currency")
    label, url = row.get("source"), row.get("source_url")
    if (basis not in _BASES or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
            or not isinstance(label, str) or not label.strip() or not _public_url(url)):
        return None
    actual, estimate = _number(row.get("actual")), _number(row.get("estimate"))
    if actual is None or estimate is None:
        return None
    # Use the precision published by the source, including estimates for loss-making issuers.
    consensus = Decimal(str(estimate))
    diff = Decimal(str(actual)) - consensus
    delta = _number(float(diff))
    if delta is None:
        return None
    pct = _number(float(diff / abs(consensus) * 100)) if consensus else None
    return {"actual": actual, "estimate": estimate, "delta": delta, "surprise_pct": pct,
            "outcome": "beat" if diff > 0 else "miss" if diff < 0 else "met",
            "basis": basis, "currency": currency, "source_label": _SOURCE_NAMES.get(label.strip(), label.strip()), "source_url": url,
            "known_by": known.isoformat()}


def _add(rows, selected, *, symbol, cutoff, periods):
    grouped = defaultdict(list)
    for row in rows:
        if not isinstance(row, dict):
            continue
        comparison = _expectation(row, symbol=symbol, cutoff=cutoff, periods=periods)
        if comparison:
            grouped[row["period_end"], row["metric"]].append(comparison)
    for key, choices in grouped.items():
        if key in selected:
            continue
        # Multiple observations of the same vintage must agree on both fields and their basis.
        most_recent = max(item["known_by"] for item in choices)
        current = [item for item in choices if item["known_by"] == most_recent]
        if len({(x["actual"], x["estimate"], x["currency"], x["basis"]) for x in current}) == 1:
            selected[key] = min(current, key=lambda item: item["source_url"])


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


def add_earnings_expectations(history, *, symbol, as_of, db_manager=None, live=False):
    """Fetch each source once per stock. A missing consensus never hides the company's results."""
    quarters = history.get("quarters") or []
    cutoff = _instant(as_of)
    if not quarters or not cutoff:
        return history
    periods = {q["period_end"] for q in quarters}
    recent = set(sorted(periods, reverse=True)[:4])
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
            _add(rows, selected, symbol=symbol, cutoff=datetime.now(timezone.utc) if live else cutoff, periods=periods)
            potential.update((period, metric) for period in recent & pending_periods for metric in metrics)
        except Exception as exc:
            logger.warning("Historical consensus %s unavailable for %s (%s)", reader.__name__, symbol, type(exc).__name__)
    pending = live and bool(potential.difference(selected))
    return {**history, "expectations_pending": pending, "quarters": [{**q, "expectations": {
        metric: selected[q["period_end"], metric] for metric in ("revenue", "eps")
        if (q["period_end"], metric) in selected}} for q in quarters]}
