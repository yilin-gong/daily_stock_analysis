"""Optional Tradytics consensus for independently established U.S. fiscal periods."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from src.services.stock_earnings_history import _public_url
from src.services.us_filing_source import _ticker
from src.services.us_quarterly_earnings import _date, _instant, _number

_ET = ZoneInfo("America/New_York")
_EARNINGS = "/fundamentals/earnings"
_ESTIMATES = "/fundamentals/estimates"
_DOCS = "https://tradytics.com/docs/fundamentals/fundamentals-"
_LIMIT = 24
_FISCAL_QUARTER = re.compile(r"Q([1-4])")
_YEAR = re.compile(r"[0-9]{4}")
_METRICS = ("eps", "revenue")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _fiscal_year(value) -> int | None:
    if isinstance(value, str) and _YEAR.fullmatch(value):
        value = int(value)
    return value if type(value) is int and 1900 <= value <= 2200 else None


def _identity(row: dict):
    year = _fiscal_year(row.get("fiscal_year"))
    label = row.get("fiscal_period")
    quarter = _FISCAL_QUARTER.fullmatch(label) if isinstance(label, str) else None
    end = _date(row.get("period_end"))
    if year and quarter and end and abs(year - end.year) <= 1:
        return year, int(quarter[1]), end
    return None


def _anchors(quarters, cutoff: datetime) -> dict:
    results = {}
    for quarter in quarters:
        if not isinstance(quarter, dict):
            continue
        year, number, end = _fiscal_year(quarter.get("fiscal_year")), quarter.get("fiscal_quarter"), _date(quarter.get("period_end"))
        filing = quarter.get("filing")
        if (not year or type(number) is not int or not 1 <= number <= 4 or not end
                or not isinstance(filing, dict) or not _public_url(filing.get("url"))):
            continue
        known = _instant(filing.get("known_by") or filing.get("published_at") or filing.get("accepted_at"))
        filed = _date(filing.get("filed"))
        if (not known or not filed or known > cutoff or not 0 <= (filed - end).days <= 120
                or not end <= known.astimezone(_ET).date() or filed > cutoff.astimezone(_ET).date()):
            continue
        identity = (year, number, end)
        anchor = known, filed, quarter
        if results.setdefault(identity, anchor) != anchor:
            results[identity] = None
    return {identity: anchor for identity, anchor in results.items() if anchor is not None}


def _snapshot(endpoint, symbol, cutoff, *, db_manager, config, refresh):
    from src.services.tradytics_client import read_tradytics

    params = {"symbol": symbol, "limit": _LIMIT} if endpoint == _EARNINGS else {"symbol": symbol, "period": "quarter"}
    observation = read_tradytics(endpoint, params=params, db_manager=db_manager, config=config,
                                 refresh=refresh, as_of=None if refresh else cutoff)
    now = _now() if refresh else cutoff
    observed = _instant(observation.observed_at)
    provider_at = _instant(observation.as_of)
    data = observation.data.get("data") if isinstance(observation.data, dict) else None
    if not observed or not provider_at or not provider_at <= observed <= now or not isinstance(data, list) or len(data) > _LIMIT:
        return (), None, None, now, observation.pending is True
    rows = [row for row in data if isinstance(row, dict) and _ticker(row.get("symbol")) == symbol]
    return rows, observed, provider_at, now, observation.pending is True


def _record(*, symbol, identity, metric, estimate, observed, upcoming):
    year, fiscal_quarter, end = identity
    return {"symbol": symbol, "period_end": end.isoformat(), "fiscal_year": year, "fiscal_quarter": fiscal_quarter,
            "period_end_basis": "provider" if upcoming else "verified", "metric": metric, "estimate": estimate,
            "currency": "USD", "basis": "reported" if metric == "revenue" and not upcoming else "provider_comparable",
            "source": "Tradytics", "source_url": _DOCS + ("estimates" if upcoming else "earnings"),
            "known_by": observed.isoformat(), "is_upcoming": upcoming}


def read_tradytics_earnings_consensus(
    symbol: str, *, as_of: datetime, quarters, missing_metrics, db_manager=None, config=None, live: bool = False,
) -> tuple[list[dict], set[str]]:
    """Read complete same-provider EPS/revenue pairs only on exact filed fiscal periods."""
    code, cutoff = _ticker(symbol), _instant(as_of)
    if not code or cutoff is None or cutoff > _now() or not missing_metrics:
        return [], set()
    preflight = _anchors(quarters, cutoff)
    eligible = {(identity[2].isoformat(), metric) for identity, (_, _, quarter) in preflight.items()
                if quarter.get("currency") == "USD" for metric in _METRICS} & missing_metrics
    if not eligible:
        return [], set()
    rows, observed, provider_at, now, pending = _snapshot(
        _EARNINGS, code, cutoff, db_manager=db_manager, config=config, refresh=live,
    )
    anchors = _anchors(quarters, now)
    result = {}
    for row in rows:
        identity = _identity(row)
        anchor = anchors.get(identity)
        report = _date(row.get("date"))
        if not anchor or not report:
            continue
        filed_at, filed, quarter = anchor
        end = identity[2]
        local_day = provider_at.astimezone(_ET).date()
        # The report date is not a publication timestamp. For a same-day row,
        # require independent disclosure already visible to that provider edition.
        if (not 0 < (report - end).days <= 120 or not -45 <= (report - filed).days <= 14
                or report > local_day or (report == local_day and filed_at > provider_at)):
            continue
        known_by = max(filed_at, observed)
        for metric, estimate_key, actual_key in (("eps", "eps_estimate", "eps_adjusted"),
                                                  ("revenue", "revenue_estimate_usd", "revenue_usd")):
            key = end.isoformat(), metric
            estimate, actual = _number(row.get(estimate_key)), _number(row.get(actual_key))
            if key not in eligible or estimate is None or actual is None:
                continue
            if metric == "revenue":
                reported = _number((quarter.get("metrics") or {}).get("revenue"))
                if (reported is None or min(estimate, actual) < 0
                        or abs(actual - reported) > max(1000, reported * 0.001)):
                    continue
            info = {**_record(symbol=code, identity=identity, metric=metric, estimate=estimate,
                              observed=known_by, upcoming=False), "actual": actual, "report_date": report.isoformat()}
            if result.setdefault(key, info) != info:
                result[key] = None
    known_keys = {key for key, row in result.items() if row is not None}
    return [result[key] for key in sorted(known_keys, reverse=True)], ({end for end, _ in eligible - known_keys} if pending else set())


def read_tradytics_forward_estimates(
    symbol: str, *, as_of: datetime, quarters, db_manager=None, config=None, live: bool = False,
) -> tuple[list[dict], set[str]]:
    """Admit the next two quarter identities and preserve provider dates and ranges."""
    code, cutoff = _ticker(symbol), _instant(as_of)
    if not code or cutoff is None or cutoff > _now():
        return [], set()
    anchors = _anchors(quarters, cutoff)
    latest = max(anchors, key=lambda key: key[2], default=None)
    if not latest or anchors[latest][2].get("currency") != "USD" or (cutoff.astimezone(_ET).date() - latest[2]).days > 185:
        return [], set()
    rows, observed, provider_at, now, pending = _snapshot(
        _ESTIMATES, code, cutoff, db_manager=db_manager, config=config, refresh=live,
    )
    today = now.astimezone(_ET).date()
    result = {}
    dates: dict[tuple[int, int], set[date]] = {}
    for row in rows:
        identity = _identity(row)
        if not identity or now - provider_at > timedelta(days=7):
            continue
        year, fiscal_quarter, end = identity
        forward = (year - latest[0]) * 4 + fiscal_quarter - latest[1]
        if (forward not in (1, 2) or not 45 * forward <= (end - latest[2]).days <= 130 * forward
                or not today - timedelta(days=120) <= end <= today + timedelta(days=185)):
            continue
        dates.setdefault((year, fiscal_quarter), set()).add(end)
        for metric, prefix, unit in (("eps", "eps", ""), ("revenue", "revenue", "_usd")):
            estimate = _number(row.get(f"{prefix}_average{unit}"))
            count = row.get(f"{prefix}_analysts")
            valid_count = type(count) is int and 0 <= count <= 10000
            if estimate is None or (metric == "revenue" and (estimate < 0 or (estimate == 0 and not (valid_count and count)))):
                continue
            info = _record(symbol=code, identity=identity, metric=metric, estimate=estimate, observed=observed, upcoming=True)
            if valid_count:
                info["analyst_count"] = count
            low, high = (_number(row.get(f"{prefix}_{bound}{unit}")) for bound in ("low", "high"))
            if low is not None and high is not None and low <= estimate <= high and (metric != "revenue" or low >= 0):
                info.update(estimate_low=low, estimate_high=high)
            key = year, fiscal_quarter, metric
            if result.setdefault(key, info) != info:
                result[key] = None
    valid = [info for (year, fiscal_quarter, _), info in sorted(result.items()) if info and len(dates[year, fiscal_quarter]) == 1]
    return valid, {"forward"} if pending else set()
