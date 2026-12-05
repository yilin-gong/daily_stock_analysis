import json
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from src.services.portfolio_holding_advice import load_portfolio_report_advice
from src.storage import AnalysisHistory


def test_holder_text_uses_same_company_report_without_converting_conditional_advice():
    engine = create_engine("sqlite://")
    AnalysisHistory.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as session:
        def report(row_id, code, holder, markers=None, **fields):
            raw = {
                "dashboard": {"core_conclusion": {"position_advice": {
                    "no_position": "Wait for confirmation.", "has_position": holder,
                }}}
            }
            raw.update(markers or {})
            session.add(AnalysisHistory(id=row_id, code=code, raw_result=json.dumps(raw), **fields))

        report(1, "BRK-B", "Hold. Reduce only if support breaks.")
        report(2, "MSFT", "Hold existing shares.")
        report(11, "BRK.B", "Entered at a later date.", created_at=datetime(2026, 2, 1))
        report(12, "BRK.B", "Default advice", {"decision_position_advice_sources": {"has_position": "missing"}})
        report(13, "BRK.B", "Only reduce on a break.", {"decision_position_advice_sources": {"has_position": "guardrail"}})
        report(14, "BRK.B", "Default advice", {"decision_action_source": "failed"})
        report(3, "BRK.B", None)
        report(4, "BRK.B", "Aggregate market view.", report_type="market_review")
        report(5, "BRK.B", {"action": "sell"})
        session.add(AnalysisHistory(id=6, code="BRK.B", raw_result="invalid json"))
    source = {"stock_code": "BRK.B.US", "market": "us", "source_type": "analysis"}
    rows = [{**source, "id": n, "source_report_id": n} for n in (*range(1, 8), 12, 13, 14)]
    rows += [
        {**source, "id": 8, "source_report_id": 1, "source_type": "manual"},
        {**source, "id": 9, "source_report_id": 1, "market": "hk"},
        {**source, "id": 11, "source_report_id": 11, "created_at": "2026-01-01T12:00:00Z"},
        {**source, "id": 10, "source_report_id": 1, "source_type": "agent"},
    ]
    reads = []
    event.listen(engine, "before_cursor_execute", lambda *args: reads.append(args[2]))
    try:
        assert load_portfolio_report_advice(rows, SimpleNamespace(get_session=sessions)) == {
            1: "Hold. Reduce only if support breaks.",
            3: None, 5: None, 6: None, 12: None, 14: None,
            10: "Hold. Reduce only if support breaks.",
            13: "Only reduce on a break.",
        }
        assert len(reads) == 1
    finally:
        engine.dispose()
