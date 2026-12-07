import json
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import numpy as np
import pytest
from sqlalchemy import select

from src.services import screening_service
from src.services.backtest_service import BacktestService
from src.services.history_service import HistoryService
from src.services.market_hotspot_service import MarketHotspotService
from src.services.market_structure_service import MarketStructureService
from src.storage import AnalysisHistory, BacktestResult, DatabaseManager, ScreeningRun
from src.utils.data_processing import parse_json_field


def _strict_json(value):
    def reject(constant):
        pytest.fail(f"Found nonfinite JSON literal {constant}")

    return json.loads(value, parse_constant=reject)


@pytest.fixture
def db(tmp_path):
    DatabaseManager.reset_instance()
    manager = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'finite.sqlite'}")
    try:
        yield manager
    finally:
        DatabaseManager.reset_instance()


def test_report_storage_normalizes_nested_prices_and_preserves_frozen_chart_metadata(db):
    chart = {"as_of_session": "2026-11-27", "price_basis": "provider_adjusted", "bars": [["2026-11-27", 100, 103, 99, 102, 0]]}
    source = {"technical_chart_snapshot": chart, "fundamentals": {"missing": (float("nan"), float("inf"), -float("inf")), "change": 0}}
    result = SimpleNamespace(
        code="AAPL", name="Apple", sentiment_score=54, operation_advice="持有",
        trend_prediction="平稳", analysis_summary="fixture", to_dict=lambda: {"change_pct": float("inf"), "score": 0},
    )
    report_id = db.save_analysis_history(result, "strict-financial-json", "detailed", None, context_snapshot=source)
    assert report_id
    with db.get_session() as session:
        report = session.get(AnalysisHistory, report_id)
        assert _strict_json(report.raw_result)["change_pct"] is None
        saved = _strict_json(report.context_snapshot)
        assert saved["technical_chart_snapshot"] == chart
        assert saved["fundamentals"] == {"missing": [None, None, None], "change": 0}
        assert isinstance(source["fundamentals"]["missing"], tuple)
        report.context_snapshot = report.context_snapshot.replace('"change": 0', '"nan": NaN, "overflow": 1e500, "change": 0')
        session.commit()
    detail = HistoryService(db_manager=db).get_history_detail_by_id(report_id)
    assert detail["context_snapshot"]["technical_chart_snapshot"] == chart
    assert detail["context_snapshot"]["fundamentals"]["nan"] is None
    assert detail["context_snapshot"]["fundamentals"]["overflow"] is None
    assert detail["context_snapshot"]["fundamentals"]["change"] == 0


def test_screening_saved_and_legacy_results_remain_numeric_and_readable(db):
    assert db.save_screening_run({
        "run_id": "fixture", "market": "us", "strategy": "us-momentum", "snapshot_count": float("inf"),
        "llm_ranked": float("nan"), "source_errors": [{"latency": float("nan")}],
        "candidates": [{"code": "AAPL", "factors": {"price": float("inf"), "change": 0}}],
    })
    with db.get_session() as session:
        row = session.scalar(select(ScreeningRun).where(ScreeningRun.run_id == "fixture"))
        assert _strict_json(row.result_json)["candidates"][0]["factors"] == {"price": None, "change": 0}
        assert row.snapshot_count is None
        assert row.llm_ranked is None
        row.result_json = row.result_json.replace('"price": null', '"price": -Infinity')
        session.commit()
    history = db.get_screening_run("fixture")
    assert history["result"]["candidates"][0]["factors"] == {"price": None, "change": 0}
    assert history["source_errors"] == [{"latency": None}]


def test_screening_hotspot_cache_and_rankings_keep_missing_changes_distinct_from_zero(tmp_path, monkeypatch):
    cache = tmp_path / "hotspots.json"
    monkeypatch.setattr(screening_service, "_screening_hotspot_cache_path", lambda: cache)
    raw = {"hotspots": [{"name": "Unavailable", "change_pct": float("inf")}, {"name": "Flat", "change_pct": 0}]}
    screening_service._write_screening_hotspot_cache(raw)
    assert _strict_json(cache.read_text())["hotspots"] == [
        {"name": "Unavailable", "change_pct": None}, {"name": "Flat", "change_pct": 0},
    ]

    rankings = MarketHotspotService().get_hotspots(market="cn", trade_date=datetime(2026, 11, 27), sector_rankings={
        "top": raw["hotspots"], "bottom": [{"name": "Lagging", "change_pct": "-Infinity%"}],
    }, concept_rankings={"top": [], "bottom": []})
    assert "change_pct" not in rankings["leading_industries"][0]
    assert rankings["leading_industries"][1]["change_pct"] == 0
    assert MarketStructureService._safe_float("-Infinity%") is None
    assert MarketStructureService._safe_float("0%") == 0
    assert parse_json_field('{"overflow":1e500,"valid":0}') == {"overflow": None, "valid": 0}


def test_materialized_numpy_and_decimal_values_are_normalized_without_mutating_source():
    original = {"points": [np.float32("nan"), np.float32("inf"), Decimal("-Infinity"), np.float32(0), np.int64(3)]}
    normalized = parse_json_field(original)
    assert normalized == {"points": [None, None, None, 0.0, 3]}
    assert _strict_json(DatabaseManager._safe_json_dumps(original)) == normalized
    assert np.isnan(original["points"][0])


def test_historical_backtest_endpoint_service_does_not_label_an_infinite_return_flat(db):
    with db.get_session() as session:
        for code, pct in (("AAPL", float("inf")), ("MSFT", 0.0)):
            report = AnalysisHistory(code=code, query_id=f"return-{code}", report_type="detailed")
            session.add(report)
            session.flush()
            session.add(BacktestResult(
                analysis_history_id=report.id, code=code, analysis_date=date(2026, 11, 27),
                engine_version="v3", eval_window_days=1, eval_status="completed", stock_return_pct=pct,
                simulated_return_pct=pct, outcome="win", direction_correct=True, hit_stop_loss=True,
            ))
        report = AnalysisHistory(code="NVDA", query_id="invalid-high", report_type="detailed")
        session.add(report)
        session.flush()
        session.add(BacktestResult(
            analysis_history_id=report.id, code="NVDA", analysis_date=date(2026, 11, 27),
            engine_version="v3", eval_window_days=1, eval_status="completed", position_recommendation="long",
            max_high=float("inf"), min_low=99, stock_return_pct=2, take_profit=110,
            simulated_return_pct=10, outcome="win", direction_correct=True, hit_take_profit=True,
        ))
        session.commit()
    payload = BacktestService(db_manager=db).get_recent_evaluations(code=None, eval_window_days=1, engine_version="v3")
    json.dumps(payload, allow_nan=False)
    rows = {row["code"]: row for row in payload["items"]}
    assert rows["AAPL"]["eval_status"] == "error"
    assert rows["AAPL"]["stock_return_pct"] is None
    assert rows["AAPL"]["actual_movement"] is None
    assert rows["AAPL"]["hit_stop_loss"] is None
    assert rows["MSFT"]["stock_return_pct"] == 0.0
    assert rows["MSFT"]["actual_movement"] == "flat"
    assert rows["NVDA"]["stock_return_pct"] == 2
    assert rows["NVDA"]["direction_correct"] is True
    assert rows["NVDA"]["hit_take_profit"] is None
    assert rows["NVDA"]["simulated_return_pct"] is None
