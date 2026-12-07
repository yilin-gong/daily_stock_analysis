from datetime import date

import pytest

from src.core.backtest_sample_risk import summarize_sample_risk


def test_risk_compounds_in_report_order_and_skips_unusable_returns():
    day = date(2026, 12, 4)
    rows = [(day, idx, ret) for idx, ret in enumerate([10, -10, -10, 0, None, float("nan"), float("inf"), -110])]
    risk = summarize_sample_risk(reversed(rows))
    assert risk["sample_count"] == 4
    assert risk["max_drawdown_pct"] == 19
    assert risk["sharpe_per_sample"] == pytest.approx(-0.2611)


def test_total_loss_and_zero_dispersion_are_handled():
    day = date(2026, 12, 4)
    assert summarize_sample_risk([(day, 1, -100), (day, 2, 20)])["max_drawdown_pct"] == 100
    assert summarize_sample_risk([(day, 1, 0), (day, 2, 0)]) == {
        "sample_count": 2, "max_drawdown_pct": 0, "sharpe_per_sample": None,
    }
    assert summarize_sample_risk([])["max_drawdown_pct"] is None
