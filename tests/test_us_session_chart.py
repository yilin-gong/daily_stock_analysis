"""Selected-session routes only expose real completed bars for the exact ET date."""

import json
from datetime import date, datetime
from threading import Event
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.deps import get_database_manager
from api.v1.endpoints import history, stocks
from src.config import Config
from src.services import us_session_chart as charts
from src.storage import AnalysisHistory, DatabaseManager

ET = ZoneInfo("America/New_York")
DAY = date(2026, 12, 4)
NOW = datetime(2026, 12, 5, 12, tzinfo=ET)


@pytest.fixture
def db(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.touch()
    monkeypatch.setenv("ENV_FILE", str(env_file))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "session-chart.sqlite"))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    try:
        yield DatabaseManager.get_instance()
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def _stamp(hour: int, minute: int = 0):
    return datetime(2026, 12, 4, hour, minute, tzinfo=ET)


def _record(db, observed, *, code="AAPL", success=True):
    summary = {"market": "us", "market_local_time": observed.isoformat(), "phase": "postmarket"}
    with db.get_session() as session:
        row = AnalysisHistory(code=code, report_type="detailed", context_snapshot=json.dumps({"market_phase_summary": summary}),
                              raw_result=json.dumps({"success": success}))
        session.add(row)
        session.commit()
        return row.id


