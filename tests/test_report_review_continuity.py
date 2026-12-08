from datetime import datetime
import json

import pytest

from api.v1.endpoints.history import get_history_detail
from src.services.report_review_continuity import build_report_review_continuity
from src.storage import AnalysisHistory, DatabaseManager


@pytest.fixture
def archive():
    db = DatabaseManager(db_url="sqlite:///:memory:")
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()


def _phase(time, *, market="us", day="2026-12-07"):
    return {"market_phase_summary": {"market": market, "market_local_time": time, "session_date": day}}


def _insert(db, *, time, code="BRK.B", kind="detailed", summary=None, context=None, raw=None, query=None):
    stored = datetime.fromisoformat(time).astimezone().replace(tzinfo=None)
    with db.get_session() as session:
        row = AnalysisHistory(
            code=code, report_type=kind, created_at=stored, analysis_summary=summary, query_id=query,
            context_snapshot=json.dumps(context) if context is not None else None,
            raw_result=json.dumps(raw) if raw is not None else None,
        )
        session.add(row)
        session.flush()
        identifier = row.id
        session.commit()
    return {"id": identifier, "storage_stock_code": code, "report_type": kind, "created_at": time,
            "query_id": query, "context_snapshot": context, "raw_result": raw}


def _edition(region, day, *, summary=None):
    return {"kind": "market_review", "region": region, "session_date": day, "summary": summary, "indices": [
        {"code": "^GSPC" if region == "us" else "test", "name": f"{region} index", "session_date": day, "change_pct": 0.8},
    ]}


def _market(db, *, region, time, day, summary=None, payload=None):
    return _insert(db, code="MARKET", kind="market_review", time=time, summary=summary, context={
        "market_review_region": region, "market_review_payload": payload or _edition(region, day, summary=summary),
    })


def test_history_detail_serializes_continuity_with_prior_stock_and_market_evidence(archive):
    market = _market(archive, region="us", time="2026-12-04T22:00:00+00:00", day="2026-12-04")
    preceding = _insert(archive, time="2026-12-07T18:00:00+00:00", summary="Earlier saved observation", query="prior-ui")
    current = _insert(archive, time="2026-12-07T19:00:00+00:00", summary="Latest report", query="current-ui",
                      raw={"trend_prediction_source": "unavailable"})

    response = get_history_detail(str(current["id"]), db_manager=archive).model_dump(mode="json")
    assert response["summary"]["trend_prediction_source"] == "unavailable"
    continuity = response["details"]["review_continuity"]
    assert continuity["status"] == "available"
    assert continuity["previous_reports"][0]["record_id"] == preceding["id"]
    assert continuity["market_reviews"][0]["record_id"] == market["id"]
    assert continuity["market_reviews"][0]["background"]["indices"][0]["session_date"] == "2026-12-04"


def test_stock_continuity_uses_aliases_bounds_observation_and_returns_archived_times(archive):
    _insert(archive, time="2026-11-29T19:00:00+00:00", summary="Out of range")
    _insert(archive, time="2026-12-04T19:00:00+00:00", summary="Latest risk")
    overnight = _insert(archive, time="2026-12-05T00:00:00+00:00", code="BRK-B.US", summary="Overnight support",
                        context=_phase("2026-12-04T19:00:00-05:00", day="2026-12-04"))
    recent = _insert(archive, time="2026-12-07T18:58:00+00:00", code="BRK-B", summary="**Latest risk**",
                     raw={"action": "reduce", "operation_advice": "Reduce", "report_language": "en"},
                     context=_phase("2026-12-07T13:57:00-05:00"))
    _insert(archive, time="2026-12-07T18:59:00+00:00", code="BRK.A", summary="Different share class")
    _insert(archive, time="2026-12-07T18:59:00+00:00", code="BRK.B", summary="Wrong market",
            context=_phase("2026-12-07T13:59:00-05:00", market="hk"))
    _insert(archive, time="2026-12-07T18:59:00+00:00", code="BRK.B", summary="Same run", query="today")
    duplicate = _insert(archive, time="2026-12-07T18:57:00+00:00", code="BRK.B.US", summary="Latest risk",
                        raw={"action": "reduce", "operation_advice": "Reduce"})
    tied = _insert(archive, time="2026-12-07T19:00:00+00:00", summary="Prior saved row at same instant")
    _insert(archive, time="2026-12-07T19:15:00+00:00", summary="After observed analysis cutoff")
    us = _market(archive, region="us", time="2026-12-04T22:00:00+00:00", day="2026-12-04", summary="US archived review")
    _market(archive, region="hk", time="2026-12-07T13:00:00+00:00", day="2026-12-07", summary="Wrong market review")
    _market(archive, region="us", time="2026-12-07T21:00:00+00:00", day="2026-12-07", summary="Later market close")
    record = _insert(archive, time="2026-12-07T20:00:00+00:00", summary="Current", query="today",
                     context=_phase("2026-12-07T14:00:00-05:00"))
    _insert(archive, time="2026-12-07T18:59:00+00:00", summary="Inserted later and backdated")

    response = build_report_review_continuity(record, db_manager=archive)

    assert response["status"] == "available"
    assert [row["record_id"] for row in response["previous_reports"]] == [tied["id"], recent["id"], overnight["id"]]
    assert duplicate["id"] not in [row["record_id"] for row in response["previous_reports"]]
    assert response["previous_reports"][1] == {
        "record_id": recent["id"], "stock_code": "BRK.B", "session_date": "2026-12-07", "summary": "Latest risk",
        "operation_advice": "Reduce", "action": "reduce", "action_label": "Reduce", "created_at": "2026-12-07T18:58:00+00:00",
    }
    assert [(row["record_id"], row["region"], row.get("session_date")) for row in response["market_reviews"]] == [
        (us["id"], "us", "2026-12-04"),
    ]


