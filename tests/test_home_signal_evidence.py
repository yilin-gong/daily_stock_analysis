"""Stored-report coverage with independent recommendations and a read-only legacy path."""
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import event, func, select

from src.analyzer import AnalysisResult
from src.schemas.decision_action import localize_action_label
from src.services.home_attention import _Universe, _signal_events
from src.storage import AnalysisHistory, DatabaseManager, DecisionSignalRecord, to_utc_naive_datetime


_NOW = datetime(2026, 12, 5, 5, tzinfo=timezone.utc)


def _save_report(db, code, days, action, *, query_id=None, phase="postmarket", raw_override=None):
    result = AnalysisResult(
        code=code, name=code, sentiment_score=50, trend_prediction="Neutral",
        operation_advice=localize_action_label(action, "en"), report_language="en",
        action=action, decision_action_source="model_action",
    )
    context = {"market_phase_summary": {"market": "us", "phase": phase}} if phase else None
    report_id = db.save_analysis_history(
        result, query_id=query_id or f"{code}:{days}", report_type="full", news_content=None,
        context_snapshot=context,
    )
    assert report_id
    with db.session_scope() as session:
        report = session.get(AnalysisHistory, report_id)
        report.created_at = (_NOW - timedelta(days=days)).astimezone().replace(tzinfo=None)
        raw = json.loads(report.raw_result)
        assert "horizon" not in raw and "decision_profile" not in raw and "market_phase_summary" not in raw
        if raw_override:
            raw.update(raw_override)
            report.raw_result = json.dumps(raw)
    return report_id


def _link_signal(db, report_id, code, days, action, **changes):
    values = dict(
        source_report_id=report_id, stock_code=code, market="us", source_type="analysis",
        decision_profile="balanced", horizon="3d", action=action, action_label=action,
        trigger_source="system", status="active", created_at=to_utc_naive_datetime(_NOW - timedelta(days=days)),
    )
    values.update(changes)
    with db.session_scope() as session:
        session.add(DecisionSignalRecord(**values))


def test_stored_reports_preserve_comparability_and_truthful_gap_counts(tmp_path):
    now = _NOW
    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path}/signals.sqlite")
    try:
        def record(symbol, days, action, *, profile="balanced", **extra):
            body = {"success": True, "code": symbol, "action": action, "decision_profile": profile,
                    "decision_action_source": "model_action", "horizon": "3d", **extra}
            with db.session_scope() as s:
                row = AnalysisHistory(code=symbol, report_type="full", raw_result=json.dumps(body),
                                      created_at=(now - timedelta(days=days)).astimezone().replace(tzinfo=None))
                s.add(row)
                s.flush()
                return row.id
        record("BRK-B", 2, "hold")
        latest = record("BRK.B", 1, "reduce")
        record("MSFT", 9, "hold")
        record("NVDA", 0, "buy", decision_action_source=["bad"])
        record("COST", 1, "sell")
        record("COST", 4, "hold", profile="aggressive")
        record("TSLA", 1, "hold")
        record("TSLA", 5, "hold")
        scope = _Universe({}, {"AAPL", "BRK.B", "MSFT", "NVDA", "COST", "TSLA"})
        events, cov = _signal_events(db, scope, now)
        assert [(ev["stock_code"], ev["navigation"]["report_id"]) for ev in events] == [("BRK.B", latest)]
        assert cov["checked_count"] == 2 and cov["requested_count"] == 6
        assert cov["reason_counts"] == dict.fromkeys(
            ["no_reports", "no_recent_reports", "no_recommendations", "no_comparable_history", "unchanged", "changed"], 1
        )
        with db.get_session() as s:
            assert s.scalar(select(func.count()).select_from(DecisionSignalRecord)) == 0
    finally:
        DatabaseManager.reset_instance()


def test_recovers_actual_report_writer_shape_with_bulk_phase_and_malformed_rows(tmp_path):
    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path}/writer.sqlite")
    try:
        _save_report(db, "AAPL", 10, "hold")
        # The six-report cap must apply after deduplicating saves of the same query.
        for _ in range(7):
            latest = _save_report(db, "AAPL", 1, "reduce", query_id="repeated-aapl-query")
        _save_report(db, "MSFT", 3, "buy")
        _save_report(db, "MSFT", 1, "hold", phase=None)
        _save_report(db, "COST", 1, "sell", raw_override={"decision_profile": ["invalid"]})
        malformed_context = _save_report(db, "GOOGL", 1, "hold")
        with db.session_scope() as session:
            session.get(AnalysisHistory, malformed_context).context_snapshot = "{unclosed"
        _save_report(
            db, "NVDA", 1, "buy",
            raw_override={"decision_action_source": "model_advice", "action": None, "report_language": ["en"]},
        )
        _save_report(db, "AVGO", 4, "buy", phase="intraday")
        alert = _save_report(db, "AVGO", 1, "alert", phase=None)

        statements = []

        def capture(_connection, _cursor, statement, _parameters, _context, _executemany):
            statements.append(statement)

        event.listen(db._engine, "before_cursor_execute", capture)
        try:
            events, coverage = _signal_events(
                db, _Universe({}, {"AAPL", "MSFT", "NVDA", "COST", "GOOGL", "AVGO"}), _NOW,
            )
        finally:
            event.remove(db._engine, "before_cursor_execute", capture)
        assert [(row["stock_code"], row["navigation"]["report_id"]) for row in events] == [
            ("AAPL", latest), ("AVGO", alert),
        ]
        assert coverage["reason_counts"] == {
            "no_reports": 0, "no_recent_reports": 0, "no_recommendations": 1,
            "no_comparable_history": 3, "unchanged": 0, "changed": 2,
        }
        assert len(statements) == 2  # One history and one linked-signal query, no lazy context fetch.
    finally:
        DatabaseManager.reset_instance()


def test_published_signals_preserve_source_profile_and_visibility(tmp_path):
    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path}/linked.sqlite")
    try:
        for code in ("UBER", "AMD", "TSLA", "NFLX", "ORCL"):
            _save_report(db, code, 4, "hold")
        uber = _save_report(db, "UBER", 1, "buy")
        _link_signal(db, uber, "UBER", 1, "sell", market="cn")
        amd = _save_report(db, "AMD", 1, "reduce")
        _link_signal(db, amd, "AMD", 1, "reduce", source_type="agent",
                     source_agent="decision_specialist", decision_profile="aggressive")
        tesla = _save_report(db, "TSLA", 1, "sell")
        _link_signal(db, tesla, "TSLA", 1, "sell", status="archived")
        netflix = _save_report(db, "NFLX", 1, "sell")
        _link_signal(db, netflix, "NFLX", 1, "buy", source_type="agent", source_agent="decision_profile_reassess")
        oracle = _save_report(db, "ORCL", 1, "sell")
        _link_signal(db, oracle, "ORCL", 1, "sell", metadata_json='{"decision_action_source":"position_advice"}')

        events, coverage = _signal_events(db, _Universe({}, {"AMD", "NFLX", "ORCL", "TSLA", "UBER"}), _NOW)
        assert [(row["stock_code"], row["navigation"]["report_id"], row["details"]["action"]) for row in events] == [
            ("NFLX", netflix, "sell"), ("UBER", uber, "buy"),
        ]
        assert coverage["reason_counts"] == {
            "no_reports": 0, "no_recent_reports": 0, "no_recommendations": 1,
            "no_comparable_history": 2, "unchanged": 0, "changed": 2,
        }
    finally:
        DatabaseManager.reset_instance()
