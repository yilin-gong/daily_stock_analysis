"""Compare saved U.S. screening cohorts and measure their forward returns."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from statistics import mean
from typing import Any

from data_provider.us_index_mapping import is_us_stock_code
from src.core import trading_calendar
from src.services.screening_scorecard_prices import SCORECARD_DAILY_BAR_DELAY, get_scorecard_prices
from src.storage import DatabaseManager

_BENCHMARK = "SPY"
_HORIZONS = (1, 5, 10)
_MAX_COHORT = 100  # ScreeningScreenRequest.max_results
_COMPARISON_CONFIG_KEYS = (
    "requested_max_results",
    "strategy_version",
    "strategy_category",
    "effective_factor_weights",
    "ranking_mode",
    "risk_enabled",
    "portfolio_diversity_enabled",
    "selection_variant_enabled",
)


@dataclass(frozen=True)
class _Candidate:
    code: str
    name: str
    rank: int
    factors: dict[str, float]


def get_screening_run_scorecard(
    run_id: str,
    *,
    db_manager: DatabaseManager,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Read an exact saved run and start a bounded refill only for due price windows."""
    row = db_manager.get_screening_run(run_id)
    if row is None:
        return None

    run_created_at = _utc_instant(row["created_at"])
    result = row["result"]
    current = _read_cohort(row) if row["market"] == "us" else None
    reason = None
    if row["market"] != "us":
        reason = "unsupported_market"
    elif current is None:
        reason = "invalid_frozen_cohort"
    comparison = _comparison_result(current_count=row["candidate_count"], reason=reason)
    performance = _performance_result(reason=reason)
    if current is not None:
        comparison = _compare_prior_cohorts(row, current, db_manager)
        completed_at = _utc_instant(result.get("screening_completed_at", row["created_at"]))
        cutoff = max(run_created_at, completed_at) if run_created_at and completed_at else None
        performance = _build_performance(current, cutoff, now or datetime.now(timezone.utc), db_manager)
    return {
        "run_id": row["run_id"],
        "market": row["market"],
        "strategy": row["strategy"],
        "run_created_at": run_created_at,
        "status": "unavailable" if reason else "ready",
        "reason": reason,
        "candidate_count": row["candidate_count"],
        "comparison": comparison,
        "performance": performance,
    }


def _utc_instant(value: Any) -> datetime | None:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    # ScreeningRun.created_at uses utc_naive_now() for legacy SQLite rows.
    return instant.astimezone(timezone.utc) if instant.tzinfo else instant.replace(tzinfo=timezone.utc)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _read_cohort(row: dict[str, Any]) -> list[_Candidate] | None:
    frozen = row["result"].get("candidates")
    if not isinstance(frozen, list) or len(frozen) != row["candidate_count"] or len(frozen) > _MAX_COHORT:
        return None
    cohort = []
    symbols: set[str] = set()
    for rank, item in enumerate(frozen, start=1):
        if not isinstance(item, dict) or not isinstance(item.get("code"), str):
            return None
        code = item["code"].strip().upper().removesuffix(".US").replace("-", ".")
        if not is_us_stock_code(code) or code in symbols:
            return None
        symbols.add(code)
        # The saved list order is the actual order after all ranking and selection steps.
        factors = item.get("factor_scores")
        cohort.append(_Candidate(
            code=code,
            name=str(item.get("name") or code),
            rank=rank,
            factors={
                key: score for key, value in factors.items()
                if (score := _number(value)) is not None
            } if isinstance(factors, dict) else {},
        ))
    return cohort


def _comparison_result(*, current_count: int, reason: str | None) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "reason": reason,
        "previous_run_id": None,
        "previous_run_created_at": None,
        "current_count": current_count,
        "previous_count": None,
        "selection_variant_enabled": None,
        "changes": [],
    }


