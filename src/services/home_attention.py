"""Read recent US position and watchlist events from known, attributable evidence."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
from statistics import mean
from typing import Any

from sqlalchemy import desc, func, select

from data_provider.us_index_mapping import is_us_stock_code
from src.config import Config
from src.core.trading_calendar import get_market_now, get_trading_dates, get_trading_session_close
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.decision_signal_service import DECISION_ACTIONS, DecisionSignalService
from src.services.portfolio_service import PortfolioService
from src.services.portfolio_signal_service import list_signal_positions, portfolio_signal_identity
from src.services.us_earnings_calendar import get_us_earnings_calendar
from src.services.us_public_earnings import get_public_us_earnings
from src.services.watchlist_quotes import _session_slot
from src.storage import AnalysisHistory, DatabaseManager, DecisionSignalRecord, StockDaily, to_utc_naive_datetime

logger = logging.getLogger(__name__)
_MA_SESSIONS = 20
_VOLUME_MULTIPLE = 2.0
_SIGNAL_MAX_AGE = timedelta(days=7)
_SIGNAL_BASELINE_MAX_AGE = timedelta(days=180)
_ATTENTION_LIMIT = 5
_EARNINGS_NEARBY = timedelta(days=3)
_POST_CLOSE_CHECK = timedelta(minutes=15)
_EVENING_CHECK = timedelta(hours=2, minutes=15)


class HomeAttentionAccountNotFound(ValueError):
    """An explicitly requested active account is absent."""


@dataclass(frozen=True)
class _Universe:
    holdings: dict[str, str | None]
    watchlist: set[str]

    @property
    def codes(self) -> list[str]:
        # The shared public earnings batch handles up to 64 symbols per pass.
        return sorted(self.holdings) + sorted(self.watchlist - self.holdings.keys())


def _us_code(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    code = raw.strip().upper().removesuffix(".US").replace("-", ".").replace("_", ".")
    return code if is_us_stock_code(code) else None


def _aliases(codes: Iterable[str]) -> list[str]:
    variants = set()
    for code in codes:
        spellings = {code, code.replace(".", "-"), code.replace(".", "_")}
        variants.update(spellings | {f"{spelling}.US" for spelling in spellings})
    return sorted(variants)


def _coverage(
    source: str, status: str = "checked", *, checked: int | None = None,
    requested: int | None = None, reason: str | None = None,
) -> dict[str, Any]:
    return {"source": source, "status": status, "checked_count": checked, "requested_count": requested, "reason": reason}


def _section(items: list[dict[str, Any]], coverage: list[dict[str, Any]]) -> dict[str, Any]:
    unavailable = [row["source"] for row in coverage if row["status"] != "checked"]
    evidence = [row for row in coverage if row["source"] in {"signals", "daily_prices", "earnings"}]
    if not unavailable:
        status = "ready" if items else "empty"
    elif items or any(row["status"] in {"checked", "partial"} for row in (evidence or coverage)):
        status = "partial"
    else:
        status = "unavailable"
    return {"status": status, "items": items, "unavailable_sources": unavailable, "coverage": coverage}


def _event(
    universe: _Universe, code: str, *, kind: str, event_id: str, event_date: date, source: str,
    name: str | None = None, date_end: date | None = None, occurred_at: datetime | None = None,
    report_id: int | None = None, time_of_day: str = "unknown", **details: Any,
) -> dict[str, Any]:
    return {
        "id": event_id,
        "kind": kind,
        "stock_code": code,
        "stock_name": name or universe.holdings.get(code),
        "date": event_date,
        "date_end": date_end,
        "occurred_at": occurred_at,
        "time_of_day": time_of_day,
        "source": source,
        "scope": "holding" if code in universe.holdings else "watchlist",
        "navigation": {"kind": "report" if report_id is not None else "stock", "report_id": report_id},
        "details": details,
    }


def _read_holdings(
    db: DatabaseManager, *, account_id: int | None, as_of: date,
) -> dict[str, str | None]:
    repo = PortfolioRepository(db)
    if account_id is not None and repo.get_account(account_id, include_inactive=False) is None:
        raise HomeAttentionAccountNotFound
    snapshot = PortfolioService(repo).get_portfolio_snapshot(
        account_id=account_id, as_of=as_of, include_realtime=False, read_only=True,
    )
    holdings: dict[str, str | None] = {}
    for _, position, identity in list_signal_positions(snapshot):
        if identity is None or identity[0] != "us" or not (code := _us_code(identity[1])):
            continue
        if position.get("quantity", 0) > 0:
            holdings.setdefault(code, position.get("stock_name"))
    return holdings


def _report_signal_pair(
    rows: list[tuple[Any, str, str | None, datetime | None]],
) -> tuple[DecisionSignalRecord, DecisionSignalRecord] | None:
    newest, *older = rows
    current, report_code, report_kind, report_time = newest
    if not _valid_report_signal(current, report_code, report_kind, report_time):
        return None
    for previous, code, kind, stamp in older:
        if previous.source_report_id == current.source_report_id:
            continue
        if _valid_report_signal(previous, code, kind, stamp):
            return current, previous
        # Respect a removed or archived recommendation instead of jumping past it.
        return None
    return None


def _valid_report_signal(
    row: DecisionSignalRecord, report_code: str | None, report_kind: str | None, report_time: datetime | None,
) -> bool:
    return bool(
        row.status != "archived"
        and row.action in DECISION_ACTIONS
        and _us_code(report_code) == _us_code(row.stock_code)
        and report_kind not in {"market_review", "index"}
        and report_time is not None
        and DecisionSignalService._coerce_history_created_at_to_utc_naive(report_time) <= row.created_at
    )


def _signal_events(
    db: DatabaseManager, universe: _Universe, now: datetime,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    aliases = _aliases(universe.codes)
    cutoff = to_utc_naive_datetime(now)
    signal = DecisionSignalRecord
    groups = defaultdict(list)
    with db.get_session() as session:
        for offset in range(0, len(aliases), 400):
            # Limit each exact spelling/profile/horizon, then merge aliases before comparing.
            cohort = (signal.stock_code, signal.decision_profile, signal.horizon)
            by_report = select(
                signal.id.label("id"),
                func.row_number().over(
                    partition_by=(*cohort, signal.source_report_id),
                    order_by=(desc(signal.created_at), desc(signal.id)),
                ).label("report_rank"),
            ).where(
                signal.market == "us", signal.stock_code.in_(aliases[offset:offset + 400]),
                signal.source_type.in_(("analysis", "agent")), signal.source_report_id.is_not(None),
                signal.created_at.between(cutoff - _SIGNAL_BASELINE_MAX_AGE, cutoff),
            ).subquery()
            ranked = select(
                signal.id.label("id"),
                func.row_number().over(
                    partition_by=cohort, order_by=(desc(signal.created_at), desc(signal.id)),
                ).label("rank"),
            ).join(by_report, by_report.c.id == signal.id).where(by_report.c.report_rank == 1).subquery()
            rows = session.execute(
                select(signal, AnalysisHistory.code, AnalysisHistory.report_type, AnalysisHistory.created_at)
                .join(ranked, ranked.c.id == signal.id)
                .outerjoin(AnalysisHistory, AnalysisHistory.id == signal.source_report_id)
                .where(ranked.c.rank <= 2)
            )
            for row in rows:
                observation = row[0]
                key = (_us_code(observation.stock_code), observation.decision_profile, observation.horizon)
                groups[key].append(row)

    events: dict[tuple[str, date], dict[str, Any]] = {}
    comparable = set()
    for (code, profile, _), rows in groups.items():
        rows.sort(key=lambda item: (item[0].created_at, item[0].id), reverse=True)
        pair = _report_signal_pair(rows)
        if not pair:
            continue
        current, previous = pair
        comparable.add(code)
        stamp = current.created_at.replace(tzinfo=timezone.utc)
        if now - stamp > _SIGNAL_MAX_AGE or current.action == previous.action:
            continue
        day = get_market_now("us", current_time=stamp).date()
        event = _event(
            universe, code, kind="signal_changed", event_id=f"signal:{code}:{current.source_report_id}",
            event_date=day, occurred_at=stamp,
            source=current.source_type, name=current.stock_name, report_id=current.source_report_id,
            previous_action=previous.action, action=current.action, decision_profile=profile,
        )
        previous_event = events.get((code, day))
        if previous_event is None or (stamp, event["id"]) > (previous_event["occurred_at"], previous_event["id"]):
            events[code, day] = event
    return list(events.values()), _coverage(
        "signals", checked=len(comparable), requested=len(universe.codes),
        reason="no_history" if not comparable else "partial_history" if len(comparable) < len(universe.codes) else None,
    )


def _positive(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and isfinite(value) and value > 0 else None


def _daily_events(
    db: DatabaseManager, universe: _Universe, now: datetime,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    today = get_market_now("us", current_time=now).date()
    calendar = get_trading_dates("us", today - timedelta(days=60), today)
    if calendar is None or len(calendar) <= _MA_SESSIONS:
        return [], _coverage("daily_prices", "unavailable", requested=len(universe.codes), reason="calendar_unavailable")
    dates = [label.date() for label in calendar]
    close_at = get_trading_session_close("us", dates[-1])
    if close_at is None:
        return [], _coverage("daily_prices", "unavailable", requested=len(universe.codes), reason="calendar_unavailable")
    if close_at > now:
        dates.pop()
        close_at = get_trading_session_close("us", dates[-1])
    if close_at is None:
        return [], _coverage("daily_prices", "unavailable", requested=len(universe.codes), reason="calendar_unavailable")
    dates = dates[-(_MA_SESSIONS + 1):]
    as_of = dates[-1]
    if len(dates) <= _MA_SESSIONS:
        return [], _coverage("daily_prices", "unavailable", requested=len(universe.codes), reason="calendar_unavailable")
    groups = defaultdict(dict)
    aliases = _aliases(universe.codes)
    with db.get_session() as session:
        for offset in range(0, len(aliases), 400):
            rows = session.execute(select(
                StockDaily.code, StockDaily.date, StockDaily.close, StockDaily.volume,
                StockDaily.data_source, StockDaily.updated_at,
            ).where(StockDaily.code.in_(aliases[offset:offset + 400]), StockDaily.date.in_(dates)))
            for code, day, price, volume, source, revision in rows:
                if source and revision is not None and close_at <= revision.astimezone(timezone.utc) <= now:
                    # A provider's later backfill can rescale adjusted prices. Use one saved batch.
                    groups[code, source, revision][day] = (_positive(price), _positive(volume))

    editions = defaultdict(list)
    for (raw_code, source, revision), by_day in groups.items():
        if len(by_day) == len(dates):
            editions[_us_code(raw_code)].append((revision.astimezone(timezone.utc), source, raw_code, by_day))
    events = []
    checked = 0
    partly_checked = 0
    for code, windows in editions.items():
        _, source, _, by_day = max(windows, key=lambda window: (
            sum(all(point[index] is not None for point in window[3].values()) for index in (0, 1)),
            *window[:3],
        ))
        prices, volumes = zip(*(by_day[day] for day in dates), strict=True)
        has_prices = all(price is not None for price in prices)
        has_volumes = all(volume is not None for volume in volumes)
        checked += int(has_prices and has_volumes)
        partly_checked += int(has_prices != has_volumes)
        if has_volumes:
            ratio = volumes[-1] / mean(volumes[:-1])
            if ratio >= _VOLUME_MULTIPLE and isfinite(ratio):
                events.append(_event(
                    universe, code, kind="volume_spike", event_id=f"volume:{code}:{as_of}",
                    event_date=as_of, occurred_at=close_at, source=source,
                    ratio=round(ratio, 3), baseline_sessions=_MA_SESSIONS,
                ))
        if has_prices:
            prior_ma = mean(prices[:-1])
            latest_ma = mean(prices[1:])
            prior_gap, latest_gap = prices[-2] - prior_ma, prices[-1] - latest_ma
            direction = "up" if prior_gap <= 0 < latest_gap else "down" if prior_gap >= 0 > latest_gap else None
            if direction:
                events.append(_event(
                    universe, code, kind="ma_cross", event_id=f"sma20:{code}:{as_of}",
                    event_date=as_of, occurred_at=close_at, source=source, direction=direction,
                    moving_average_period=_MA_SESSIONS, current_close=prices[-1], moving_average=latest_ma,
                ))
    total = len(universe.codes)
    return events, _coverage(
        "daily_prices", "checked" if checked == total else "partial" if checked or partly_checked else "unavailable",
        checked=checked, requested=total, reason=None if checked == total else "incomplete_completed_bars",
    )


def _earnings_events(
    universe: _Universe, now: datetime, config: Config,
) -> tuple[list[dict[str, Any]], set[str], set[str], set[str]]:
    ordered_codes = universe.codes
    codes = set(ordered_codes)
    public = get_public_us_earnings(ordered_codes, now=now)
    pending = set(public.get("pending_codes", []))
    missing = set(public["unresolved_codes"]) - pending
    checked = codes - set(public["unresolved_codes"])
    events = {}
    stale = set()
    for row in public["events"]:
        code = _us_code(row["symbol"])
        if code not in codes:
            continue
        report_date = date.fromisoformat(row["report_date"])
        end_date = date.fromisoformat(row["report_date_end"]) if row["report_date_end"] else None
        events[code] = _event(
            universe, code, kind="earnings", event_id=f"earnings:{code}:{report_date}",
            event_date=report_date, date_end=end_date, source=row["source"],
            name=row["name"], time_of_day=row["time_of_day"],
        )

    if missing:
        calendar = get_us_earnings_calendar(config=config, now=now, cache_only=True)
        if calendar.status in {"ready", "stale"}:
            today = now.date()
            for row in sorted(calendar.events, key=lambda event: event.report_date):
                code = _us_code(row.symbol)
                if code not in missing or row.report_date < today or code in events:
                    continue
                events[code] = _event(
                    universe, code, kind="earnings", event_id=f"earnings:{code}:{row.report_date}",
                    event_date=row.report_date, source="alpha_vantage", name=row.name, time_of_day=row.time_of_day,
                )
                (checked if calendar.status == "ready" else stale).add(code)
    return list(events.values()), checked, pending, stale


def _earnings_coverage(
    codes: set[str], checked: set[str], pending: set[str], stale: set[str],
) -> dict[str, Any]:
    seen = len(codes & checked)
    if seen == len(codes):
        return _coverage("earnings", checked=seen, requested=len(codes))
    return _coverage(
        "earnings", "partial" if seen or codes & stale else "unavailable", checked=seen, requested=len(codes),
        reason="public_pending" if codes & pending else "cached_earnings_stale" if codes & stale else "earnings_unverified",
    )


def _importance(event: dict[str, Any], today: date) -> tuple:
    kind = event["kind"]
    details = event["details"]
    if kind == "signal_changed":
        priority = 0 if details["action"] in {"sell", "reduce", "avoid"} else 2
    elif kind == "earnings":
        priority = 1
    elif kind == "ma_cross" and details["direction"] == "down":
        priority = 3
    else:
        priority = 4
    return priority, event["scope"] != "holding", abs((event["date"] - today).days), event["id"]


def _source_error(source: str, error: Exception, *, requested: int | None = None) -> dict[str, Any]:
    logger.warning("Home attention %s unavailable (%s)", source, type(error).__name__)
    return _coverage(source, "unavailable", checked=0, requested=requested, reason="source_error")


def _home_refresh_schedule(now: datetime) -> tuple[str, datetime | None]:
    market = _session_slot(now)
    if market.market_state == "unknown":
        return market.market_state, None
    candidates = [market.next] if market.next else []
    if close := get_trading_session_close("us", now.date()):
        # A close may be stored just after settlement or by the evening report run.
        candidates.extend((close + _POST_CLOSE_CHECK, close + _EVENING_CHECK))
    if now.weekday() == 4:
        candidates.append(datetime.combine(now.date() + timedelta(days=1), time.min, tzinfo=now.tzinfo))
    return market.market_state, min((stamp for stamp in candidates if stamp > now), default=None)


def build_home_attention(
    *, db_manager: DatabaseManager, config: Config, read_watchlist: Callable[[], list[str]],
    account_id: int | None = None, now: datetime | None = None,
) -> dict[str, Any]:
    """Build independent bounded sections without on-demand per-symbol market calls."""
    market_now = get_market_now("us", current_time=now)
    today = market_now.date()
    watchlist, holdings = set(), {}
    try:
        holdings = _read_holdings(db_manager, account_id=account_id, as_of=today)
        holdings_coverage = _coverage("holdings", checked=len(holdings))
    except HomeAttentionAccountNotFound:
        raise
    except Exception as exc:
        holdings_coverage = _source_error("holdings", exc)
    try:
        watchlist = {code for raw in read_watchlist() if (code := _us_code(raw))}
        watchlist_coverage = _coverage("watchlist", checked=len(watchlist))
    except Exception as exc:
        watchlist_coverage = _source_error("watchlist", exc)

    universe = _Universe(holdings, watchlist)
    codes = set(universe.codes)
    attention_coverage = [holdings_coverage, watchlist_coverage]
    weekly_coverage = [holdings_coverage]
    scheduled = get_trading_dates("us", today, today + timedelta(days=16))
    monday = today - timedelta(days=today.weekday())
    if today.weekday() >= 5:
        monday += timedelta(days=7)
    if scheduled is not None and not any(monday <= label.date() <= monday + timedelta(days=4) for label in scheduled):
        # During a fully elapsed week (e.g. closed Friday), retain this week's empty view.
        if today <= monday:
            monday += timedelta(days=7)
    friday = monday + timedelta(days=4)

    attention = []
    week = []
    if codes:
        for source, build in (("signals", _signal_events), ("daily_prices", _daily_events)):
            try:
                items, coverage = build(db_manager, universe, market_now)
                attention.extend(items)
            except Exception as exc:
                coverage = _source_error(source, exc, requested=len(codes))
            attention_coverage.append(coverage)
        try:
            earnings, checked, pending, stale = _earnings_events(universe, market_now, config)
            attention_coverage.append(_earnings_coverage(codes, checked, pending, stale))
            if holdings:
                weekly_coverage.append(_earnings_coverage(set(holdings), checked, pending, stale))
            for item in earnings:
                start, end = item["date"], item["date_end"] or item["date"]
                if end >= today and start <= today + _EARNINGS_NEARBY:
                    attention.append(item)
                if item["scope"] == "holding" and end >= max(today, monday) and start <= friday:
                    week.append(item)
        except Exception as exc:
            attention_coverage.append(_source_error("earnings", exc, requested=len(codes)))
            if holdings:
                weekly_coverage.append(_coverage("earnings", "unavailable", requested=len(holdings), reason="source_error"))

    week.sort(key=lambda item: (item["date"], item["stock_code"], item["id"]))
    weekly_ids = {item["id"] for item in week}
    distinct_attention = [item for item in attention if item["id"] not in weekly_ids]
    distinct_attention.sort(key=lambda item: _importance(item, today))
    market_state, next_refresh = _home_refresh_schedule(market_now)
    return {
        "attention": {
            **_section(distinct_attention[:_ATTENTION_LIMIT], attention_coverage),
            "weekly_overlap_count": len(attention) - len(distinct_attention),
        },
        "weekly_events": {**_section(week, weekly_coverage), "week_start": monday, "week_end": friday},
        "checked_at": market_now.astimezone(timezone.utc),
        "market_state": market_state,
        "next_refresh_at": next_refresh,
    }
