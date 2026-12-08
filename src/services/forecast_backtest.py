"""Score archived U.S. model forecasts using only post-publication trading windows."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from math import isclose, isfinite

from sqlalchemy import select

from src.core.trading_calendar import get_trading_session_close
from src.report_language import canonical_trend_prediction
from src.repositories.stock_repo import StockRepository
from src.services.stock_code_utils import resolve_daily_stock_identity
from src.services.us_forecast_window import forecast_window, forecast_window_return
from src.storage import AnalysisHistory, DatabaseManager
from src.utils.data_processing import normalize_model_used, parse_json_field


_ARCHIVE_LIMIT = 5000
_DIRECTIONS = {"bullish": "up", "strong_bullish": "up", "bearish": "down", "strong_bearish": "down", "sideways": "flat"}


def _mapping(value):
    value = parse_json_field(value)
    return value if isinstance(value, dict) else {}


def _observed_model_direction(raw):
    if raw.get("trend_prediction_source") != "model" or raw.get("success") is False:
        return False
    observed = raw.get("trend_prediction_observed")
    if observed is not None:
        return observed is True
    # The first provenance format could mistake a synthesized agent direction
    # for model output. Direct reports also recorded their actual response model.
    response = raw.get("response_model")
    return isinstance(response, str) and normalize_model_used(response) not in (None, "-", "--", "—")


def _rate(matches, samples):
    return round(100 * matches / samples, 2) if samples else None


def evaluate_forecast_performance(
    db: DatabaseManager, *, horizon_days: int, lookback_days: int, neutral_band_pct: float,
    as_of: datetime | None = None,
) -> dict:
    """Use the earliest verified report per symbol and entry session, then score the outcome."""
    as_of = as_of or datetime.now(timezone.utc)
    if as_of.utcoffset() is None or not isfinite(neutral_band_pct) or neutral_band_pct < 0:
        raise ValueError("Forecast evaluation needs an aware cutoff and a finite neutral band")
    if not 1 <= horizon_days <= 120 or not 1 <= lookback_days <= 365:
        raise ValueError("Forecast evaluation period is out of range")

    first = (as_of - timedelta(days=lookback_days)).astimezone().replace(tzinfo=None)
    last = as_of.astimezone().replace(tzinfo=None)
    history = AnalysisHistory
    statement = (
        select(history.code, history.created_at, history.trend_prediction, history.raw_result, history.context_snapshot)
        .where(history.created_at.between(first, last), history.code != "MARKET")
        .order_by(history.created_at.desc(), history.id.desc())
        .limit(_ARCHIVE_LIMIT + 1)
    )
    with db.get_session() as session:
        rows = session.execute(statement).all()

    truncated = len(rows) > _ARCHIVE_LIMIT
    cut_window = forecast_window(rows[_ARCHIVE_LIMIT].created_at.astimezone(timezone.utc), 1) if truncated else None
    coverage = Counter()
    repo = StockRepository(db)
    used = set()
    cohorts = defaultdict(Counter)
    observed = Counter()
    symbols = set()
    for row in reversed(rows[:_ARCHIVE_LIMIT]):
        phase = _mapping(row.context_snapshot).get("market_phase_summary")
        market = phase.get("market") if isinstance(phase, dict) else None
        identity = resolve_daily_stock_identity(row.code, market_hint=market)
        if identity is None or identity.market != "us" or market not in (None, "us"):
            continue
        coverage["us_reports"] += 1
        raw = _mapping(row.raw_result)
        if not _observed_model_direction(raw):
            coverage["origin_not_verified"] += 1
            continue
        direction = _DIRECTIONS.get(canonical_trend_prediction(raw.get("trend_prediction", row.trend_prediction)))
        if not direction:
            coverage["direction_not_recognized"] += 1
            continue
        sessions = forecast_window(row.created_at.astimezone(timezone.utc), horizon_days)
        if not sessions or (close := get_trading_session_close("us", sessions[-1])) is None:
            coverage["calendar_unavailable"] += 1
            continue
        if truncated and (not cut_window or sessions[0] <= cut_window[0]):
            coverage["truncated_boundary"] += 1
            continue
        symbol = identity.normalized_code.replace("-", ".")
        key = (symbol, sessions[0])
        if key in used:
            coverage["duplicate_reports"] += 1
            continue
        used.add(key)
        if close > as_of:
            coverage["awaiting_close"] += 1
            continue
        change = forecast_window_return(repo, identity.code_candidates, sessions, as_of)
        if change is None:
            coverage["price_window_unavailable"] += 1
            continue
        absolute_change = abs(change)
        flat = absolute_change < neutral_band_pct or isclose(absolute_change, neutral_band_pct, abs_tol=1e-10)
        actual = "flat" if flat else "up" if change > 0 else "down"
        symbols.add(symbol)
        observed[actual] += 1
        cohort = cohorts[sessions[0]]
        cohort["samples"] += 1
        cohort["correct"] += direction == actual

    total = sum(observed.values())
    correct = sum(row["correct"] for row in cohorts.values())
    return {
        "horizon_days": horizon_days, "lookback_days": lookback_days, "neutral_band_pct": neutral_band_pct,
        "as_of": as_of, "sample_count": total, "correct_count": correct, "accuracy_pct": _rate(correct, total),
        "stock_count": len(symbols), "session_count": len(cohorts), "sample_truncated": truncated,
        "coverage": dict(coverage),
        "baseline_accuracy_pct": {direction: _rate(observed[direction], total) for direction in ("up", "down", "flat")},
        "sessions": [{"entry_date": day, "samples": row["samples"], "correct": row["correct"]}
                     for day, row in sorted(cohorts.items())],
    }