def _comparison_scope(
    current: dict[str, Any], previous: dict[str, Any],
) -> tuple[bool, str | None]:
    """Assess whether saved ranking lists share evidence for a comparable scope."""
    left, right = current["result"], previous["result"]
    # Unequal known data/config dimensions are direct evidence of incomparable scopes.
    dimensions = [(current["snapshot_source"], previous["snapshot_source"])]
    dimensions.extend((left.get(key), right.get(key)) for key in _COMPARISON_CONFIG_KEYS)
    dimensions.extend(
        (left.get(key), right.get(key))
        for key in ("snapshot_universe_count", "snapshot_universe_fingerprint", "snapshot_coverage_fingerprint")
    )
    dimensions.append((current["snapshot_count"], previous["snapshot_count"]))
    if any(a not in (None, "", {}) and b not in (None, "", {}) and a != b for a, b in dimensions):
        return False, None

    config_known = all(
        left.get(key) not in (None, "", {}) and right.get(key) not in (None, "", {})
        for key in ("requested_max_results", "strategy_version", "effective_factor_weights", "ranking_mode")
    )
    variant_known = all(isinstance(result.get("selection_variant_enabled"), bool) for result in (left, right))
    coverage_known = all(
        isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)
        for value in (
            left.get("snapshot_universe_fingerprint"), right.get("snapshot_universe_fingerprint"),
            left.get("snapshot_coverage_fingerprint"), right.get("snapshot_coverage_fingerprint"),
        )
    )
    if not (config_known and variant_known and coverage_known and current["snapshot_source"] == previous["snapshot_source"]
            and current["snapshot_source"]):
        scope_hinted = bool(current["snapshot_source"] and previous["snapshot_source"]) and all(
            isinstance(row["snapshot_count"], int) for row in (current, previous)
        )
        return scope_hinted, "coverage_not_verified" if scope_hinted else None
    if left["snapshot_universe_fingerprint"] != left["snapshot_coverage_fingerprint"]:
        return True, "matched_partial_coverage"
    return True, None


def _compare_prior_cohorts(
    current_row: dict[str, Any], current: list[_Candidate], db_manager: DatabaseManager,
) -> dict[str, Any]:
    previous_rows = db_manager.get_prior_screening_runs(current_row["run_id"], limit=20)
    comparison = _comparison_result(
        current_count=len(current),
        reason="no_comparable_run" if previous_rows else "no_previous_run",
    )
    best = None
    for previous_row in previous_rows:
        comparable, reason = _comparison_scope(current_row, previous_row)
        if not comparable:
            continue
        previous = _read_cohort(previous_row)
        if previous is None:
            continue
        if best is None or reason != "coverage_not_verified":
            best = previous_row, previous, reason
        if reason != "coverage_not_verified":
            break
    if best is None:
        return comparison

    previous_row, previous, reason = best
    proved_scope = reason != "coverage_not_verified"
    variant = current_row["result"].get("selection_variant_enabled")
    prior_variant = previous_row["result"].get("selection_variant_enabled")
    return {
        "status": "ready" if proved_scope else "partial",
        "reason": reason,
        "previous_run_id": previous_row["run_id"],
        "previous_run_created_at": _utc_instant(previous_row["created_at"]),
        "current_count": len(current),
        "previous_count": len(previous),
        "selection_variant_enabled": variant if isinstance(variant, bool) and variant is prior_variant else None,
        "changes": _cohort_changes(current, previous, proved_scope=proved_scope),
    }


def _cohort_changes(
    current: list[_Candidate], previous: list[_Candidate], *, proved_scope: bool,
) -> list[dict[str, Any]]:
    current_by_code = {item.code: item for item in current}
    previous_by_code = {item.code: item for item in previous}
    changes = []
    for code in dict.fromkeys([*current_by_code, *previous_by_code]):
        item, prior = current_by_code.get(code), previous_by_code.get(code)
        factors = []
        if item is not None and prior is not None and proved_scope:
            for key in sorted(item.factors.keys() & prior.factors.keys()):
                current_score, previous_score = item.factors[key], prior.factors[key]
                change = _number(current_score - previous_score)
                if change:
                    factors.append({
                        "key": key,
                        "value": current_score,
                        "previous_value": previous_score,
                        "change": change,
                    })
        changes.append({
            "code": code,
            "name": (item or prior).name,
            "status": "retained" if item and prior else "entered" if item else "exited",
            "rank": item.rank if item else None,
            "previous_rank": prior.rank if prior else None,
            "rank_change": prior.rank - item.rank if item and prior else None,
            "factor_changes": factors,
        })
    return changes


def _performance_result(*, reason: str | None = None) -> dict[str, Any]:
    return {
        "baseline_date": None,
        "baseline": "next_session_open",
        "price_basis": "split_dividend_adjusted",
        "benchmark": _BENCHMARK,
        "refresh_pending": False,
        "can_retry": False,
        "reason": reason,
        "windows": [],
    }


