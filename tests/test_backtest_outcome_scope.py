"""Backtests advance only due outcomes tied to completed reports in their request scope."""

import json
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import select

from src.config import Config
from src.core.backtest_engine import DEFAULT_BACKTEST_ENGINE_VERSION
from src.services.backtest_outcome_scope import ClosedOutcomeWindows
from src.services.backtest_service import BacktestService
from src.services.decision_signal_outcome_service import DECISION_SIGNAL_OUTCOME_ENGINE_VERSION, DecisionSignalOutcomeService
from src.services.skill_opinion_outcome_service import SKILL_OPINION_OUTCOME_ENGINE_VERSION
from src.services.stock_code_utils import resolve_daily_stock_identity
from src.storage import (
    AnalysisHistory, BacktestResult, DatabaseManager, DecisionSignalOutcomeRecord, DecisionSignalRecord,
    SkillOpinionOutcomeRecord, SkillOpinionSampleRecord, StockDaily,
)

JAN5 = date(2026, 1, 5)
JAN6 = date(2026, 1, 6)


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "backtest_outcomes.sqlite"))
    monkeypatch.setenv("DSA_US_SIGNAL_OUTCOME_REFILL_ENABLED", "true")
    Config.reset_instance()
    DatabaseManager.reset_instance()
    try:
        yield DatabaseManager.get_instance()
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def _report(db, *, code="AAPL", day=JAN5, signal_code=None, market="us", report_market="us", horizon="1d",
            pretested=False, completed=True):
    with db.session_scope() as session:
        history = AnalysisHistory(
            query_id=f"fixture-{code}-{day}-{signal_code}", code=code,
            created_at=datetime.combine(day, datetime.min.time()).replace(hour=17),
            operation_advice="买入", report_type="simple", context_snapshot=json.dumps({
                "enhanced_context": {"date": str(day)},
                "market_phase_summary": {"market": report_market, "phase": "postmarket", "session_date": str(day),
                                         "effective_daily_bar_date": str(day)},
            }),
        )
        session.add(history)
        session.flush()
        signal = DecisionSignalRecord(
            stock_code=signal_code or code, market=market, action="buy", horizon=horizon, source_type="analysis",
            trigger_source="api", source_report_id=history.id,
            metadata_json=json.dumps({"market_phase_summary": {"session_date": str(day)}}),
        )
        skill = SkillOpinionSampleRecord(analysis_history_id=history.id, stock_code=signal_code or code, skill_id="fixture",
                                         signal="buy", confidence=0.75, sample_schema_version="skill-opinion-sample-v1")
        session.add_all([signal, skill])
        if pretested:
            session.add(BacktestResult(
                analysis_history_id=history.id, code=code, analysis_date=day, eval_window_days=1,
                engine_version=DEFAULT_BACKTEST_ENGINE_VERSION,
                evaluated_at=datetime.combine(day, datetime.min.time()).replace(hour=23),
                eval_status="completed" if completed else "insufficient_data",
            ))
        session.flush()
        return history.id, signal.id, skill.id


def _bars(db, *, batch_after_close=True, code="AAPL"):
    observed = datetime(2026, 1, 9, 22, tzinfo=timezone.utc) if batch_after_close else datetime(2026, 1, 6, 17, tzinfo=timezone.utc)
    batch = observed.astimezone().replace(tzinfo=None)
    with db.session_scope() as session:
        for day, close in ((JAN5, 100), (JAN6, 105)):
            session.add(StockDaily(
                code=code, date=day, open=close, high=close + 1, low=close - 1,
                close=close, data_source="YfinanceFetcher", updated_at=batch,
            ))


def _read(db):
    with db.get_session() as session:
        signals = session.scalars(select(DecisionSignalOutcomeRecord)).all()
        skills = session.scalars(select(SkillOpinionOutcomeRecord)).all()
        return (
            [(row.signal_id, row.horizon, row.eval_status, row.outcome) for row in signals],
            [(row.skill_opinion_sample_id, row.horizon, row.eval_status, row.outcome) for row in skills],
        )


def _run(service, **kwargs):
    return service.run_backtest(**({
        "code": "AAPL.US", "eval_window_days": 1, "min_age_days": 0,
        "analysis_date_from": JAN5, "analysis_date_to": JAN5,
    } | kwargs))


def _no_fetch(*args, **kwargs):
    raise AssertionError("Automatic sidecars must remain on completed local prices")


def test_run_links_exact_us_report_respects_symbols_dates_and_is_idempotent(database, monkeypatch, caplog):
    relevant = _report(database, signal_code="AAPL.US")
    _report(database, day=JAN6, pretested=True)
    _report(database, code="MSFT", pretested=True)
    _report(database, market="hk", signal_code="MSFT", pretested=True)
    _report(database, horizon="intraday", pretested=True, completed=False)
    _bars(database)
    monkeypatch.setattr(BacktestService, "_try_fill_daily_data", _no_fetch)
    monkeypatch.setattr("src.services.decision_signal_us_prices.UsSignalOutcomePrices._fetch_daily", _no_fetch)
    service = BacktestService(database)
    with caplog.at_level("INFO", logger="src.services.backtest_service"):
        receipt = _run(service)
    assert receipt["completed"] == 2 and receipt["saved"] == 2
    assert "Backtest decision outcomes: reports=" in caplog.text
    signals, skills = _read(database)
    assert signals == [(relevant[1], "1d", "completed", "hit")]
    # The second in-scope report is a genuine completed replay with an unsupported
    # signal horizon and an independent, eligible skill sample.
    assert (relevant[2], "1d", "evaluated", "hit") in skills
    assert len(skills) == 2 and all(row[1:] == ("1d", "evaluated", "hit") for row in skills)
    assert _run(service)["saved"] == 0
    assert _read(database) == (signals, skills)


