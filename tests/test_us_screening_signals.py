"""Contracts for scoring and the completed-session screening data."""

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from railway.screening_us_snapshot import _lookback_sessions, _quoted_row
from src.services.screening.filter import apply_hard_filters
from src.services.screening.scorer import compute_screen_scores
from src.services.screening.snapshot_signals import signal_coverage
from src.services.screening.strategy import load_strategy


RAILWAY = Path(__file__).resolve().parents[1] / "railway"


def test_signals_use_complete_exchange_windows_and_verify_volume_share_basis():
    session = date(2026, 12, 7)
    sessions = _lookback_sessions(session)
    assert len(sessions) == 252
    closes = [100.0 + index for index in range(252)]
    bars = pd.DataFrame({
        "Close": closes,
        "High": [value + 2 for value in closes],
        "Volume": [1e6] * 251 + [2e6],
        "Stock Splits": 0,
    }, index=pd.DatetimeIndex(sessions))
    bars.loc["2026-12-08"] = [1000, 1000, 1000, 0]
    row = _quoted_row(bars, "ABC", session, sessions[-2], sessions)
    assert row is not None
    assert row["momentum_6_1_pct"] == pytest.approx((330 / 225 - 1) * 100)
    assert row["distance_52w_high_pct"] == pytest.approx((351 / 353 - 1) * 100)
    assert row["breakout_prior_20d_pct"] == pytest.approx((351 / 352 - 1) * 100)
    assert row["prior_20d_volume_ratio"] == pytest.approx(2)
    assert row["volatility_63d_pct"] > 0

    bars.loc[str(sessions[-3]), "Stock Splits"] = 2
    bars = bars.drop(pd.Timestamp(sessions[0]))
    row = _quoted_row(bars, "ABC", session, sessions[-2], sessions)
    assert row is not None
    assert row["distance_52w_high_pct"] is None
    assert row["prior_20d_volume_ratio"] is None
    assert row["momentum_6_1_pct"] > 0
    assert "prior_20d_volume_ratio" not in row["daily_observation"]["signals"]


@pytest.mark.parametrize("strategy,column,values", [
    ("us_momentum_6_1", "momentum_6_1_pct", [30, 3, -1]),
    ("us_near_52w_high", "distance_52w_high_pct", [-2, -9, -11]),
    ("us_volume_breakout_20d", "breakout_prior_20d_pct", [4, 1, 0]),
    ("us_low_volatility_63d", "volatility_63d_pct", [10, 20, 36]),
])
def test_us_rules_rank_eligible_candidates_and_distinguish_missing_coverage(strategy, column, values):
    config = load_strategy(RAILWAY / f"{strategy}.yaml").screening
    frame = pd.DataFrame({
        "code": ["AAA", "BBB", "CCC", "NEW", "NOLIQ"],
        "price": [50, 50, 50, 50, 50],
        "amount": [1e8, 1e8, 1e8, 1e8, 1e6],
        "prior_20d_volume_ratio": [2] * 5,
        column: [*values, None, values[0]],
    })
    count, fingerprint = signal_coverage(frame, config.hard_filters)
    assert count == 4
    assert signal_coverage(frame.drop(index=3), config.hard_filters) == (4, fingerprint)
    missing_history = frame.copy()
    missing_history.loc[0, column] = float("inf")
    assert signal_coverage(missing_history, config.hard_filters)[0] == 3
    filtered = apply_hard_filters(frame, config.hard_filters)
    ranked = compute_screen_scores(filtered, config).sort_values("screen_score", ascending=False)
    assert ranked["code"].tolist() == ["AAA", "BBB"]
    assert ranked["screen_score"].tolist() == [100.0, 50.0]