def test_market_current_background_and_scoped_prior_archives_use_distinct_sessions(archive):
    older = _market(archive, region="us", time="2026-12-03T22:00:00+00:00", day="2026-12-03", summary="Older US")
    _market(archive, region="us", time="2026-12-04T22:00:00+00:00", day="2026-12-04", summary="First same-day version")
    mixed = {"kind": "market_review", "region": "cn,us", "markets": {
        "cn": _edition("cn", "2026-12-04", summary="China reasons"),
        "us": _edition("us", "2026-12-04", summary="Second US version"),
    }}
    latest = _market(archive, region="cn,us", time="2026-12-05T00:00:00+00:00", day="2026-12-04",
                     summary="Unscoped combined summary", payload=mixed)
    _market(archive, region="us", time="2026-12-06T16:00:00+00:00", day="2026-12-07", summary="Future next session")
    current = _market(archive, region="cn,us", time="2026-12-07T23:00:00+00:00", day="2026-12-07", payload={
        "kind": "market_review", "region": "cn,us", "markets": {
            "cn": _edition("cn", "2026-12-07"), "us": _edition("us", "2026-12-07"),
        },
    })

    result = build_report_review_continuity(current, db_manager=archive)

    assert result["previous_reports"] == []
    assert result["current_market_background"]["region"] == "us"
    assert result["current_market_background"]["session_date"] == "2026-12-07"
    assert [row["record_id"] for row in result["market_reviews"]] == [latest["id"], older["id"]]
    assert result["market_reviews"][0]["summary"] == "Second US version"
    assert result["market_reviews"][0]["background"]["indices"][0]["name"] == "us index"


def test_stored_catalysts_cannot_be_published_or_revised_after_their_report(archive, monkeypatch):
    def background(payload, region):
        def catalyst(name, published, updated=None):
            return {"title": name, "published_at": published, "session_date": "2026-12-04",
                    **({"updated_at": updated} if updated else {})}

        return {"region": region, "indices": [], "sectors": [], "catalysts": [
            catalyst("Published in time", "2026-12-04T21:20:00+00:00"),
            catalyst("Published later", "2026-12-04T22:20:00+00:00"),
            catalyst("Edited later", "2026-12-04T21:30:00+00:00", "2026-12-04T22:30:00+00:00"),
        ]}

    monkeypatch.setattr("src.services.report_review_continuity.extract_market_background", background)
    market = _market(archive, region="us", time="2026-12-04T22:00:00+00:00", day="2026-12-04")
    report = _insert(archive, time="2026-12-07T18:30:00+00:00")

    result = build_report_review_continuity(report, db_manager=archive)
    assert result["market_reviews"][0]["record_id"] == market["id"]
    assert [row["title"] for row in result["market_reviews"][0]["background"]["catalysts"]] == ["Published in time"]


def test_missing_evidence_and_unknown_report_time_have_distinct_statuses(archive):
    report = _insert(archive, time="2026-12-07T18:30:00+00:00")
    assert build_report_review_continuity(report, db_manager=archive)["status"] == "empty"
    assert build_report_review_continuity({**report, "created_at": "2026-12-07T18:30:00"}, db_manager=archive)["status"] == "unavailable"


def test_market_task_can_display_current_background_without_preceding_archive(archive):
    task = {"report_type": "market_review", "created_at": "2026-12-07T23:00:00+00:00"}
    data = _edition("us", "2026-12-07")
    result = build_report_review_continuity(task, db_manager=archive, raw_result={"market_review_payload": data})
    assert result["status"] == "available"
    assert result["market_reviews"] == []
    assert result["current_market_background"]["region"] == "us"
