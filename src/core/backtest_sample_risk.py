"""Risk of sequential simulated report outcomes within one evaluation window."""

from datetime import date
from math import exp, expm1, isfinite, log, log1p
from statistics import mean, stdev
from sys import float_info
from typing import Iterable, Optional


_MAX_CURVE_POINTS = 120
_MAX_INDEX_LOG = log(float_info.max / 100)


def _valid_return(value: Optional[float]) -> bool:
    return isinstance(value, (float, int)) and not isinstance(value, bool) and isfinite(value) and value >= -100


def summarize_sample_risk(samples: Iterable[tuple[date, int, Optional[float]]]) -> dict:
    ordered = sorted(
        (day, history_id, value)
        for day, history_id, value in samples
        if isinstance(day, date) and isinstance(history_id, int)
        and _valid_return(value)
    )
    returns = [value for _, _, value in ordered]
    # Track distance from the running peak in log space, even for long histories.
    log_from_peak = worst_log_drop = 0.0
    for value in returns:
        if value == -100:
            worst_log_drop = float("-inf")
            break
        log_from_peak = min(0.0, log_from_peak + log1p(value / 100))
        worst_log_drop = min(worst_log_drop, log_from_peak)
    volatility = stdev(returns) if len(returns) >= 2 else None
    return {
        "sample_count": len(returns),
        "max_drawdown_pct": round(abs(100 * expm1(worst_log_drop)), 4) if returns else None,
        "sharpe_per_sample": round(mean(returns) / volatility, 4) if volatility else None,
    }


def summarize_active_long_cohorts(
    samples: Iterable[tuple[date, int, str, Optional[float], Optional[float]]],
) -> dict:
    """Compare paired, completed returns for one equal-weight observation per analysis date."""
    daily: dict[date, dict[str, tuple[int, Optional[float], Optional[float]]]] = {}
    for day, history_id, symbol, simulated, hold in samples:
        members = daily.setdefault(day, {})
        recorded = members.get(symbol)
        # Prefer the first saved active recommendation before considering whether its returns exist.
        if recorded is None or history_id < recorded[0]:
            members[symbol] = (history_id, simulated, hold)

    points = []
    returns = []
    member_count = skipped_count = 0
    strategy_log = hold_log = 0.0
    for day, unique_members in sorted(daily.items()):
        members = list(unique_members.values())
        if any(not (_valid_return(simulated) and _valid_return(hold)) for _, simulated, hold in members):
            skipped_count += 1
            continue
        strategy_return = mean(simulated for _, simulated, _ in members)
        hold_return = mean(hold for _, _, hold in members)
        strategy_log = _compound_log(strategy_log, strategy_return)
        hold_log = _compound_log(hold_log, hold_return)
        count = len(members)
        member_count += count
        returns.append((day, 0, strategy_return))
        points.append({
            "analysis_date": day.isoformat(),
            "member_count": count,
            "strategy_return_pct": round(strategy_return, 4),
            "hold_return_pct": round(hold_return, 4),
            "strategy_index": _scale_index(strategy_log),
            "hold_index": _scale_index(hold_log),
        })

    risk = summarize_sample_risk(returns)
    plotted = points
    if len(points) > _MAX_CURVE_POINTS:
        last = len(points) - 1
        plotted = [points[position * last // (_MAX_CURVE_POINTS - 1)] for position in range(_MAX_CURVE_POINTS)]
    return {
        "status": "available" if points else "empty",
        "cohort_count": len(points),
        "member_count": member_count,
        "skipped_cohort_count": skipped_count,
        "strategy_return_pct": _scale_index(strategy_log, percent=True) if points else None,
        "hold_return_pct": _scale_index(hold_log, percent=True) if points else None,
        "max_drawdown_pct": risk["max_drawdown_pct"],
        "sharpe_per_cohort": risk["sharpe_per_sample"],
        "points": plotted,
    }


def _compound_log(level: float, value: float) -> float:
    return float("-inf") if value <= -100 else level + log1p(value / 100)


def _scale_index(value: float, *, percent: bool = False) -> Optional[float]:
    if value >= _MAX_INDEX_LOG:
        return None
    return round(100 * (expm1(value) if percent else exp(value)), 4)
