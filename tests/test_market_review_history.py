from copy import deepcopy

from src.services.market_review_history import summarize_market_review_archive
from src.services.us_sector_snapshot import _SECTORS


def _archive(**payload):
    return {"market_review_payload": {"kind": "market_review", **payload}}


def _snapshot():
    return {
        "market": "us", "as_of_date": "2026-12-04", "as_of": "2026-12-04T16:00:00-05:00", "status": "ready",
        "sectors": [
            {"sector_id": sector_id, "symbol": code, "name": name, "as_of_date": "2026-12-04",
             "change_pct": n / 10 - 0.5, "status": "available", "provider": "yfinance"}
            for n, (sector_id, name, code, _, _chinese) in enumerate(_SECTORS)
        ],
    }


def test_premarket_keeps_live_index_undated_and_uses_saved_sector_session_and_labels():
    context = _archive(
        region="us", language="zh-CN", date="2026-12-07", generated_at="2026-12-07T09:14:00-05:00",
        indices=[{"code": "SPX", "name": "S&P 500", "change_pct": 0}],
        us_sector_snapshot=_snapshot(),
    )
    untouched = deepcopy(context)
    result = summarize_market_review_archive(context)
    assert context == untouched
    assert result["region"] == "us" and result["session_date"] == "2026-12-04"
    assert result["indices"] == [{"code": "SPX", "name": "S&P 500", "change_pct": 0.0}]
    assert len(result["sectors"]) == 11
    assert result["sectors"][0] == {"code": "XLC", "name": "通信服务", "change_pct": -0.5, "session_date": "2026-12-04"}


def test_disagreeing_sessions_stay_separate_without_a_single_archive_date():
    snapshot = _snapshot()
    snapshot["sectors"][0]["as_of_date"] = "2026-12-03"
    snapshot["sectors"][1]["status"] = "missing"
    summary = summarize_market_review_archive(_archive(
        region="us", language="en", date="2026-12-09", us_sector_snapshot=snapshot,
        indices=[{"code": "SPX", "name": "S&P 500", "change_pct": 2.1, "session_date": "2026-12-07"}],
    ))
    assert "session_date" not in summary
    assert summary["indices"][0]["session_date"] == "2026-12-07"
    assert len(summary["sectors"]) == 9 and {move["session_date"] for move in summary["sectors"]} == {"2026-12-04"}
    assert summary["sectors"][0]["name"] == "Consumer Staples"


def test_legacy_wall_dates_and_market_light_trade_date_do_not_become_observed_sessions():
    context = {
        "marketReviewRegion": "cn", "created_at": "2026-12-05T00:00:00Z",
        "marketReviewPayload": {"date": "2026-12-04", "generatedAt": "2026-12-04T18:00:00+08:00",
                                "market_light": {"trade_date": "2026-12-04"},
                                "indices": [{"name": "上证", "changePct": -0.11}],
                                "sectors": {"top": [{"name": "钢铁", "changePct": 0}],
                                            "bottom": [{"name": "钢铁", "change_pct": 0}]},
                                "markdownReport": "上证 +10%"},
    }
    assert summarize_market_review_archive(context) == {
        "region": "cn", "indices": [{"name": "上证", "change_pct": -0.11}],
        "sectors": [{"name": "钢铁", "change_pct": 0.0}],
    }


def test_legacy_us_keeps_stored_index_moves_but_never_infers_an_observed_day():
    archive = _archive(region="us", date="2026-12-04", indices=[{"name": "Dow", "change_pct": -0.5}])
    assert summarize_market_review_archive(archive) == {
        "region": "us", "indices": [{"name": "Dow", "change_pct": -0.5}], "sectors": [],
    }


def test_retains_dated_session_with_missing_prices_and_separate_empty_market():
    snapshot = _snapshot()
    snapshot.update(status="unavailable", sectors=[])
    summary = summarize_market_review_archive(_archive(
        region="us,jp", markets={"us": {"us_sector_snapshot": snapshot}, "jp": {"date": "2026-12-07"}},
    ))
    assert summary["markets"] == [
        {"region": "us", "session_date": "2026-12-04", "indices": [], "sectors": []},
        {"region": "jp", "indices": [], "sectors": []},
    ]


def test_saved_sector_review_supplies_only_its_own_verified_extremes():
    stale = _snapshot()
    stale.update(as_of="2026-12-03T16:00:00-05:00")  # Official snapshot date and close disagree.
    summary = summarize_market_review_archive(_archive(
        region="us", language="en", usSectorSnapshot=stale,
        usSectorReview={"sessionDate": "2026-11-27",
                        "strongest": [{"symbol": "XLK", "changePct": 2.3}, {"symbol": "SPY", "changePct": 2.3}],
                        "weakest": [{"symbol": "XLE", "changePct": 0.0}, {"symbol": "XLY", "changePct": float("inf")}]},
    ))
    assert summary == {
        "region": "us", "session_date": "2026-11-27", "indices": [],
        "sectors": [{"code": "XLK", "name": "Information Technology", "change_pct": 2.3, "session_date": "2026-11-27"},
                    {"code": "XLE", "name": "Energy", "change_pct": 0.0, "session_date": "2026-11-27"}],
    }


def test_combined_archive_retains_each_independent_market_scope_and_session():
    result = summarize_market_review_archive(_archive(
        region="cn,us", language="en", indices=[{"name": "Duplicated root without scope", "change_pct": 8}],
        markets={"cn": {"region": "cn", "indices": [{"name": "SSE", "change_pct": -1.5}]},
                 "us": {"indices": [{"name": "S&P 500", "trade_date": "2026-12-04", "change_pct": 2.1}]},
                 "jp": {"region": "us", "indices": [{"name": "Mislabeled child", "change_pct": 3}]}},
    ))
    assert result == {
        "region": "cn,us", "indices": [], "sectors": [], "markets": [
            {"region": "cn", "indices": [{"name": "SSE", "change_pct": -1.5}], "sectors": []},
            {"region": "us", "session_date": "2026-12-04", "indices": [
                {"name": "S&P 500", "session_date": "2026-12-04", "change_pct": 2.1}], "sectors": []},
        ],
    }


def test_ignores_prose_placeholders_corrupt_values_and_conflicting_duplicates():
    assert summarize_market_review_archive(_archive(region="us", markdown_report="S&P 500 +99%")) is None
    assert summarize_market_review_archive({"market_light_snapshots": {"us": {"change_pct": 0.8}}}) is None
    result = summarize_market_review_archive(_archive(region="us", indices=[
        {"name": "Bool", "change_pct": True}, {"name": "String", "change_pct": "1"},
        {"name": "NaN", "change_pct": float("nan")}, {"name": "Huge", "change_pct": 10 ** 1000},
        {"name": "No observation", "change_pct": 0, "status": "missing"},
        {"code": "A", "name": "Conflicting", "change_pct": 0}, {"code": "a", "name": "Conflicting", "change_pct": 2},
        {"name": "Flat", "change_pct": 0, "session_date": "2026-12-05"},  # Weekend is not a session.
        {"code": "VIX", "change_pct": 0.8},
    ]))
    assert result == {"region": "us", "indices": [{"name": "Flat", "change_pct": 0.0},
                                                  {"code": "VIX", "name": "VIX", "change_pct": 0.8}], "sectors": []}
