from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from src.core.backtest_engine import BacktestEngine
from src.core.backtest_sample_risk import summarize_active_long_cohorts, summarize_sample_risk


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


def test_active_long_cohorts_keep_first_report_per_symbol_date_and_exclude_incomplete_pairs():
    first = date(2026, 11, 25)
    second = date(2026, 11, 27)
    third = date(2026, 12, 1)

    def row(history_id, symbol, day, simulated, hold, **kwargs):
        data = dict(analysis_history_id=history_id, code=symbol, analysis_date=day, eval_status="completed",
                    position_recommendation="long", direction_expected="up", operation_advice="买入",
                    simulated_return_pct=simulated, stock_return_pct=hold,
                    hit_stop_loss=None, hit_take_profit=None)
        return SimpleNamespace(**(data | kwargs))

    rows = [
        row(1, "AAPL", first, 10, 20),
        row(2, "AAPL.US", first, 90, 95),
        row(3, "NVDA", first, -4, -8),
        row(4, "TSLA", first, 80, 100, direction_expected="not_down", operation_advice="持有"),
        row(5, "GOOG", first, 0, 100, position_recommendation="cash", direction_expected="flat"),
        row(6, "NVDA", second, -10, -5),
        row(7, "NVDA", third, None, None, eval_status="insufficient_data", direction_expected=None,
            position_recommendation=None),
        row(8, "NVDA", third, 20, 30),
        row(9, "AAPL", third, 30, 30),
    ]
    report = BacktestEngine.compute_active_long_cohort(reversed(rows))
    assert report["cohort_count"] == 2 and report["member_count"] == 3
    assert report["skipped_cohort_count"] == 1
    assert report["strategy_return_pct"] == -7.3 and report["hold_return_pct"] == 0.7
    assert report["max_drawdown_pct"] == 10 and report["sharpe_per_cohort"] == pytest.approx(-0.3807)
    assert report["points"] == [
        dict(analysis_date="2026-11-25", member_count=2, strategy_return_pct=3, hold_return_pct=6,
             strategy_index=103, hold_index=106),
        dict(analysis_date="2026-11-27", member_count=1, strategy_return_pct=-10, hold_return_pct=-5,
             strategy_index=92.7, hold_index=100.7),
    ]


def test_cohort_history_keeps_totals_and_boundary_dates_when_chart_is_sampled():
    start = date(2024, 1, 1)
    samples = [(start + timedelta(days=offset), offset + 1, "NVDA", 0.2, 0) for offset in range(240)]
    cohort = summarize_active_long_cohorts(reversed(samples))
    assert cohort["cohort_count"] == cohort["member_count"] == 240
    assert len(cohort["points"]) <= 120
    assert cohort["points"][0]["analysis_date"] == start.isoformat()
    assert cohort["points"][-1]["analysis_date"] == samples[-1][0].isoformat()
    assert cohort["strategy_return_pct"] == pytest.approx(((1.002 ** 240) - 1) * 100, abs=1e-4)
    assert cohort["hold_return_pct"] == 0 and cohort["sharpe_per_cohort"] is None


def test_explicit_shanghai_and_shenzhen_symbols_with_same_digits_stay_separate():
    rows = [SimpleNamespace(analysis_history_id=history_id, analysis_date=date(2026, 11, 27), code=code,
                            position_recommendation="long", operation_advice=None, direction_expected="up",
                            eval_status="completed", simulated_return_pct=value, stock_return_pct=value,
                            hit_stop_loss=None, hit_take_profit=None)
            for history_id, code, value in [(1, "000001.SH", 20), (2, "000001.SZ", -10), (3, "000001", 90)]]
    cohort = BacktestEngine.compute_active_long_cohort(rows)
    assert cohort["member_count"] == 2
    assert cohort["strategy_return_pct"] == 5