def _window(horizon: int, total: int) -> dict[str, Any]:
    return {
        "horizon_days": horizon,
        "target_date": None,
        "status": "unavailable",
        "reason": None,
        "total_count": total,
        "due_count": 0,
        "priced_count": 0,
        "missing_price_count": 0,
        "coverage_pct": None,
        "equal_weight_return_pct": None,
        "benchmark_return_pct": None,
        "excess_return_pct": None,
    }


def _forward_sessions(cutoff: datetime) -> tuple[date, ...]:
    local_date = trading_calendar.get_market_now("us", current_time=cutoff).date()
    sessions = trading_calendar.get_trading_dates("us", local_date, local_date + timedelta(days=32))
    if sessions is None or len(sessions) < max(_HORIZONS):
        return ()
    first_open = trading_calendar.get_trading_session_open("us", sessions[0].date())
    if first_open is None:
        return ()
    offset = int(first_open <= cutoff)
    if len(sessions) < offset + max(_HORIZONS):
        return ()
    return tuple(session.date() for session in sessions[offset:offset + max(_HORIZONS)])


def _return_pct(bars: dict, baseline_date: date, target_date: date) -> float | None:
    baseline_bar, target_bar = bars.get(baseline_date), bars.get(target_date)
    opened = _number(baseline_bar.open) if baseline_bar else None
    closed = _number(target_bar.close) if target_bar else None
    if not opened or opened <= 0 or not closed or closed <= 0:
        return None
    if getattr(baseline_bar, "source", None) != getattr(target_bar, "source", None):
        return None
    return _number((closed / opened - 1) * 100)


def _build_performance(
    cohort: list[_Candidate], cutoff: datetime | None, now: datetime, db_manager: DatabaseManager,
) -> dict[str, Any]:
    if not cohort:
        return _performance_result(reason="empty_cohort")
    performance = _performance_result()
    windows = [_window(horizon, len(cohort)) for horizon in _HORIZONS]
    performance["windows"] = windows
    sessions = ()
    if cutoff is None or cutoff > now:
        performance["reason"] = "invalid_run_time"
    else:
        sessions = _forward_sessions(cutoff)
        if not sessions:
            performance["reason"] = "calendar_unavailable"
    if not sessions:
        for window in windows:
            window["reason"] = performance["reason"]
        return performance

    baseline_date = sessions[0]
    performance["baseline_date"] = baseline_date
    due = []
    for window in windows:
        target = sessions[window["horizon_days"] - 1]
        window["target_date"] = target
        close_at = trading_calendar.get_trading_session_close("us", target)
        if close_at is None:
            window["reason"] = "calendar_unavailable"
        elif close_at > now:
            window.update(status="waiting_for_trading_days", reason="awaiting_session_close")
        elif close_at + SCORECARD_DAILY_BAR_DELAY > now:
            window.update(status="waiting_for_trading_days", reason="awaiting_daily_bars", due_count=len(cohort))
        else:
            due.append(window)
    if not due:
        return performance

    symbols = [candidate.code for candidate in cohort]
    priced = get_scorecard_prices(db_manager, symbols, sessions=sessions[:due[-1]["horizon_days"]])
    performance["refresh_pending"] = priced.refresh_pending
    for window in due:
        _fill_due_window(window, symbols, priced.prior_bars.get(window["target_date"], priced.bars), baseline_date)
    performance["can_retry"] = any(window["status"] in ("partial", "missing_prices") for window in due)
    return performance


def _fill_due_window(window: dict[str, Any], symbols: list[str], prices: dict, baseline_date: date) -> None:
    target = window["target_date"]
    returns = [
        value for symbol in symbols
        if (value := _return_pct(prices.get(symbol, {}), baseline_date, target)) is not None
    ]
    priced_count = len(returns)
    missing_count = len(symbols) - priced_count
    benchmark = _return_pct(prices.get(_BENCHMARK, {}), baseline_date, target)
    equal_weight = mean(returns) if not missing_count else None
    reason = None
    if missing_count and benchmark is None:
        reason = "missing_candidate_and_benchmark_prices"
    elif missing_count:
        reason = "missing_candidate_prices"
    elif benchmark is None:
        reason = "missing_benchmark_prices"
    window.update(
        status="completed" if reason is None else "partial" if priced_count else "missing_prices",
        reason=reason,
        due_count=len(symbols),
        priced_count=priced_count,
        missing_price_count=missing_count,
        coverage_pct=100.0 * priced_count / len(symbols),
        equal_weight_return_pct=equal_weight,
        benchmark_return_pct=benchmark,
        excess_return_pct=equal_weight - benchmark if equal_weight is not None and benchmark is not None else None,
    )
