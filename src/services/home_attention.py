"""Read recent US position and watchlist events from known, attributable evidence."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from functools import partial
from math import isfinite
from statistics import mean
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import load_only

from data_provider.us_index_mapping import is_us_stock_code
from src.config import Config
from src.core.trading_calendar import get_market_now, get_trading_dates, get_trading_session_close
from src.repositories.portfolio_repo import PortfolioRepository
from src.schemas.decision_action import localize_action_label, normalize_decision_action_source
from src.schemas.decision_profile import VALID_DECISION_PROFILES
from src.services.decision_signal_service import DECISION_ACTIONS, HORIZONS, MARKET_PHASES, DecisionSignalService
from src.services.home_daily_evidence import read_home_daily_evidence
from src.services.home_key_dates import build_home_key_dates
from src.services.portfolio_service import PortfolioService
from src.services.portfolio_signal_service import list_signal_positions, portfolio_signal_identity
from src.services.us_earnings_calendar import get_tracked_us_earnings, summarize_tracked_earnings
from src.services.watchlist_quotes import _session_slot
from src.storage import AnalysisHistory, DatabaseManager, DecisionSignalRecord, to_utc_naive_datetime
from src.utils.data_processing import parse_json_field

logger = logging.getLogger(__name__)
_MA_SESSIONS = 20
_VOLUME_MULTIPLE = 2.0
_SIGNAL_MAX_AGE = timedelta(days=7)
_SIGNAL_BASELINE_MAX_AGE = timedelta(days=180)
_SIGNAL_REPORTS_PER_SYMBOL = 6
_SIGNAL_ROWS_PER_REPORT = 32
_STOCK_REPORT_TYPES = {"", "simple", "full", "brief", "detailed", "stock"}
_SIGNAL_COUNT_KEYS = ("no_reports", "no_recent_reports", "no_recommendations", "no_comparable_history", "unchanged", "changed")
_ATTENTION_LIMIT = 5
_EARNINGS_NEARBY = timedelta(days=3)
_POST_CLOSE_CHECK = timedelta(minutes=16)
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


@dataclass(frozen=True)
class _ReportRecommendation:
    source: str
    source_agent: str | None
    profile: str | None
    horizon: str | None
    position_state: str | None
    action: str | None

    @property
    def comparison_key(self) -> tuple[str, str | None, str | None, str | None, str | None]:
        return self.source, self.source_agent, self.profile, self.horizon, self.position_state


def _report_json(value: Any) -> dict[str, Any]:
    try:
        decoded = parse_json_field(value)
    except RecursionError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _report_action(raw: dict[str, Any]) -> str | None:
    source = normalize_decision_action_source(raw.get("decision_action_source"))
    if raw.get("decision_action_source") is not None and source is None:
        return None
    if raw.get("success") is not True or source not in {None, "model_action", "model_advice"}:
        return None
    action = raw.get("action")
    if isinstance(action, str) and action in DECISION_ACTIONS:
        return action
    if source == "model_advice":
        advice = raw.get("operation_advice")
        language = raw.get("report_language")
        if isinstance(advice, str) and advice.strip() and (language is None or isinstance(language, str)):
            return next((action for action in DECISION_ACTIONS
                         if advice.strip() == localize_action_label(action, language)), None)
    return None


def _report_recommendations(
    report: AnalysisHistory, code: str, stamp: datetime, rows: list[DecisionSignalRecord], *, phase: str | None,
) -> dict[tuple[str, str | None, str | None, str | None, str | None], _ReportRecommendation]:
    raw = _report_json(report.raw_result)
    raw_source = normalize_decision_action_source(raw.get("decision_action_source"))
    if raw.get("success") is False or raw.get("error_message") or raw_source in {"missing", "failed"}:
        return {}
    if raw.get("code") and _us_code(raw["code"]) != code:
        return {}

    found = {}
    linked_report = False
    for row in rows:
        if _us_code(row.stock_code) != code or row.market != "us" or row.created_at < stamp:
            continue
        linked_report = True
        metadata = _report_json(row.metadata_json)
        basis = normalize_decision_action_source(metadata.get("decision_action_source")) or raw_source
        if basis in {"missing", "failed"}:
            continue
        position_state = None
        if basis == "position_advice":
            holding = metadata.get("holding_state")
            position_state = holding if isinstance(holding, str) and holding in {"holding", "empty"} else "unknown"
        candidate = _ReportRecommendation(
            row.source_type, row.source_agent,
            row.decision_profile if row.decision_profile in VALID_DECISION_PROFILES else None,
            row.horizon if row.horizon in HORIZONS else None,
            position_state,
            row.action if row.status != "archived" and row.action in DECISION_ACTIONS else None,
        )
        found.setdefault(candidate.comparison_key, candidate)
    if linked_report:
        return found

    # Recover only the report's already-stored action. Do not turn sentiment scores,
    # conditional prose, or an archived/reassessed signal into a new recommendation.
    action = _report_action(raw)
    if action is None:
        return {}
    # Both stock report producers use the same balanced analysis extractor.
    # An explicit unknown value still lacks proof about the decision profile.
    profile = raw.get("decision_profile", "balanced")
    horizon = raw.get("horizon")
    if horizon is None and (action == "alert" or isinstance(phase, str) and phase in MARKET_PHASES):
        horizon = DecisionSignalService._default_horizon(action=action, market_phase=phase)
    candidate = _ReportRecommendation(
        "analysis", None,
        profile if isinstance(profile, str) and profile in VALID_DECISION_PROFILES else None,
        horizon if isinstance(horizon, str) and horizon in HORIZONS else None,
        None, action,
    )
    return {candidate.comparison_key: candidate}


def _signal_events(
    db: DatabaseManager, universe: _Universe, now: datetime,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    aliases = _aliases(universe.codes)
    cutoff = to_utc_naive_datetime(now)
    local_now = now.astimezone().replace(tzinfo=None)
    history = AnalysisHistory
    signal = DecisionSignalRecord
    reports = defaultdict(list)
    counts = dict.fromkeys(_SIGNAL_COUNT_KEYS, 0)
    events = []
    saved_phase = case(
        (func.json_valid(history.context_snapshot) == 1,
         func.json_extract(history.context_snapshot, "$.market_phase_summary.phase")),
        else_=None,
    )
    with db.get_session() as session:
        for offset in range(0, len(aliases), 400):
            # Group repeated saves from one query before limiting distinct reports.
            # A malformed or absent snapshot still returns its report and raw action.
            revisions = select(
                history.id.label("id"), history.code.label("code"), history.created_at.label("created_at"),
                func.row_number().over(
                    partition_by=(history.code, func.coalesce(func.nullif(history.query_id, ""), history.id)),
                    order_by=(history.created_at.desc(), history.id.desc()),
                ).label("revision"),
            ).where(
                history.code.in_(aliases[offset:offset + 400]),
                func.coalesce(func.lower(history.report_type), "").in_(_STOCK_REPORT_TYPES),
                history.created_at.between(local_now - _SIGNAL_BASELINE_MAX_AGE - timedelta(days=1), local_now),
            ).subquery()
            ranked = select(
                revisions.c.id,
                func.row_number().over(
                    partition_by=revisions.c.code, order_by=(revisions.c.created_at.desc(), revisions.c.id.desc()),
                ).label("rank"),
            ).where(revisions.c.revision == 1).subquery()
            rows = session.execute(
                select(history, saved_phase).join(ranked, ranked.c.id == history.id)
                .options(load_only(history.id, history.code, history.name, history.query_id, history.created_at, history.raw_result))
                .where(ranked.c.rank <= _SIGNAL_REPORTS_PER_SYMBOL)
            )
            for row, phase in rows:
                stamp = DecisionSignalService._coerce_history_created_at_to_utc_naive(row.created_at)
                if cutoff - _SIGNAL_BASELINE_MAX_AGE <= stamp <= cutoff:
                    reports[_us_code(row.code)].append((stamp, row, phase))

        for code in universe.codes:
            ordered = sorted(reports.get(code, []), key=lambda item: (item[0], item[1].id), reverse=True)
            distinct = {}
            for stamp, report, phase in ordered:
                distinct.setdefault(report.query_id or report.id, (stamp, report, phase))
            reports[code] = list(distinct.values())[:_SIGNAL_REPORTS_PER_SYMBOL]
        report_ids = [report.id for rows in reports.values() for _, report, _ in rows]
        linked = defaultdict(list)
        for offset in range(0, len(report_ids), 400):
            ranked_signals = select(
                signal.id.label("id"), func.row_number().over(
                    partition_by=signal.source_report_id,
                    order_by=(signal.created_at.desc(), signal.id.desc()),
                ).label("rank"),
            ).where(
                signal.source_report_id.in_(report_ids[offset:offset + 400]),
                signal.market == "us", signal.source_type.in_(("analysis", "agent")), signal.created_at <= cutoff,
                func.coalesce(signal.source_agent, "") != "decision_profile_reassess",
            ).subquery()
            rows = session.scalars(select(signal).join(ranked_signals, ranked_signals.c.id == signal.id)
                .where(ranked_signals.c.rank <= _SIGNAL_ROWS_PER_REPORT).options(load_only(
                signal.source_report_id, signal.stock_code, signal.market, signal.source_type, signal.source_agent,
                signal.decision_profile, signal.horizon, signal.action, signal.status, signal.created_at, signal.metadata_json,
            )).order_by(signal.created_at.desc(), signal.id.desc()))
            for row in rows:
                linked[row.source_report_id].append(row)

        for code in universe.codes:
            rows = reports[code]
            if not rows:
                counts["no_reports"] += 1
                continue
            (stamp, latest, phase), *older = rows
            if cutoff - stamp > _SIGNAL_MAX_AGE:
                counts["no_recent_reports"] += 1
                continue
            current = _report_recommendations(latest, code, stamp, linked[latest.id], phase=phase)
            if not any(candidate.action for candidate in current.values()):
                counts["no_recommendations"] += 1
                continue

            previous_by_key = {}
            for previous_stamp, previous_report, previous_phase in older:
                previous = _report_recommendations(
                    previous_report, code, previous_stamp, linked[previous_report.id], phase=previous_phase,
                )
                for key, candidate in previous.items():
                    previous_by_key.setdefault(key, candidate)
            pairs = [(candidate, previous_by_key[key]) for key, candidate in current.items()
                     if candidate.action and candidate.profile and candidate.horizon and candidate.position_state != "unknown"
                     and key in previous_by_key and previous_by_key[key].action]
            if not pairs:
                counts["no_comparable_history"] += 1
                continue
            change = next(((candidate, previous) for candidate, previous in pairs if candidate.action != previous.action), None)
            counts["changed" if change else "unchanged"] += 1
            if change:
                candidate, previous = change
                stamp = stamp.replace(tzinfo=timezone.utc)
                events.append(_event(
                    universe, code, kind="signal_changed", event_id=f"signal:{code}:{latest.id}",
                    event_date=get_market_now("us", current_time=stamp).date(), occurred_at=stamp,
                    source=candidate.source, name=latest.name, report_id=latest.id,
                    previous_action=previous.action, action=candidate.action, decision_profile=candidate.profile,
                ))

    comparable = counts["changed"] + counts["unchanged"]
    requested = len(universe.codes)
    reason = None if comparable == requested else "partial_history" if comparable else "no_history"
    coverage = _coverage("signals", "partial" if reason else "checked", checked=comparable, requested=requested, reason=reason)
    return events, {**coverage, "reason_counts": counts}


def _daily_events(
    db: DatabaseManager, universe: _Universe, now: datetime, *, allow_backfill: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    codes = universe.codes
    result = read_home_daily_evidence(db, codes, now=now, allow_backfill=allow_backfill)
    if not result.sessions or result.closed_at is None:
        return [], _coverage("daily_prices", "unavailable", requested=len(codes), reason="calendar_unavailable")
    as_of, close_at = result.sessions[-1], result.closed_at
    events = []
    checked = latest_checked = close_checked = volume_checked = 0
    reason_counts: Counter[str] = Counter()
    for code, evidence in result.by_symbol.items():
        latest_checked += int(evidence.latest_close)
        close_checked += int(evidence.prices is not None)
        volume_checked += int(evidence.volumes is not None)
        checked += int(evidence.prices is not None and evidence.volumes is not None)
        reason_counts.update(evidence.reasons)
        if evidence.volumes is not None:
            volumes = evidence.volumes.values
            ratio = volumes[-1] / mean(volumes[:-1])
            if ratio >= _VOLUME_MULTIPLE and isfinite(ratio):
                events.append(_event(
                    universe, code, kind="volume_spike", event_id=f"volume:{code}:{as_of}",
                    event_date=as_of, occurred_at=close_at, source=evidence.volumes.source,
                    ratio=round(ratio, 3), baseline_sessions=_MA_SESSIONS,
                ))
        if evidence.prices is not None:
            prices = evidence.prices.values
            prior_ma = mean(prices[:-1])
            latest_ma = mean(prices[1:])
            prior_gap, latest_gap = prices[-2] - prior_ma, prices[-1] - latest_ma
            direction = "up" if prior_gap <= 0 < latest_gap else "down" if prior_gap >= 0 > latest_gap else None
            if direction:
                events.append(_event(
                    universe, code, kind="ma_cross", event_id=f"sma20:{code}:{as_of}",
                    event_date=as_of, occurred_at=close_at, source=evidence.prices.source, direction=direction,
                    moving_average_period=_MA_SESSIONS, current_close=prices[-1], moving_average=latest_ma,
                ))
    total = len(codes)
    status = "checked" if checked == total else "partial" if latest_checked or volume_checked else "unavailable"
    coverage = _coverage(
        "daily_prices", status, checked=checked, requested=total,
        reason=None if status == "checked" else "incomplete_completed_bars",
    )
    return events, {
        **coverage, "as_of_session": as_of, "latest_close_checked_count": latest_checked,
        "close_checked_count": close_checked, "volume_checked_count": volume_checked,
        "reason_counts": dict(reason_counts), "refresh_pending": result.refresh_pending,
    }


def refresh_home_daily_coverage(db_manager: DatabaseManager, watchlist: Iterable[str], *, now: datetime) -> bool:
    """Archive OHLCV for tracked symbols independently of local close/volume evidence."""
    from src.services.home_daily_backfill import home_daily_sessions, schedule_home_daily_backfill

    market_now = get_market_now("us", current_time=now)
    try:
        holdings = _read_holdings(db_manager, account_id=None, as_of=market_now.date())
    except Exception as exc:
        _source_error("holdings", exc)
        holdings = {}
    codes = _Universe(holdings, {code for raw in watchlist if (code := _us_code(raw))}).codes
    return bool(codes) and schedule_home_daily_backfill(db_manager, codes, home_daily_sessions(market_now), now=market_now)


def _earnings_event(universe: _Universe, row: dict) -> dict[str, Any]:
    code, report_date = row["symbol"], date.fromisoformat(row["report_date"])
    end_date = date.fromisoformat(row["report_date_end"]) if row["report_date_end"] else None
    return _event(
        universe, code, kind="earnings", event_id=f"earnings:{code}:{report_date}",
        event_date=report_date, date_end=end_date, source=row["source"],
        name=row.get("name"), time_of_day=row.get("time_of_day", "unknown"),
        date_certainty=row.get("date_certainty", "estimated"), source_url=row.get("source_url"),
        stale=bool(row.get("stale")),
    )


def _earnings_coverage(counts: dict[str, int], requested: int, *, pending: bool) -> dict[str, Any]:
    verified = counts.get("confirmed_date", 0) + counts.get("confirmed_no_event", 0)
    accounted = verified + counts.get("not_applicable", 0)
    reason = "public_pending" if pending else next((reason for key, reason in (
        ("stale", "cached_earnings_stale"),
        ("provider_unavailable", "provider_unavailable"), ("unverified", "earnings_unverified"),
        ("estimated_date", "unverified_earnings_date"),
    ) if counts.get(key)), None)
    status = "checked" if accounted == requested else (
        "partial" if accounted or counts.get("estimated_date") or counts.get("stale") else "unavailable"
    )
    return {
        **_coverage("earnings", status, checked=verified, requested=requested, reason=reason),
        "reason_counts": counts, "refresh_pending": pending,
    }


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
    tracked_calendar = ()
    if codes:
        daily_events = partial(_daily_events, allow_backfill=now is None)
        for source, build in (("signals", _signal_events), ("daily_prices", daily_events)):
            try:
                items, coverage = build(db_manager, universe, market_now)
                attention.extend(items)
            except Exception as exc:
                coverage = _source_error(source, exc, requested=len(codes))
            attention_coverage.append(coverage)
        try:
            near_end = today + _EARNINGS_NEARBY
            evidence = get_tracked_us_earnings(universe.codes, config=config, now=market_now, end=max(friday, near_end))
            tracked_calendar = evidence.events
            earnings, counts = summarize_tracked_earnings(evidence, codes, start=today, end=near_end)
            attention_coverage.append(_earnings_coverage(counts, len(codes), pending=bool(codes & evidence.pending)))
            attention.extend(_earnings_event(universe, row) for row in earnings)
            if holdings:
                earnings, counts = summarize_tracked_earnings(evidence, set(holdings), start=max(today, monday), end=friday)
                weekly_coverage.append(_earnings_coverage(
                    counts, len(holdings), pending=bool(holdings.keys() & evidence.pending),
                ))
                week.extend(_earnings_event(universe, row) for row in earnings)
        except Exception as exc:
            attention_coverage.append(_source_error("earnings", exc, requested=len(codes)))
            if holdings:
                weekly_coverage.append(_coverage("earnings", "unavailable", requested=len(holdings), reason="source_error"))

    key_dates, release_details = build_home_key_dates(
        config=config, now=market_now, holdings=holdings, watchlist=watchlist,
        tracked_calendar=tracked_calendar, cache_only=now is not None,
    )
    for item in [*week, *attention]:
        if item["kind"] == "earnings" and item["stock_code"] in holdings:
            item["details"].update(release_details.get((item["stock_code"], item["date"]), {
                "result_status": "awaiting_release" if item["date"] <= today else "scheduled",
                "impact_topics": ["issuer_earnings"],
            }))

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
        "key_dates": key_dates,
        "checked_at": market_now.astimezone(timezone.utc),
        "market_state": market_state,
        "next_refresh_at": next_refresh,
    }