def test_rerun_repairs_missing_sidecars_even_when_result_already_exists(database, monkeypatch):
    _, signal, sample = _report(database, pretested=True)
    _bars(database)
    monkeypatch.setattr(BacktestService, "_try_fill_daily_data", _no_fetch)
    receipt = _run(BacktestService(database), limit=1)
    assert receipt["processed"] == receipt["saved"] == 0
    assert _read(database) == ([(signal, "1d", "completed", "hit")], [(sample, "1d", "evaluated", "hit")])


def test_legacy_hk_aliases_share_exact_completed_session_basis(database, monkeypatch):
    _, signal, sample = _report(database, code="00700.HK", signal_code="HK00700", market="hk", report_market="hk")
    _bars(database, code="00700.HK")
    monkeypatch.setattr(BacktestService, "_try_fill_daily_data", _no_fetch)
    receipt = _run(BacktestService(database), code="HK00700")
    assert receipt["completed"] == 1
    assert _read(database) == ([(signal, "1d", "completed", "hit")], [(sample, "1d", "evaluated", "hit")])


def test_finalized_old_reports_do_not_fill_the_scan_budget(database, monkeypatch):
    _, finished_signal, finished_sample = _report(database, pretested=True)
    _, next_signal, next_sample = _report(database, signal_code="AAPL.US", pretested=True)
    with database.session_scope() as session:
        session.add(DecisionSignalOutcomeRecord(
            signal_id=finished_signal, horizon="1d", engine_version=DECISION_SIGNAL_OUTCOME_ENGINE_VERSION,
            eval_status="completed", outcome="miss",
        ))
        for horizon in ("1d", "3d", "5d", "10d"):
            session.add(SkillOpinionOutcomeRecord(
                skill_opinion_sample_id=finished_sample, horizon=horizon, engine_version=SKILL_OPINION_OUTCOME_ENGINE_VERSION,
                eval_status="unable", unable_reason="invalid_signal",
            ))
    _bars(database)
    monkeypatch.setattr("src.services.backtest_service._BACKTEST_OUTCOME_LIMIT", 1)
    _run(BacktestService(database), limit=1)
    signals, skills = _read(database)
    assert signals == [(finished_signal, "1d", "completed", "miss"), (next_signal, "1d", "completed", "hit")]
    assert (next_sample, "1d", "evaluated", "hit") in skills


def test_invalid_and_too_young_scopes_do_not_fall_back_to_global(database):
    _report(database, pretested=True)
    _bars(database)
    service = BacktestService(database)
    with pytest.raises(ValueError):
        _run(service, code="unknown-symbol-and-market")
    assert service._completed_outcome_scopes(
        code="unknown-symbol-and-market", as_of=datetime.now(), min_age_days=0, include_recent_us=True,
        engine_version=DEFAULT_BACKTEST_ENGINE_VERSION, eval_window_days=1, analysis_date_from=None, analysis_date_to=None,
    ) == {}
    _run(service, min_age_days=20_000)
    assert _read(database) == ([], [])


def test_partial_and_not_yet_closed_daily_data_cannot_progress_the_sidecars(database):
    _report(database, pretested=True)
    _bars(database, batch_after_close=False)
    service = BacktestService(database)
    assert _run(service)["saved"] == 0
    assert _read(database) == ([], [])

    before_close = datetime(2026, 1, 6, 20, 59, tzinfo=timezone.utc)
    windows = ClosedOutcomeWindows(service.stock_repo, as_of=before_close)
    assert windows.get(resolve_daily_stock_identity("AAPL"), JAN5, 1) is None


def test_us_window_does_not_use_a_revision_observed_after_the_cutoff(database):
    _bars(database)
    service = BacktestService(database)
    identity = resolve_daily_stock_identity("AAPL")
    first = ClosedOutcomeWindows(service.stock_repo, as_of=datetime(2026, 1, 6, 22, tzinfo=timezone.utc))
    assert first.get(identity, JAN5, 1) is None
    available = ClosedOutcomeWindows(service.stock_repo, as_of=datetime(2026, 1, 9, 22, tzinfo=timezone.utc))
    assert available.get(identity, JAN5, 1).forward_bars[-1].close == 105


def test_successful_backtest_survives_one_sidecars_failure_and_other_keeps_working(database, monkeypatch, caplog):
    _, _, sample = _report(database)
    _bars(database)

    def broken_sidecar(*args, **kwargs):
        raise RuntimeError("fixture")

    monkeypatch.setattr(DecisionSignalOutcomeService, "run_backtest_outcomes", broken_sidecar)
    receipt = _run(BacktestService(database))
    assert receipt["saved"] == receipt["completed"] == 1 and receipt["errors"] == 0
    assert _read(database) == ([], [(sample, "1d", "evaluated", "hit")])
    assert "Decision outcome evaluation deferred after backtest" in caplog.text
