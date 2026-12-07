"""Saved cohort comparison, trading-session boundaries and full-cohort returns."""

from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import update

from src.services import screening_scorecard
from src.storage import DatabaseManager, ScreeningRun


@pytest.fixture
def db(tmp_path):
    DatabaseManager.reset_instance()
    try:
        yield DatabaseManager(db_url=f"sqlite:///{tmp_path / 'screening.sqlite'}")
    finally:
        DatabaseManager.reset_instance()


def _utc(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def _save(
    db, run_id, symbols, *, created="2026-11-25T16:30:00", legacy=False, **overrides,
):
    payload = {
        "run_id": run_id,
        "market": "us",
        "strategy": "us_momentum_liquidity",
        "strategy_version": "1",
        "ranking_mode": "factor",
        "effective_factor_weights": {"momentum": 1.0},
        "snapshot_source": "yfinance_us_daily",
        "snapshot_count": 20,
        "snapshot_universe_count": 20,
        "candidate_count": len(symbols),
        "candidates": [
            {"code": code, "name": code, "rank": rank, "factor_scores": {"momentum": score or 0.0}}
            for rank, (code, score) in enumerate(symbols, start=1)
        ],
    }
    if not legacy:
        payload.update(
            snapshot_universe_fingerprint="a" * 64,
            snapshot_coverage_fingerprint="a" * 64,
            requested_max_results=20,
            selection_variant_enabled=False,
        )
    payload.update(overrides)
    assert db.save_screening_run(payload) == 1
    with db.get_session() as session:
        session.execute(
            update(ScreeningRun).where(ScreeningRun.run_id == run_id)
            .values(created_at=datetime.fromisoformat(created)),
        )
        session.commit()


def _scorecard(db, run_id="current", *, now="2026-11-25T19:00:00"):
    return screening_scorecard.get_screening_run_scorecard(run_id, db_manager=db, now=_utc(now))


def _bar(opened, closed, source="yfinance_adjusted"):
    return SimpleNamespace(open=opened, close=closed, source=source)


def test_previous_run_keeps_frozen_order_and_skips_mismatched_scopes(db):
    _save(db, "different-market", [("TSLA", 40)], market="cn")
    _save(db, "different-strategy", [("TSLA", 40)], strategy="another")
    _save(db, "comparable", [("AAPL", 40), ("MSFT", 34), ("GOOG", 15)])
    _save(db, "different-limit", [("MSFT", 20)], requested_max_results=10)
    _save(db, "different-universe", [("MSFT", 21)], snapshot_universe_fingerprint="b" * 64)
    _save(db, "different-coverage-same-size", [("MSFT", 22)], snapshot_coverage_fingerprint="c" * 64)
    _save(db, "different-variant", [("MSFT", 23)], selection_variant_enabled=True)
    _save(db, "current", [("MSFT", 32), ("AMZN", 21), ("AAPL", 40)],
          result_variant_pool_size=9, result_variant_rotated_slots=2)
    _save(db, "later-with-same-timestamp", [("ADBE", 32)])

    # A write retry for a saved U.S. ID cannot silently replace the frozen names.
    assert db.save_screening_run({
        "run_id": "current", "market": "us", "candidate_count": 1, "candidates": [{"code": "TSLA"}],
    }) == 1

    comparison = _scorecard(db)["comparison"]
    assert comparison["status"] == "ready"
    assert comparison["previous_run_id"] == "comparable"
    assert comparison["previous_count"] == comparison["current_count"] == 3
    assert [item["code"] for item in comparison["changes"]] == ["MSFT", "AMZN", "AAPL", "GOOG"]
    msft, amzn, aapl, goog = comparison["changes"]
    assert (msft["status"], msft["rank"], msft["previous_rank"], msft["rank_change"]) == ("retained", 1, 2, 1)
    assert msft["factor_changes"] == [
        {"key": "momentum", "value": 32.0, "previous_value": 34.0, "change": -2.0},
    ]
    assert (amzn["status"], amzn["previous_rank"], amzn["rank_change"]) == ("entered", None, None)
    assert (aapl["status"], aapl["rank_change"], aapl["factor_changes"]) == ("retained", -2, [])
    assert (goog["status"], goog["rank"], goog["previous_rank"]) == ("exited", None, 3)


def test_legacy_comparison_marks_unverified_coverage_and_disables_factor_deltas(db):
    _save(db, "legacy", [("AAPL", 10), ("AMZN", 9)], legacy=True)
    _save(db, "current", [("AAPL", 20), ("BRK-B", 8)], legacy=True)
    comparison = _scorecard(db)["comparison"]
    assert (comparison["status"], comparison["reason"]) == ("partial", "coverage_not_verified")
    assert [item["status"] for item in comparison["changes"]] == ["retained", "entered", "exited"]
    assert comparison["changes"][1]["code"] == "BRK.B"
    assert all(not item["factor_changes"] for item in comparison["changes"])


def test_matching_partial_coverage_is_disclosed_and_previous_lookup_is_bounded(db):
    _save(db, "older-comparable", [("AAPL", 10)], snapshot_count=19, snapshot_coverage_fingerprint="b" * 64)
    for index in range(20):
        _save(db, f"unmatched-{index}", [("AAPL", 10)], snapshot_count=18, snapshot_coverage_fingerprint="c" * 64)
    _save(db, "no-known-match", [("MSFT", 20)], snapshot_count=19, snapshot_coverage_fingerprint="b" * 64)
    assert _scorecard(db, "no-known-match")["comparison"]["reason"] == "no_comparable_run"

    _save(db, "current", [("MSFT", 25)], snapshot_count=19, snapshot_coverage_fingerprint="b" * 64)
    comparison = _scorecard(db)["comparison"]
    assert (comparison["status"], comparison["reason"]) == ("ready", "matched_partial_coverage")
    assert comparison["previous_run_id"] == "no-known-match"


def test_holiday_early_close_and_as_of_bounds_price_work(db, monkeypatch):
    _save(db, "current", [("AAPL", 32), ("MSFT", 35)])
    friday, fifth, tenth = date(2026, 11, 27), date(2026, 12, 3), date(2026, 12, 10)
    prices = Mock(return_value=SimpleNamespace(refresh_pending=False, prior_bars={}, bars={
        "AAPL": {friday: _bar(100, 101), fifth: _bar(112, 120), tenth: _bar(120, 130)},
        "MSFT": {friday: _bar(200, 202), fifth: _bar(185, 160), date(2026, 12, 9): _bar(170, 190)},
        "SPY": {friday: _bar(500, 515), fifth: _bar(547, 550), tenth: _bar(555, 560)},
    }))
    monkeypatch.setattr(screening_scorecard, "get_scorecard_prices", prices)

    before = _scorecard(db, now="2026-11-27T17:59:59")["performance"]
    assert before["baseline_date"] == friday
    assert not before["can_retry"]
    assert [w["target_date"] for w in before["windows"]] == [friday, fifth, tenth]
    assert all(w["status"] == "waiting_for_trading_days" for w in before["windows"])
    assert all(w["due_count"] == 0 and w["coverage_pct"] is None for w in before["windows"])
    prices.assert_not_called()

    closing = _scorecard(db, now="2026-11-27T18:00:00")["performance"]
    assert closing["windows"][0]["reason"] == "awaiting_daily_bars"
    assert closing["windows"][0]["due_count"] == 2
    assert not closing["can_retry"]
    prices.assert_not_called()

    one = _scorecard(db, now="2026-11-27T18:15:30")["performance"]
    prices.assert_called_once_with(db, ["AAPL", "MSFT"], sessions=(friday,))
    assert one["windows"][0]["equal_weight_return_pct"] == pytest.approx(1)
    assert one["windows"][0]["benchmark_return_pct"] == pytest.approx(3)
    assert one["windows"][0]["excess_return_pct"] == pytest.approx(-2)
    assert one["windows"][1]["status"] == "waiting_for_trading_days"

    settling = _scorecard(db, now="2026-12-03T21:05:00")["performance"]
    assert settling["windows"][0]["status"] == "completed"
    assert settling["windows"][1]["reason"] == "awaiting_daily_bars"
    assert prices.call_args.kwargs["sessions"] == (friday,)

    all_due = _scorecard(db, now="2026-12-10T22:00:00")["performance"]
    first_window, fifth_window, tenth_window = all_due["windows"]
    assert first_window["status"] == fifth_window["status"] == "completed"
    assert fifth_window["equal_weight_return_pct"] == pytest.approx(0)
    assert fifth_window["excess_return_pct"] == pytest.approx(-10)
    assert prices.call_args.kwargs["sessions"][0] == friday
    assert prices.call_args.kwargs["sessions"][-1] == tenth
    assert len(prices.call_args.kwargs["sessions"]) == 10
    assert all_due["can_retry"]
    assert (tenth_window["status"], tenth_window["reason"]) == ("partial", "missing_candidate_prices")
    assert (tenth_window["due_count"], tenth_window["priced_count"], tenth_window["missing_price_count"]) == (2, 1, 1)
    assert tenth_window["coverage_pct"] == 50
    assert tenth_window["equal_weight_return_pct"] is None
    assert tenth_window["benchmark_return_pct"] == pytest.approx(12)
    assert tenth_window["excess_return_pct"] is None


def test_open_strictly_after_completion_uses_first_available_regular_session(db, monkeypatch):
    prices = Mock()
    monkeypatch.setattr(screening_scorecard, "get_scorecard_prices", prices)
    _save(db, "premarket", [("AAPL", 30)], created="2026-11-25T13:59:59")
    _save(db, "started-premarket-but-completed-at-open", [("AAPL", 30)], created="2026-11-25T13:59:59",
          screening_completed_at="2026-11-25T09:30:00-05:00")
    assert _scorecard(db, "premarket")["performance"]["baseline_date"] == date(2026, 11, 25)
    assert _scorecard(db, "started-premarket-but-completed-at-open")["performance"]["baseline_date"] == date(2026, 11, 27)
    prices.assert_not_called()


def test_price_basis_mismatch_and_missing_benchmark_never_produce_false_excess(db, monkeypatch):
    _save(db, "current", [("AAPL", 32)])
    baseline, fifth = date(2026, 11, 27), date(2026, 12, 3)
    prices = Mock(return_value=SimpleNamespace(refresh_pending=True, prior_bars={}, bars={
        "AAPL": {baseline: _bar(100, 100), fifth: _bar(111, 113, "alpaca_sip_all")},
    }))
    monkeypatch.setattr(screening_scorecard, "get_scorecard_prices", prices)
    result = _scorecard(db, now="2026-12-03T21:15:30")["performance"]
    first, fifth, _ = result["windows"]
    assert result["refresh_pending"] and result["can_retry"]
    assert (first["status"], first["reason"], first["equal_weight_return_pct"]) == ("partial", "missing_benchmark_prices", 0)
    assert first["excess_return_pct"] is None
    assert (fifth["status"], fifth["reason"], fifth["missing_price_count"]) == ("missing_prices", "missing_candidate_and_benchmark_prices", 1)


def test_shorter_cached_horizon_can_outlive_longer_provider_failure(db, monkeypatch):
    _save(db, "current", [("AAPL", 32)])
    baseline = date(2026, 11, 27)
    earlier = {"AAPL": {baseline: _bar(10, 11)}, "SPY": {baseline: _bar(100, 105)}}
    monkeypatch.setattr(screening_scorecard, "get_scorecard_prices", Mock(return_value=SimpleNamespace(
        refresh_pending=True, bars={}, prior_bars={baseline: earlier},
    )))
    first, fifth, tenth = _scorecard(db, now="2026-12-10T22:00:00")["performance"]["windows"]
    assert first["status"] == "completed"
    assert first["excess_return_pct"] == pytest.approx(5)
    assert fifth["status"] == tenth["status"] == "missing_prices"


def test_unusable_saved_cohort_and_calendar_cannot_fetch_market_data(db, monkeypatch):
    prices = Mock(side_effect=AssertionError("An unusable date or cohort must not fetch"))
    monkeypatch.setattr(screening_scorecard, "get_scorecard_prices", prices)
    _save(db, "empty", [])
    _save(db, "duplicate", [("BRK-B", 30), ("BRK.B", 30)])
    _save(db, "non-us", [("AAPL", 32)], market="cn")
    _save(db, "malformed-time", [("AAPL", 32)], screening_completed_at="not-a-time")
    _save(db, "current", [("AAPL", 32)])
    assert _scorecard(db, "absent") is None
    assert _scorecard(db, "empty")["performance"]["reason"] == "empty_cohort"
    assert _scorecard(db, "duplicate")["reason"] == "invalid_frozen_cohort"
    assert _scorecard(db, "non-us")["reason"] == "unsupported_market"
    assert _scorecard(db, "malformed-time")["performance"]["reason"] == "invalid_run_time"
    monkeypatch.setattr(screening_scorecard.trading_calendar, "get_trading_dates", lambda *_: None)
    performance = _scorecard(db)["performance"]
    assert performance["reason"] == "calendar_unavailable"
    assert all(w["status"] == "unavailable" for w in performance["windows"])
    prices.assert_not_called()
