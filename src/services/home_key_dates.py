"""Assemble verified ET calendar events and separately attributed release data."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from importlib import import_module
from math import isfinite
from typing import Any
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

from data_provider.us_index_mapping import is_us_stock_code
from src.config import Config

logger = logging.getLogger(__name__)
_ET = ZoneInfo("America/New_York")
_EVENT_SOURCES = {
    "federal_reserve": ("federalreserve.gov",),
    "bls": ("bls.gov",),
    "bea": ("bea.gov",),
    "us_house": ("house.gov", "congress.gov"),
    "us_senate": ("senate.gov", "congress.gov"),
}
_IMPACT_TOPICS = {
    "fomc": ["interest_rates"],
    "cpi": ["inflation", "interest_rates"],
    "employment": ["labor_market", "interest_rates"],
    "gdp": ["economic_growth", "interest_rates"],
    "pce": ["inflation", "interest_rates"],
    "issuer_hearing": ["issuer_regulatory"],
    "earnings": ["issuer_earnings"],
}
_EARNINGS_TIMES = {"before_open", "during_session", "after_close", "unknown"}
_EARNINGS_SOURCES = {
    "yfinance": ("yahoo.com",),
    "finnhub": ("finnhub.io",),
    "nasdaq": ("nasdaq.com",),
    "alpha_vantage": ("alphavantage.co",),
}
_EARNINGS_METRIC_HOSTS = tuple(host for hosts in _EARNINGS_SOURCES.values() for host in hosts)


def _url(value: object, hosts: tuple[str, ...] = ()) -> str | None:
    if not isinstance(value, str) or len(value) > 2_048 or any(char.isspace() for char in value):
        return None
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        if (parts.scheme != "https" or not hostname or "." not in hostname or parts.username
                or parts.password or parts.port not in (None, 443)):
            return None
        if hosts and not any(hostname == host or hostname.endswith(f".{host}") for host in hosts):
            return None
        if any(key.lower() in {"apikey", "api_key", "access_token", "token"} for key, _ in parse_qsl(parts.query)):
            return None
        return value
    except ValueError:
        return None


def _et(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value.astimezone(_ET) if isinstance(value, datetime) and value.utcoffset() is not None else None


def _date(value: object) -> date | None:
    if type(value) is date:
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def _text(value: object, *, limit: int = 480) -> str | None:
    return " ".join(value.split())[:limit] or None if isinstance(value, str) else None


def _value(row: object, field: str, default: Any = None) -> Any:
    return row.get(field, default) if isinstance(row, Mapping) else getattr(row, field, default)


def _amount(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        return float(value) if isfinite(value) else None
    except OverflowError:
        return None


def _metrics(rows: object, hosts: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    if not isinstance(rows, (tuple, list)):
        return []
    metrics = []
    for row in rows:
        key = _text(_value(row, "key"), limit=64)
        unit = _text(_value(row, "unit"), limit=32)
        link = _url(_value(row, "source_url"), hosts)
        if not key or not unit or not link:
            continue
        values = {field: _amount(_value(row, field)) for field in ("actual", "consensus", "previous")}
        if all(value is None for value in values.values()):
            continue
        metrics.append({
            "key": key, "unit": unit, **values, "label": _text(_value(row, "label"), limit=80),
            "currency": _text(_value(row, "currency"), limit=8),
            "consensus_count": (
                count if type(count := _value(row, "consensus_count")) is int and count >= 0 else None
            ),
            "reference_period": _text(_value(row, "reference_period"), limit=40),
            "previous_reference_period": _text(_value(row, "previous_reference_period"), limit=40),
            "source_url": link, "previous_source_url": _url(_value(row, "previous_source_url"), hosts),
            "consensus_source_url": _url(_value(row, "consensus_source_url"), hosts),
        })
    return metrics


def _event(
    kind: str, source: str, event_id: str, title: str, day: date | None, source_url: str | None, *,
    last_day: date | None = None, stamp: datetime | None = None, status: str = "scheduled",
    symbol: str | None = None, name: str | None = None, scope: str = "market",
    time_of_day: str = "unknown", details: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    title = _text(title, limit=200)
    link = _url(source_url, _EVENT_SOURCES.get(source, ()))
    exact = _et(stamp)
    if (not title or not isinstance(event_id, str) or not event_id or day is None or link is None
            or (last_day is not None and last_day < day)
            or not isinstance(status, str) or status not in {"scheduled", "tentative", "requested"}):
        return None
    if exact is not None and not day <= exact.date() <= (last_day or day):
        exact = None
    return {
        "id": event_id, "kind": kind, "date": day, "date_end": last_day, "occurred_at": exact,
        "time_of_day": "exact" if exact else time_of_day, "title": title, "source": source,
        "source_url": link, "stock_code": symbol, "stock_name": name, "scope": scope,
        "status": status,
        "impact_topics": _IMPACT_TOPICS[kind], "metrics": [], "details": details or {},
    }


def _coverage(
    source: str, snapshot: object = None, *, requested: int | None = None, checked: int | None = None,
    invalid: bool = False, scope_limited: bool = False,
) -> dict[str, Any]:
    status = _value(snapshot, "status", "unavailable")
    pending = _value(snapshot, "refresh_pending") is True
    if invalid:
        coverage_status, reason = "partial", "invalid_source_record"
    elif status == "stale":
        coverage_status, reason = "partial", "stale_source"
    elif status == "partial":
        coverage_status, reason = "partial", _value(snapshot, "reason") or "limited_coverage"
    elif status == "ready":
        coverage_status, reason = "checked", "limited_coverage" if scope_limited else None
    else:
        coverage_status, reason = "unavailable", "refresh_pending" if pending else "source_unavailable"
    return {
        "source": source, "status": coverage_status, "reason": reason, "requested_count": requested,
        "checked_count": checked, "refresh_pending": pending,
        "fetched_at": _et(_value(snapshot, "fetched_at") or _value(snapshot, "checked_at")),
    }


def _section_status(items: Sequence[dict], coverage: Sequence[dict]) -> str:
    if not any(row["status"] != "checked" for row in coverage):
        return "ready" if items else "empty"
    if items or any(row["status"] in {"checked", "partial"} for row in coverage):
        return "partial"
    return "unavailable"


def _settled(event: dict[str, Any], now: datetime) -> bool:
    if event.get("result_status") == "published":
        return True
    if (event["date_end"] or event["date"]) < now.date():
        return True
    return event["occurred_at"] is not None and event["occurred_at"] <= now


def _set_result_status(event: dict[str, Any], now: datetime, *, published: bool = False) -> None:
    if published:
        event["result_status"] = "published"
    elif _settled(event, now):
        event["result_status"] = "unavailable"
    elif event["date"] <= now.date():
        event["result_status"] = "awaiting_release"
    else:
        event["result_status"] = "scheduled"


def _fed_events(snapshot: object, now: datetime) -> list[dict[str, Any]]:
    events = []
    hosts = _EVENT_SOURCES["federal_reserve"]
    for row in _value(snapshot, "events", ()):
        decision = _value(row, "decision")
        published = _date(_value(decision, "published_on"))
        day = _date(_value(row, "starts_on"))
        last_day = _date(_value(row, "ends_on"))
        statement = _url(_value(decision, "source_url") or _value(row, "statement_url"), hosts)
        has_result = bool(day and published and day <= published <= (last_day or day)
                          and published <= now.date() and statement)
        released = _et(_value(decision, "released_at")) if has_result else None
        if released and released > now:
            has_result = False
        event = _event(
            "fomc", "federal_reserve", _value(row, "event_id"), _value(row, "title"),
            day, _value(row, "source_url"), last_day=last_day,
            stamp=released if has_result else _value(row, "scheduled_at"),
            status=_value(row, "status", "scheduled"),
            details={"statement_url": statement if has_result else None, "stale": _value(snapshot, "status") == "stale"},
        )
        if event is None:
            continue
        if has_result:
            event["metrics"] = _metrics([{
                "key": f"target_rate_{label}", "actual": _value(decision, f"target_{side}"),
                "previous": _value(decision, f"previous_target_{side}"), "unit": "percent",
                "source_url": statement, "previous_source_url": _value(decision, "previous_source_url"),
            } for label, side in (("lower", "low"), ("upper", "high"))], hosts)
        _set_result_status(event, now, published=has_result)
        events.append(event)
    return events


def _macro_events(snapshot: object, source: str, now: datetime) -> list[dict[str, Any]]:
    events = []
    kinds = {"cpi", "employment"} if source == "bls" else {"gdp", "pce"}
    for row in _value(snapshot, "events", ()):
        kind = _value(row, "kind")
        if not isinstance(kind, str) or kind not in kinds:
            continue
        event = _event(
            kind, source, _value(row, "id"), _value(row, "title"), _date(_value(row, "date")),
            _value(row, "source_url"), stamp=_value(row, "scheduled_at"),
            details={"reference_period": _text(_value(row, "reference_period"), limit=40),
                     "stale": _value(snapshot, "status") == "stale"},
        )
        if event is None:
            continue
        if _settled(event, now):
            event["metrics"] = _metrics(_value(row, "metrics"), _EVENT_SOURCES[source])
        _set_result_status(event, now, published=any(metric["actual"] is not None for metric in event["metrics"]))
        events.append(event)
    return events


def _hearing_events(snapshot: object, holdings: Mapping[str, str | None], codes: set[str], now: datetime) -> list[dict]:
    events = []
    for row in _value(snapshot, "events", ()):
        symbol, source = _value(row, "symbol"), _value(row, "source")
        if symbol not in codes or source not in {"us_house", "us_senate"}:
            continue
        day = _date(_value(row, "report_date"))
        link = _value(row, "source_url")
        event = _event(
            "issuer_hearing", source, _value(row, "id") or f"hearing:{symbol}:{day}:{link}", _value(row, "title"),
            day, link, stamp=_value(row, "scheduled_at"), status=_value(row, "status", "scheduled"),
            symbol=symbol, name=_text(_value(row, "name")) or holdings.get(symbol),
            scope="holding" if symbol in holdings else "watchlist",
            details={
                "committee": _text(_value(row, "committee")), "witness": _text(_value(row, "witness")),
                "event_topic": _text(_value(row, "summary")), "event_topic_zh": _text(_value(row, "summary_zh")),
                "closed": _value(row, "closed"),
                "stale": _value(snapshot, "status") == "stale",
            },
        )
        if event is not None:
            _set_result_status(event, now)
            events.append(event)
    return events


def _calendar_call(source: str, module: str, method: str, mapper, **kwargs) -> tuple[list[dict], dict[str, Any]]:
    try:
        getter = getattr(import_module(f"src.services.{module}"), method)
        snapshot = getter(**kwargs)
        events = mapper(snapshot)
        return events, _coverage(source, snapshot, invalid=len(events) != len(_value(snapshot, "events", ())),
                                 scope_limited=source == "issuer_hearings")
    except Exception as exc:
        logger.warning("Home key dates %s unavailable (%s)", source, type(exc).__name__)
        return [], _coverage(source)


def _bls_outcomes(events: list[dict], config: Config, now: datetime, cache_only: bool) -> dict[str, Any] | None:
    targets = {
        (event["kind"], period): event for event in events if event["source"] == "bls"
        and event["occurred_at"] is not None and event["occurred_at"] <= now
        and (period := event["details"]["reference_period"])
    }
    if not targets:
        return None
    try:
        from src.services.us_key_date_results import get_bls_release_results

        snapshot = get_bls_release_results(list(targets), config=config, now=now, cache_only=cache_only)
        pending = snapshot.refresh_pending
        accounted = 0
        for key, event in targets.items():
            event["metrics"] = _metrics(snapshot.by_period.get(key), _EVENT_SOURCES["bls"])
            published = any(metric["actual"] is not None for metric in event["metrics"])
            accounted += int(published)
            _set_result_status(event, now, published=published)
        status = "ready" if accounted == len(targets) else "partial" if accounted else "unavailable"
        return _coverage("macro_results", {"status": status, "refresh_pending": pending},
                         requested=len(targets), checked=accounted)
    except Exception as exc:
        logger.warning("Home key dates BLS releases unavailable (%s)", type(exc).__name__)
        return _coverage("macro_results", requested=len(targets))


def _calendar_events(
    config: Config, now: datetime, start: date, end: date, holdings: Mapping[str, str | None],
    watchlist: set[str], *, cache_only: bool,
) -> tuple[list[dict], list[dict]]:
    interval = {"start": start, "end": end}
    markets = {"config": config, "now": now, "cache_only": cache_only, **interval}
    calls = [
        ("macro_fed", "us_fomc_calendar", "get_us_fomc_calendar", lambda data: _fed_events(data, now),
         {"allow_network": not cache_only, "now": now, **interval}),
        ("macro_bls", "us_macro_calendar", "get_us_macro_calendar", lambda data: _macro_events(data, "bls", now),
         {**markets, "end": now.date() + timedelta(days=60)}),
        ("macro_bea", "us_bea_calendar", "get_us_bea_calendar", lambda data: _macro_events(data, "bea", now), markets),
    ]
    codes = set(holdings) | watchlist
    if codes:
        calls.append(("issuer_hearings", "us_hearing_calendar", "get_us_hearing_calendar",
                      lambda data: _hearing_events(data, holdings, codes, now),
                      {"stock_codes": sorted(codes), "company_names": dict(holdings), **markets}))
    events, coverage = [], []
    for source, module, method, mapper, arguments in calls:
        items, check = _calendar_call(source, module, method, mapper, **arguments)
        if source == "issuer_hearings":
            check["requested_count"] = len(codes)
        events.extend(items)
        coverage.append(check)
    return events, coverage


def _earnings_timing(row: object) -> str:
    value = _value(row, "time_of_day")
    return value if isinstance(value, str) and value in _EARNINGS_TIMES else "unknown"


def _earnings_dates(
    config: Config, now: datetime, start: date, end: date, holdings: Mapping[str, str | None],
    tracked_calendar: Sequence[dict], *, cache_only: bool,
) -> tuple[list[dict], dict[tuple[str, date], dict], dict | None]:
    if not holdings:
        return [], {}, None
    upcoming = {
        (code, day): row for row in tracked_calendar
        if isinstance(code := _value(row, "symbol"), str) and code in holdings
        and (day := _date(_value(row, "report_date"))) is not None and start <= day <= end
    }
    results = {}
    try:
        from src.services.us_earnings_results import get_holding_earnings_results

        response = get_holding_earnings_results(
            sorted(holdings), config=config, now=now, start=start, end=end, cache_only=cache_only,
            priority_codes=tuple(dict.fromkeys(code for code, _ in upcoming)),
        )
        pending = response.pending_codes & holdings.keys()
        unavailable = response.unavailable_codes & holdings.keys()
        lookups = holdings.keys() - pending - unavailable
        coverage_status = "ready" if len(lookups) == len(holdings) else "partial" if lookups else "unavailable"
        coverage = _coverage("earnings_results", {
            "status": coverage_status, "refresh_pending": bool(pending), "checked_at": response.checked_at,
        }, requested=len(holdings), checked=len(lookups))
        for row in response.items:
            symbol, day = _value(row, "symbol"), _date(_value(row, "report_date"))
            if isinstance(symbol, str) and symbol in holdings and day is not None and start <= day <= end:
                results[symbol, day] = row
    except Exception as exc:
        logger.warning("Home key dates earnings releases unavailable (%s)", type(exc).__name__)
        coverage = _coverage("earnings_results", requested=len(holdings))

    events, details_by_date = [], {}
    for key in dict.fromkeys([*upcoming, *results]):
        code, day = key
        if not isinstance(code, str) or not is_us_stock_code(code) or day is None or not start <= day <= end:
            continue
        calendar, released = upcoming.get(key), results.get(key)
        window_end = _date(_value(calendar, "report_date_end"))
        stamp = _et(_value(released, "occurred_at"))
        result_source = _text(_value(released, "source"), limit=64) or ""
        result_hosts = _EARNINGS_SOURCES.get(result_source, ())
        result_link = _url(_value(released, "source_url"), result_hosts)
        publication = (
            result_link is not None and _value(released, "result_status") == "published" and day <= now.date()
            and (stamp is None or stamp.date() == day and stamp <= now)
        )
        observed = released if publication or not calendar else calendar
        source = _text(_value(observed, "source"), limit=64) or ""
        metrics = _metrics(_value(released, "metrics"), _EARNINGS_METRIC_HOSTS if result_hosts else ())
        if not publication:
            metrics = [{**metric, "actual": None} for metric in metrics
                       if metric["consensus"] is not None or metric["previous"] is not None]
        link = _url(_value(observed, "source_url"), _EARNINGS_SOURCES.get(source, ()))
        date_confirmed = _value(observed, "date_certainty") == "confirmed" or publication
        fiscal_end = _date(_value(released, "fiscal_period_end") or _value(calendar, "fiscal_date_ending"))
        estimate = _amount(_value(calendar, "estimate"))
        currency = _text(_value(calendar, "currency"), limit=8)
        forecast_link = _url(_value(calendar, "source_url"), _EARNINGS_SOURCES.get(_value(calendar, "source"), ()))
        if estimate is not None and forecast_link and not any(
            metric["key"] == "eps" and metric["consensus"] is not None for metric in metrics
        ):
            # Keep the calendar forecast separate if its unit or source differs from reported EPS.
            metrics.append({
                "key": "eps" if not any(metric["key"] == "eps" for metric in metrics) else "eps_consensus",
                "unit": "usd_per_share" if currency == "USD" else "per_share", "currency": currency,
                "consensus": estimate, "source_url": forecast_link, "consensus_source_url": forecast_link,
            })
        event = _event(
            "earnings", source, f"earnings:{code}:{day}", f"{code} earnings", day, link, last_day=window_end,
            stamp=stamp, status="scheduled" if date_confirmed else "tentative",
            symbol=code, name=holdings[code] or _text(_value(calendar, "name")), scope="holding",
            time_of_day=_earnings_timing(observed), details={
                "reference_period": _text(_value(released, "reference_period"), limit=40),
                "fiscal_period_end": fiscal_end, "stale": _value(observed, "stale") is True,
            },
        )
        # Existing weekly calendar events can legitimately have no source link.
        # They still receive the additive result slots even though key dates require a link.
        timing = event or {"date": day, "date_end": window_end, "occurred_at": stamp}
        _set_result_status(timing, now, published=publication)
        details_by_date[key] = {
            "metrics": metrics, "result_status": timing["result_status"],
            "impact_topics": _IMPACT_TOPICS["earnings"], "fiscal_period_end": fiscal_end,
        }
        if event is not None:
            event["metrics"] = metrics
            events.append(event)
    return events, details_by_date, coverage


def _order(event: dict[str, Any]) -> tuple:
    stamp = event["occurred_at"]
    return event["date"], stamp is None, stamp or datetime.combine(event["date"], time.max, tzinfo=_ET), event["id"]


def _attach_bls_next_release(events: Sequence[dict], now: datetime, visible_end: date) -> None:
    next_by_kind = {}
    for item in sorted(events, key=_order):
        stamp = item["occurred_at"]
        if item["source"] == "bls" and stamp is not None and stamp > now:
            next_by_kind.setdefault(item["kind"], item)
    for item in events:
        later = next_by_kind.get(item["kind"])
        if item["source"] == "bls" and later and _settled(item, now) and later["date"] > visible_end:
            item["details"].update(next_scheduled_at=later["occurred_at"], next_source_url=later["source_url"])


def build_home_key_dates(
    *, config: Config, now: datetime, holdings: Mapping[str, str | None], watchlist: set[str],
    tracked_calendar: Sequence[dict] = (), cache_only: bool = False,
) -> tuple[dict[str, Any], dict[tuple[str, date], dict]]:
    """Read each source's bounded cache and return future dates plus recent observations."""
    now = now.astimezone(_ET)
    today = now.date()
    recent_start, end = today - timedelta(days=6), today + timedelta(days=29)
    events, coverage = _calendar_events(config, now, recent_start, end, holdings, watchlist, cache_only=cache_only)
    _attach_bls_next_release(events, now, end)
    events = [event for event in events if event["date"] <= end and (event["date_end"] or event["date"]) >= recent_start]
    scheduling_coverage = coverage.copy()
    if macro_results := _bls_outcomes(events, config, now, cache_only):
        coverage.append(macro_results)
    earnings, earnings_details, earnings_coverage = _earnings_dates(
        config, now, recent_start, end, holdings, tracked_calendar, cache_only=cache_only,
    )
    if earnings_coverage is not None:
        coverage.append(earnings_coverage)
    unique = {event["id"]: event for event in [*events, *earnings]}
    upcoming, recent = [], []
    for event in unique.values():
        if _settled(event, now):
            recent.append(event)
        else:
            upcoming.append(event)
    upcoming.sort(key=_order)
    recent.sort(key=lambda event: (
        -event["date"].toordinal(), event["occurred_at"] is None,
        -(event["occurred_at"].timestamp() if event["occurred_at"] else 0), event["id"],
    ))
    return {
        "status": _section_status(upcoming, scheduling_coverage),
        "recent_status": _section_status(recent, coverage),
        "items": upcoming,
        "recent_items": recent,
        "unavailable_sources": [row["source"] for row in coverage if row["status"] != "checked"],
        "coverage": coverage,
        "window_start": today, "window_end": end,
        "recent_window_start": recent_start, "recent_window_end": today,
        "timezone": _ET.key,
    }, earnings_details
