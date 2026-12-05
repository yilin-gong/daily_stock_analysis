"""Risk of sequential simulated report outcomes within one evaluation window."""

from datetime import date
from math import expm1, isfinite, log1p
from statistics import mean, stdev
from typing import Iterable, Optional


def summarize_sample_risk(samples: Iterable[tuple[date, int, Optional[float]]]) -> dict:
    ordered = sorted(
        (day, history_id, value)
        for day, history_id, value in samples
        if isinstance(day, date) and isinstance(history_id, int)
        and isinstance(value, (float, int)) and not isinstance(value, bool)
        and isfinite(value) and value >= -100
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
