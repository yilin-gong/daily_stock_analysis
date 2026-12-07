"""Keep provider forecasts separate from the issuer's disclosed fiscal quarters."""

from datetime import datetime, timedelta, timezone
import logging
import re
from zoneinfo import ZoneInfo

from src.services.stock_earnings_history import _public_url
from src.services.us_quarterly_earnings import _date, _instant, _number

logger = logging.getLogger(__name__)
_MARKET = ZoneInfo("America/New_York")
_METRICS = {"revenue", "eps"}
_BASES = {"reported", "adjusted", "provider_comparable"}
_SOURCE_NAMES = {"finnhub": "Finnhub"}


def analyst_count(row):
    count = row.get("analyst_count")
    return {"analyst_count": count} if type(count) is int and count >= 0 else {}


def _forward_details(row, amount):
    details = analyst_count(row)
    low, high = _number(row.get("estimate_low")), _number(row.get("estimate_high"))
    if low is not None and high is not None and low <= amount <= high:
        details.update(estimate_low=low, estimate_high=high)
    raw = row.get("revision_counts")
    if row["metric"] == "eps" and isinstance(raw, dict):
        revisions = {}
        for window in ("7", "30"):
            if isinstance(counts := raw.get(window), dict):
                values = {key: value for key in ("up", "down") if type(value := counts.get(key)) is int and value >= 0}
                if values:
                    revisions[window] = values
        if revisions:
            details["revision_counts"] = revisions
    return details


def _add_forward(grouped, rows, *, symbol, cutoff, latest):
    today = cutoff.astimezone(_MARKET).date()
    for row in rows:
        if row.get("symbol") != symbol or row.get("is_upcoming") is not True:
            continue
        period, observed = _date(row.get("period_end")), _instant(row.get("known_by"))
        report = _date(row.get("report_date"))
        if (not period or (period - latest).days < 45 or not today - timedelta(days=120) <= period <= today + timedelta(days=185)
                or not observed or observed > cutoff or (report and not max(period, today) <= report <= period + timedelta(days=120))):
            continue
        metric, basis, currency = row.get("metric"), row.get("basis"), row.get("currency")
        amount = _number(row.get("estimate"))
        label, url = row.get("source"), row.get("source_url")
        count = analyst_count(row)
        if (metric not in _METRICS or basis not in _BASES or not isinstance(currency, str)
                or not re.fullmatch(r"[A-Z]{3}", currency) or amount is None
                or (metric == "revenue" and (amount < 0 or (amount == 0 and not count.get("analyst_count"))))
                or not isinstance(label, str) or not label.strip() or not _public_url(url)):
            continue
        # Providers may label the same week-based fiscal horizon with distinct
        # dates. Keep the preferred source's period in that case instead of
        # pairing two unverified dates or displaying it as a second quarter.
        if period not in grouped and any(abs((period - end).days) < 45 for end in grouped):
            continue
        verified = row.get("period_end_basis") == "verified"
        entry = grouped.setdefault(period, {"period_end": period.isoformat(), "period_end_basis": "provider", "estimates": {}})
        if verified:
            entry["period_end_basis"] = "verified"
            year, quarter = row.get("fiscal_year"), row.get("fiscal_quarter")
            if type(year) is int and 1900 <= year <= 2200 and type(quarter) is int and 1 <= quarter <= 4:
                entry.setdefault("fiscal_year", year)
                entry.setdefault("fiscal_quarter", quarter)
        if report:
            entry.setdefault("expected_report_date", report.isoformat())
        entry["estimates"].setdefault(metric, {
            "estimate": amount, "currency": currency, "basis": basis, "source_label": _SOURCE_NAMES.get(label, label),
            "source_url": url, "known_by": observed.isoformat(), **_forward_details(row, amount),
        })


def collect_earnings_forecasts(symbol, *, as_of, quarters, db_manager, config, missing_history, history_pending=False):
    """Fill forward gaps with lower-priority sources and gather recent historical fallbacks."""
    from src.services.us_alpha_vantage_earnings_estimates import read_alpha_vantage_earnings_estimates
    from src.services.us_finnhub_earnings_estimates import get_finnhub_earnings_estimates
    from src.services.us_tradytics_earnings import read_tradytics_earnings_consensus, read_tradytics_forward_estimates
    from src.services.us_yahoo_earnings_estimates import read_yahoo_earnings_estimates

    cutoff = _instant(as_of)
    ends = [_date(q.get("period_end")) for q in quarters]
    latest = max((end for end in ends if end), default=None)
    if cutoff is None or latest is None:
        return [], [], False

    grouped, historical = {}, []
    forward_pending = False
    common = {"as_of": cutoff, "db_manager": db_manager, "quarters": quarters, "config": config}
    missing_eps = any(metric == "eps" for _, metric in missing_history)
    sources = (
        (read_yahoo_earnings_estimates, {}, False),
        (get_finnhub_earnings_estimates, {}, False),
        (read_alpha_vantage_earnings_estimates, {"missing_metrics": missing_history}, missing_eps),
    )
    for reader, options, fill_history in sources:
        first_two = sorted(grouped)[:2]
        complete = len(first_two) == 2 and all(_METRICS <= grouped[end]["estimates"].keys() for end in first_two)
        if reader is read_alpha_vantage_earnings_estimates:
            options = {"missing_metrics": missing_history if complete else missing_history | {"forward"},
                       "refresh_forward": not complete}
        try:
            rows, pending = reader(symbol, **common, **options, live=(fill_history or not complete) and not forward_pending)
        except Exception as exc:
            logger.warning("Earnings estimates %s unavailable for %s (%s)", reader.__name__, symbol, type(exc).__name__)
            continue
        _add_forward(grouped, rows, symbol=symbol, cutoff=datetime.now(timezone.utc), latest=latest)
        historical.extend(row for row in rows if row.get("is_upcoming") is not True
                          and (row.get("period_end"), row.get("metric")) in missing_history)
        forward_pending |= bool(pending)

    first_two = sorted(grouped)[:2]
    complete = len(first_two) == 2 and all(_METRICS <= grouped[end]["estimates"].keys() for end in first_two)
    if not complete:
        try:
            rows, pending = read_tradytics_forward_estimates(symbol, **common, live=not forward_pending)
            _add_forward(grouped, rows, symbol=symbol, cutoff=datetime.now(timezone.utc), latest=latest)
            forward_pending |= bool(pending)
        except Exception as exc:
            logger.warning("Tradytics forward estimates unavailable for %s (%s)", symbol, type(exc).__name__)

    found_pairs = {(row.get("period_end"), row.get("metric")) for row in historical if row.get("actual") is not None}
    missing = missing_history - found_pairs
    if missing:
        try:
            rows, pending = read_tradytics_earnings_consensus(
                symbol, **common, missing_metrics=missing, live=not (forward_pending or history_pending),
            )
            historical.extend(rows)
            forward_pending |= bool(pending)
        except Exception as exc:
            logger.warning("Tradytics historical earnings unavailable for %s (%s)", symbol, type(exc).__name__)

    forward = [grouped[end] for end in sorted(grouped)[:2]]
    return forward, historical, forward_pending
