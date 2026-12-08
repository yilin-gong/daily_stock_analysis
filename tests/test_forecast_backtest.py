import json
from datetime import date, datetime

import pytest
from sqlalchemy import func, select

from api.v1.endpoints import backtest
from src.services import forecast_backtest
from src.services.forecast_backtest import evaluate_forecast_performance
from src.storage import AnalysisHistory, BacktestResult, DatabaseManager, StockDaily


@pytest.fixture
def db():
    database = DatabaseManager(db_url="sqlite:///:memory:")
    try:
        yield database
    finally:
        DatabaseManager.reset_instance()


def _local(time):
    return datetime.fromisoformat(time).astimezone().replace(tzinfo=None)


def _report(code, time, direction, *, source="model", market="us", observed=True, response=None):
    return AnalysisHistory(
        code=code, report_type="full", created_at=_local(time), trend_prediction=direction,
        raw_result=json.dumps({"trend_prediction_source": source, "trend_prediction": direction,
                               "trend_prediction_observed": observed, "response_model": response}),
        context_snapshot=json.dumps({"market_phase_summary": {"market": market,
                                                               "effective_daily_bar_date": "2026-12-03"}}),
    )


def test_read_only_evaluation_uses_publication_time_and_one_forecast_per_stock(db):
    with db.get_session() as session:
        session.add_all([
            _report("AAPL", "2026-12-04T14:00:00-05:00", "看空", observed=None, response="model-fixture"),
            _report("AAPL.US", "2026-12-04T15:00:00-05:00", "看多"),
            _report("MSFT", "2026-12-04T15:00:00-05:00", "震荡", source="technical"),
            _report("NVDA", "2026-12-04T15:00:00-05:00", "看多 / 看空"),
            _report("TSLA", "2026-12-04T15:00:00-05:00", "看空", source=None),
            _report("META", "2026-12-04T15:00:00-05:00", "看空", observed=None),
            _report("IBM", "2026-12-04T15:00:00-05:00", "看多"),
            _report("GOOG", "2026-12-07T15:00:00-05:00", "看多"),
            _report("600519", "2026-12-04T15:00:00-05:00", "看多", market="cn"),
            StockDaily(code="AAPL", date=date(2026, 12, 4), open=99, close=100, data_source="YfinanceFetcher",
                       updated_at=_local("2026-12-07T16:05:00-05:00")),
            StockDaily(code="AAPL", date=date(2026, 12, 7), open=120, close=110, data_source="YfinanceFetcher",
                       updated_at=_local("2026-12-07T16:05:00-05:00")),
        ])
        session.commit()

    result = evaluate_forecast_performance(
        db, horizon_days=1, lookback_days=10, neutral_band_pct=2,
        as_of=datetime.fromisoformat("2026-12-08T15:50:00-05:00"),
    )

    # The previous close to next close gained 10%. Only the post-publication
    # open to close is eligible. It lost 8.33% and confirms the bearish call.
    assert result["sample_count"] == result["correct_count"] == result["session_count"] == 1
    assert result["accuracy_pct"] == 100
    assert result["baseline_accuracy_pct"] == {"up": 0, "down": 100, "flat": 0}
    assert result["sessions"] == [{"entry_date": date(2026, 12, 7), "samples": 1, "correct": 1}]
    assert result["coverage"] == {"us_reports": 8, "origin_not_verified": 3, "direction_not_recognized": 1,
                                  "duplicate_reports": 1, "price_window_unavailable": 1, "awaiting_close": 1}
    with db.get_session() as session:
        assert session.scalar(select(func.count()).select_from(BacktestResult)) == 0


def test_empty_forecast_performance_has_no_fabricated_rate(db):
    result = backtest.get_forecast_performance(horizon_days=1, lookback_days=60, db_manager=db)

    assert result.sample_count == result.correct_count == result.session_count == 0
    assert result.accuracy_pct is None
    assert result.baseline_accuracy_pct == {"up": None, "down": None, "flat": None}


def test_excludes_cutoff_cohort_when_first_report_may_be_missing(db, monkeypatch):
    with db.get_session() as session:
        session.add_all([
            _report("AAPL", "2026-12-04T12:00:00-05:00", "看空"),
            _report("AAPL", "2026-12-04T13:00:00-05:00", "看多"),
            _report("MSFT", "2026-12-04T14:00:00-05:00", "看空"),
        ])
        session.commit()

    monkeypatch.setattr(forecast_backtest, "_ARCHIVE_LIMIT", 2)
    result = evaluate_forecast_performance(
        db, horizon_days=1, lookback_days=10, neutral_band_pct=2,
        as_of=datetime.fromisoformat("2026-12-08T15:50:00-05:00"),
    )

    assert result["sample_truncated"] is True
    assert result["coverage"] == {"us_reports": 2, "truncated_boundary": 2}
    assert result["sample_count"] == 0