def _provider(calls, *, skip=(), volume=5):
    def fetch(symbols, *, session, now, interval_minutes, provider_order):
        assert interval_minutes == 5
        assert provider_order[0] == "yfinance"
        calls.append((symbols, session.phase, session.starts_at, session.ends_at))
        # Include out-of-range bars to test chart validation independently
        # of the shared provider's own bounds.
        starts = [session.starts_at - charts._STEP] + [
            session.starts_at + index * charts._STEP
            for index in range(1 + (session.ends_at - session.starts_at) // charts._STEP)
        ]
        rows = tuple(SimpleNamespace(
            starts_at=start, ends_at=start + charts._STEP,
            open=100 + start.hour, high=103 + start.hour,
            low=99 + start.hour, close=102 + start.hour, volume=volume,
        ) for index, start in enumerate(starts) if index not in skip)
        return {symbols[0]: SimpleNamespace(source="yfinance", bars=rows)}

    return fetch


def _day_provider(calls, *, alternate_phase=None):
    def fetch(symbol, *, sessions, now, provider_order):
        assert provider_order[0] == "yfinance"
        calls.append((symbol, tuple(session.phase for session in sessions)))
        prices = _provider([])
        result = {}
        for session in sessions:
            frame = prices([symbol], session=session, now=now, interval_minutes=5, provider_order=provider_order)[symbol]
            if session.phase == alternate_phase:
                frame.source = "alpaca_sip_delayed"
            result[session.phase] = frame
        return result

    return fetch


def test_same_session_cache_is_shared_across_report_live_route_and_restart(db, monkeypatch):
    calls = []
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", _provider(calls))
    record = _record(db, _stamp(16, 34), code="AAPL.US")
    loaded = charts.load_report_session_chart(db, record, session="post", now=NOW)
    assert loaded["report_at"] == "2026-12-04T16:34:00-05:00"
    assert loaded["price_cache"] == "saved"
    assert loaded["as_of_at"] == "2026-12-04T16:30:00-05:00"
    assert len(loaded["bars"]) == 6
    assert loaded["bars"][-1]["ended_at"] == loaded["as_of_at"]
    assert loaded["source"] == "Yahoo Finance"

    DatabaseManager.reset_instance()
    reloaded = DatabaseManager.get_instance()
    live = charts.load_stock_session_chart(reloaded, "AAPL", session="post", session_date=DAY, now=NOW)
    assert len(calls) == 1
    assert live["bars"][:6] == loaded["bars"]
    assert len(live["bars"]) == 48
    assert live["bars"][-1]["ended_at"] == "2026-12-04T20:00:00-05:00"
    assert live["price_cache"] == "reused"
    assert live["provider_fetched_at"] == loaded["provider_fetched_at"]

    archived = charts.load_stock_session_chart(
        reloaded, "AAPL", session="post", session_date=DAY, now=datetime(2027, 2, 15, 12, tzinfo=ET),
    )
    assert archived["bars"] == live["bars"]
    assert len(calls) == 1


def test_share_class_venue_suffix_and_dash_alias_share_the_same_provider_data(db, monkeypatch):
    calls = []
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", _provider(calls))
    first = charts.load_stock_session_chart(db, "BRK.B.US", session_date=DAY, now=NOW)
    second = charts.load_stock_session_chart(db, "BRK-B", session_date=DAY, now=NOW)
    assert first["stock_code"] == second["stock_code"] == "BRK.B"
    assert first["bars"] == second["bars"]
    assert len(calls) == 1 and calls[0][0] == ["BRK.B"]


@pytest.mark.parametrize(("day", "offset", "regular_end", "post_end"), [
    (date(2026, 10, 30), "-04:00", "16:00", "20:00"),
    (date(2026, 11, 27), "-05:00", "13:00", "17:00"),
])
def test_sessions_have_distinct_exchange_bars_and_honor_dst_and_early_close(db, monkeypatch, day, offset, regular_end, post_end):
    calls = []
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", _provider(calls))
    expected = [("pre", "04:00", "09:30"), ("regular", "09:30", regular_end), ("post", regular_end, post_end)]
    for name, start, end in expected:
        payload = charts.load_stock_session_chart(db, "AAPL", session=name, session_date=day, now=NOW)
        assert payload["status"] == "available"
        assert payload["session_starts_at"] == f"{day}T{start}:00{offset}"
        assert payload["session_ends_at"] == f"{day}T{end}:00{offset}"
        assert payload["bars"][0]["timestamp"] == payload["session_starts_at"]
        assert payload["bars"][-1]["ended_at"] == payload["session_ends_at"]
        assert payload["bars"][0]["open"] == 100 + int(start[:2])
    assert [call[1] for call in calls] == ["premarket", "regular", "postmarket"]


def test_holiday_unstarted_failed_or_out_of_range_return_honest_empty_states(db, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("There is no eligible provider window")

    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", unexpected)
    weekend = charts.load_stock_session_chart(db, "AAPL", session="post", now=NOW)
    assert weekend["session_date"] == "2026-12-05"
    assert weekend["reason"] == "non_trading_day"
    assert charts.load_stock_session_chart(db, "AAPL", session="post", now=_stamp(13))["reason"] == "session_not_started"
    assert charts.load_stock_session_chart(db, "AAPL", session="regular", now=_stamp(9, 33))["reason"] == "no_completed_bars"
    assert charts.load_stock_session_chart(db, "AAPL", session_date=date(2026, 8, 20), now=NOW)["reason"] == "history_out_of_range"
    assert charts.load_report_session_chart(db, _record(db, _stamp(19), success=False), session="post", now=NOW)["reason"] == "report_failed"


def test_missing_vendor_candles_are_not_filled_and_unknown_volume_remains_null(db, monkeypatch):
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", _provider([], skip=(2,), volume=None))
    snapshot = charts.load_stock_session_chart(db, "AAPL", session="pre", session_date=DAY, now=NOW)
    assert snapshot["status"] == "partial"
    assert snapshot["reason"] == "missing_sessions"
    assert len(snapshot["bars"]) == 65
    assert snapshot["bars"][1]["session_break"]
    assert snapshot["bars"][1]["timestamp"] == "2026-12-04T04:10:00-05:00"
    assert all(bar["volume"] is None for bar in snapshot["bars"])


def test_day_cache_refreshes_only_after_new_bars_are_eligible(db, monkeypatch):
    calls = []
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", _provider(calls))
    early = charts.load_stock_session_chart(db, "AAPL", session="regular", now=_stamp(9, 37))
    assert [bar["timestamp"] for bar in early["bars"]] == ["2026-12-04T09:30:00-05:00"]
    again = charts.load_stock_session_chart(db, "AAPL", session="regular", now=_stamp(9, 39))
    assert again["bars"] == early["bars"]
    assert len(calls) == 1
    later = charts.load_stock_session_chart(db, "AAPL", session="regular", now=_stamp(9, 41))
    assert len(later["bars"]) == 2
    assert len(calls) == 2


def test_cache_merge_retains_first_half_when_vendor_returns_only_later_slots(db, monkeypatch):
    calls = []
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", _provider(calls))
    first = charts.load_stock_session_chart(db, "AAPL", now=_stamp(9, 46))
    assert [bar["timestamp"][11:16] for bar in first["bars"]] == ["09:30", "09:35", "09:40"]

    later = _provider(calls, skip=(1, 2, 4), volume=7)

    def later_with_missing_volume(*args, **kwargs):
        result = later(*args, **kwargs)
        for bar in result["AAPL"].bars:
            if bar.starts_at == _stamp(9, 40):
                bar.volume = None
        return result

    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", later_with_missing_volume)
    refreshed = charts.load_stock_session_chart(db, "AAPL", now=_stamp(9, 56))
    assert refreshed["bars"][:3] == first["bars"]
    assert refreshed["bars"][-1]["timestamp"] == "2026-12-04T09:50:00-05:00"
    assert refreshed["bars"][-1]["ended_at"] == refreshed["as_of_at"] == "2026-12-04T09:55:00-05:00"
    assert refreshed["bars"][-1]["volume"] == 7
    assert refreshed["bars"][-1]["session_break"]
    assert refreshed["reason"] == "missing_sessions"

    DatabaseManager.reset_instance()
    cached = charts.load_stock_session_chart(DatabaseManager.get_instance(), "AAPL.US", now=_stamp(9, 57))
    assert len(calls) == 2
    assert cached["bars"] == refreshed["bars"]
    assert cached["price_cache"] == "reused"


@pytest.mark.parametrize("different_source", [False, True])
def test_conflicting_provider_or_adjustment_keeps_one_edition_and_prefers_the_later_cutoff(db, monkeypatch, different_source):
    calls = []
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", _provider(calls))
    first = charts.load_stock_session_chart(db, "AAPL", now=_stamp(9, 46))
    assert len(first["bars"]) == 3
    later = _provider(calls, skip=(1, 2))

    def conflicting(*args, **kwargs):
        result = later(*args, **kwargs)
        series = result["AAPL"]
        if different_source:
            series.source = "alpaca_sip_delayed"
        else:
            for bar in series.bars:
                for field in ("open", "high", "low", "close"):
                    setattr(bar, field, getattr(bar, field) / 2)
        return result

    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", conflicting)
    refreshed = charts.load_stock_session_chart(db, "AAPL", now=_stamp(9, 56))
    assert [bar["timestamp"][11:16] for bar in refreshed["bars"]] == ["09:40", "09:45", "09:50"]
    assert refreshed["source"] == ("Alpaca SIP (delayed)" if different_source else "Yahoo Finance")
    assert refreshed["bars"][0]["close"] == first["bars"][-1]["close"] / (1 if different_source else 2)


def test_actual_routes_validate_session_query_and_keep_report_identifier(db, monkeypatch):
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", _provider([]))
    monkeypatch.setattr(charts, "_now", lambda: NOW)
    app = FastAPI()
    app.include_router(stocks.router, prefix="/api/v1/stocks")
    app.include_router(history.router, prefix="/api/v1/history")
    app.dependency_overrides[get_database_manager] = lambda: db
    record = _record(db, _stamp(16, 34))
    with TestClient(app) as client:
        live = client.get("/api/v1/stocks/watchlist/session-chart", params={"session": "post", "code": "AAPL", "session_date": str(DAY)})
        report = client.get(f"/api/v1/history/{record}/technical-chart", params={"interval": "5m", "session": "post"})
        assert client.get("/api/v1/stocks/watchlist/session-chart", params={"code": "AAPL", "session": "overnight"}).status_code == 422
        assert client.get("/api/v1/history/9999/technical-chart", params={"interval": "5m", "session": "post"}).status_code == 404
    assert live.status_code == report.status_code == 200
    assert "report_id" not in live.json()
    assert report.json()["report_id"] == record
    assert report.json()["bars"] == live.json()["bars"][:6]


@pytest.mark.parametrize(("day", "count", "end"), [(DAY, 192, "20:00"), (date(2026, 11, 27), 156, "17:00")])
def test_full_day_returns_three_ordered_windows_and_reuses_individual_phase_cache(db, monkeypatch, day, count, end):
    grouped_calls, single_calls = [], []
    monkeypatch.setattr(charts.extended, "fetch_watchlist_day_bars", _day_provider(grouped_calls))
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", _provider(single_calls))
    payload = charts.load_stock_session_chart(db, "AAPL", session="all", session_date=day, now=NOW)
    assert payload["market_session"] == "all"
    assert payload["session_starts_at"] == f"{day}T04:00:00-05:00"
    assert payload["session_ends_at"] == f"{day}T{end}:00-05:00"
    assert payload["as_of_at"] == payload["session_ends_at"]
    assert [segment["market_session"] for segment in payload["segments"]] == ["pre", "regular", "post"]
    assert all(segment["status"] == "available" for segment in payload["segments"])
    assert len(payload["bars"]) == len({bar["timestamp"] for bar in payload["bars"]}) == count
    assert [bar["timestamp"] for bar in payload["bars"]] == sorted(bar["timestamp"] for bar in payload["bars"])
    assert not any(bar["session_break"] for bar in payload["bars"])
    assert payload["source"] == "Yahoo Finance"
    assert payload["mixed_price_basis"] is False
    assert grouped_calls == [("AAPL", ("premarket", "regular", "postmarket"))]

    DatabaseManager.reset_instance()
    reloaded = DatabaseManager.get_instance()
    single = charts.load_stock_session_chart(reloaded, "AAPL.US", session="post", session_date=day, now=NOW)
    assert single["price_cache"] == "reused"
    assert len(single["bars"]) == 48
    assert not single_calls


def test_full_day_report_api_excludes_later_bars_and_never_requests_a_future_phase(db, monkeypatch):
    calls = []
    monkeypatch.setattr(charts.extended, "fetch_watchlist_day_bars", _day_provider(calls))
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", _provider([]))
    monkeypatch.setattr(charts, "_now", lambda: NOW)
    app = FastAPI()
    app.include_router(history.router, prefix="/api/v1/history")
    app.include_router(stocks.router, prefix="/api/v1/stocks")
    app.dependency_overrides[get_database_manager] = lambda: db
    record = _record(db, _stamp(12, 7))
    with TestClient(app) as client:
        report = client.get(f"/api/v1/history/{record}/technical-chart", params={"interval": "5m", "session": "all"})
        assert report.status_code == 200
        body = report.json()
        assert body["report_id"] == record
        assert body["market_session"] == "all"
        assert body["status"] == "available"
        assert body["as_of_at"] == "2026-12-04T12:05:00-05:00"
        assert body["bars"][-1]["ended_at"] == body["as_of_at"]
        assert all(bar["market_session"] != "post" for bar in body["bars"])
        assert body["segments"][-1]["reason"] == "session_not_started"
        assert body["segments"][-1]["as_of_at"] is None
        assert calls == [("AAPL", ("premarket", "regular"))]
        weekend = client.get("/api/v1/stocks/watchlist/session-chart", params={"code": "AAPL", "session": "all", "session_date": "2026-12-05"})
        assert weekend.json()["reason"] == "non_trading_day"
        undated = client.get("/api/v1/stocks/watchlist/session-chart", params={"code": "AAPL", "session": "all"})
        assert undated.status_code == 200
        assert undated.json()["session_date"] == str(DAY)
        assert undated.json()["bars"][-1]["market_session"] == "post"


def test_full_day_keeps_complete_pre_market_visible_while_regular_refresh_is_pending(db, monkeypatch):
    calls = []
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", _provider(calls))
    charts.load_stock_session_chart(db, "AAPL", session="pre", now=_stamp(9, 31))
    started, released = Event(), Event()
    delegate = _provider(calls)

    def slow(*args, **kwargs):
        started.set()
        return delegate(*args, **kwargs) if released.wait(3) else {}

    monkeypatch.setattr(charts, "_DAY_WAIT_SECONDS", .02)
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", slow)
    try:
        pending = charts.load_stock_session_chart(db, "AAPL", session="all", now=_stamp(10, 6))
        assert started.wait(2)
        assert pending["reason"] == "provider_pending"
        assert pending["segments"][0]["status"] == "available"
        assert len(pending["bars"]) == 66
        assert pending["segments"][1]["reason"] == "provider_pending"
        assert pending["segments"][2]["reason"] == "session_not_started"
        assert charts.load_stock_session_chart(db, "AAPL", session="all", now=_stamp(10, 6))["reason"] == "provider_pending"
    finally:
        released.set()
    with charts._LOCK:
        future, = list(charts._JOBS.values())
    future.result(timeout=3)
    ready = charts.load_stock_session_chart(db, "AAPL", session="all", now=_stamp(10, 6))
    assert ready["status"] == "available"
    assert ready["bars"][-1]["market_session"] == "regular"
    assert [call[1] for call in calls] == ["premarket", "regular"]


def test_full_day_labels_mixed_adjustment_and_never_connects_the_two_scales(db, monkeypatch):
    monkeypatch.setattr(charts.extended, "fetch_watchlist_day_bars", _day_provider([], alternate_phase="postmarket"))
    complete = charts.load_stock_session_chart(db, "AAPL", session="all", now=NOW)
    assert complete["mixed_price_basis"] is True
    assert complete["source"] is complete["price_basis"] is None
    assert [segment["price_basis"] for segment in complete["segments"]] == ["provider_adjusted", "provider_adjusted", "unadjusted"]
    first_post = next(bar for bar in complete["bars"] if bar["market_session"] == "post")
    assert first_post["timestamp"] == "2026-12-04T16:00:00-05:00"
    assert first_post["session_break"]


def test_full_day_database_lease_prevents_a_concurrent_phase_worker_from_refetching(db, monkeypatch, request):
    started, released = Event(), Event()
    calls = []
    provider = _day_provider(calls)

    def slow(*args, **kwargs):
        started.set()
        if not released.wait(15):
            pytest.fail("The test did not release its chart provider")
        return provider(*args, **kwargs)

    def unexpected(*args, **kwargs):
        pytest.fail("A different handler already holds the symbol and date lease")

    monkeypatch.setattr(charts, "_DAY_WAIT_SECONDS", .02)
    monkeypatch.setattr(charts.extended, "fetch_watchlist_day_bars", slow)
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", unexpected)
    try:
        first = charts.load_stock_session_chart(db, "AAPL", session="all", session_date=DAY, now=NOW)
        assert started.wait(5)
        assert first["reason"] == "provider_pending"
        with charts._LOCK:
            owner = charts._JOBS[(db, "AAPL", DAY)]
        # A second engine models another process without disposing the
        # first worker's engine while it is about to publish the cache.
        peer = object.__new__(DatabaseManager)
        peer._initialize_database(db._db_url, is_candidate=True)
        request.addfinalizer(peer._engine.dispose)
        assert peer is not db
        second = charts.load_stock_session_chart(peer, "AAPL", session="post", session_date=DAY, now=NOW)
        assert second["reason"] == "provider_pending"
    finally:
        released.set()
    edition, pending = owner.result(timeout=10)["postmarket"]
    assert edition and len(edition.bars) == 48 and not pending
    ready = charts.load_stock_session_chart(peer, "AAPL", session="post", session_date=DAY, now=NOW)
    assert ready.get("price_cache") == "reused", ready
    assert len(calls) == 1


def test_provider_pending_does_not_duplicate_or_discard_shared_fetch(db, monkeypatch):
    calls = []
    started, released = Event(), Event()
    provider = _provider(calls)

    def slow(*args, **kwargs):
        started.set()
        if not released.wait(3):
            return {}
        return provider(*args, **kwargs)

    monkeypatch.setattr(charts, "_WAIT_SECONDS", .02)
    monkeypatch.setattr(charts.extended, "fetch_watchlist_session_bars", slow)
    try:
        first = charts.load_stock_session_chart(db, "AAPL", session_date=DAY, now=NOW)
        assert started.wait(2)
        assert first["reason"] == "provider_pending"
        assert charts.load_stock_session_chart(db, "AAPL", session_date=DAY, now=NOW)["reason"] == "provider_pending"
    finally:
        released.set()
    with charts._LOCK:
        future, = list(charts._JOBS.values())
    future.result(timeout=3)
    assert len(calls) == 1
    ready = charts.load_stock_session_chart(db, "AAPL", session_date=DAY, now=NOW)
    assert ready["status"] == "available"
    assert ready["price_cache"] == "reused"
