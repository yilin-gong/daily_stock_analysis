"""Report-anchored chart and indicator regressions with real exchange sessions."""

import json
from concurrent.futures import Future
from datetime import date, datetime, timedelta, timezone
from math import sqrt
from threading import Event
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text, update

from api.deps import get_database_manager
from api.v1.endpoints.history import router
from api.v1.schemas.history import ReportTechnicalChart
from src.config import Config
from src.core.trading_calendar import get_trading_dates
from src.services import report_chart_price_cache as durables
from src.services import report_hourly_chart as hourly
from src.services import report_technical_chart as charts
from src.services.us_chart_archive import read_us_chart_bars
from src.storage import AnalysisHistory, DatabaseManager, ReportChartPriceWindow, StockDaily


EARLY_CLOSE = date(2026, 11, 27)
PREVIOUS_CLOSE = date(2026, 11, 25)
BEFORE_CLOSE = "2026-11-27T12:59:00-05:00"
AFTER_CLOSE = "2026-11-27T13:01:00-05:00"


@pytest.fixture
def db(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.touch()
    monkeypatch.setenv("ENV_FILE", str(env_file))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "report.sqlite"))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    try:
        yield DatabaseManager.get_instance()
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def _price_rows(market="us", through=EARLY_CLOSE):
    dates = get_trading_dates(market, through - timedelta(days=395), through)
    return pd.DataFrame([
        {
            "date": label.date(), "open": 100 + i / 20, "high": 102 + i / 20,
            "low": 99 + i / 20, "close": 101 + i / 20, "volume": 1000 + (i % 10) * 10,
        }
        for i, label in enumerate(dates)
    ])


def _report(db, *, code="AAPL", phase_time=BEFORE_CLOSE, market="us", report_type="detailed", frozen=None):
    summary = {
        "phase": "intraday", "market": market,
        "market_local_time": phase_time, "effective_daily_bar_date": EARLY_CLOSE.isoformat(),
    }
    context = {"market_phase_summary": summary}
    if frozen is not None:
        context["technical_chart_snapshot"] = frozen
    with db.get_session() as session:
        record = AnalysisHistory(
            code=code, query_id="shared-running-task", report_type=report_type, context_snapshot=json.dumps(context),
            created_at=datetime(2026, 11, 27, 18, 5),
        )
        session.add(record)
        session.commit()
        return record.id


def test_freezes_regular_bars_and_all_indicator_groups_to_report(db, monkeypatch):
    rows = _price_rows()
    db.save_daily_data(rows, "AAPL", "YfinanceFetcher")
    summary = {
        "market": "us", "market_local_time": BEFORE_CLOSE, "effective_daily_bar_date": EARLY_CLOSE.isoformat(),
    }
    snapshot = charts.capture_report_technical_chart(stock_code="AAPL", market_phase_summary=summary, db_manager=db)
    assert snapshot["as_of_session"] == PREVIOUS_CLOSE.isoformat()
    original_close = snapshot["bars"][-1][4]
    record_id = _report(db, frozen=snapshot)
    second_id = _report(db, code="MSFT", phase_time=AFTER_CLOSE)
    assert second_id != record_id
    db.save_daily_data(rows.assign(close=1000, high=1010), "AAPL", "YfinanceFetcher")

    def unavailable_provider(*_):
        pytest.fail("An adequate frozen report must not query a provider")

    monkeypatch.setattr(charts, "_provider_window", unavailable_provider)
    loaded = ReportTechnicalChart.model_validate(charts.load_report_technical_chart(db, record_id))
    assert loaded.report_id == record_id
    assert loaded.stock_code == "AAPL"
    assert loaded.report_at.utcoffset() == timedelta(hours=-5)
    assert loaded.as_of_session == PREVIOUS_CLOSE
    assert loaded.data_mode == "report_snapshot"
    assert loaded.price_basis == "provider_adjusted"
    assert loaded.status == "available"
    assert len(loaded.bars) == len(loaded.momentum_indicators.points) == 60
    assert loaded.bars[-1].date == PREVIOUS_CLOSE
    assert loaded.bars[-1].close == original_close
    assert loaded.bars[-1].supertrend is not None
    assert loaded.bars[-1].ai_score is not None
    latest = loaded.bars[-1]
    assert latest.ema20 == pytest.approx(original_close - 0.475)
    assert latest.ema50 == pytest.approx(original_close - 1.225)
    eod_stddev = 0.05 * sqrt((20**2 - 1) / 12)
    assert latest.bb_middle == pytest.approx(original_close - 0.475)
    assert latest.bb_upper == pytest.approx(latest.bb_middle + 2 * eod_stddev)
    assert latest.bb_lower == pytest.approx(latest.bb_middle - 2 * eod_stddev)
    assert latest.macd == pytest.approx(0.35)
    assert latest.macd_signal == pytest.approx(0.35)
    assert latest.macd_histogram == pytest.approx(0.0)
    assert latest.volume_sma20 == pytest.approx(1045)
    assert latest.session_break is False
    point = loaded.momentum_indicators.points[-1]
    assert point.date == PREVIOUS_CLOSE
    assert point.squeeze_state in {"on", "off", "neutral"}
    assert all(value is not None for value in (point.momentum, point.tsi, point.rsi))


def test_session_break_survives_visible_slice_and_ignores_exchange_holidays():
    calendar = tuple(
        label.date() for label in get_trading_dates("us", date(2026, 11, 23), date(2026, 11, 27))
    )
    assert calendar == (date(2026, 11, 23), date(2026, 11, 24), PREVIOUS_CLOSE, EARLY_CLOSE)
    bars = [
        {"date": day.isoformat(), "open": 10, "high": 12, "low": 9, "close": 11, "volume": 100}
        for day in (calendar[0], PREVIOUS_CLOSE, EARLY_CLOSE)
    ]
    result = charts._indicators(bars, calendar, limit=2)
    actual = result["bars"]
    assert [(bar["date"], bar["session_break"]) for bar in actual] == [
        (PREVIOUS_CLOSE.isoformat(), True), (EARLY_CLOSE.isoformat(), False),
    ]
    assert actual[0]["ema20"] is None
    assert actual[1]["macd_histogram"] is None


def test_technical_chart_dto_accepts_saved_clients_without_overlay_fields():
    report = ReportTechnicalChart.model_validate({
        "report_id": 2,
        "stock_code": "AAPL",
        "status": "available",
        "bars": [{"date": "2026-11-25", "open": 10, "high": 12, "low": 9, "close": 11}],
        "indicators": {"supertrend": {"length": 10}, "older_vendor_settings": {"version": 1}},
    })
    assert report.bars[0].ema20 is None
    assert report.bars[0].session_break is None
    assert report.indicators["older_vendor_settings"] == {"version": 1}


def test_provider_reconstruction_keeps_only_chosen_report_sessions(db, monkeypatch):
    record_id = _report(db, phase_time=AFTER_CLOSE)
    rows = _price_rows()

    async def no_alpaca(*_):
        return []

    def history(**options):
        assert options["end"] == "2026-11-28"
        assert options["auto_adjust"] is True
        assert options["actions"] is True
        frame = rows.rename(columns={key: key.capitalize() for key in ("open", "high", "low", "close", "volume")})
        frame = frame.set_index("date").assign(**{"Stock Splits": 0})
        frame.loc[date(2026, 11, 30)] = [500.0, 505.0, 499.0, 504.0, 1000.0, 0]
        return frame

    monkeypatch.setattr(charts, "_alpaca_rows", no_alpaca)
    monkeypatch.setattr("yfinance.Ticker", lambda code: type("Ticker", (), {"history": staticmethod(history)})())
    monkeypatch.setattr(
        charts, "_provider_window", lambda identity, anchor, **_: (charts._download_window(identity, anchor), False),
    )
    result = charts.load_report_technical_chart(db, record_id)
    assert result["as_of_session"] == EARLY_CLOSE.isoformat()
    assert result["bars"][-1]["date"] == EARLY_CLOSE.isoformat()
    assert result["data_mode"] == "provider_reconstruction"
    assert result["source"] == "Yahoo Finance"
    assert result["price_basis"] == "provider_adjusted"
    assert result["bars"][-1]["ai_score"] is not None


@pytest.mark.parametrize("split", [4, None])
def test_yahoo_report_archives_only_share_volume_after_the_last_unverified_action(db, monkeypatch, split):
    record_id = _report(db, phase_time=AFTER_CLOSE)
    raw = _price_rows().set_index("date")
    frame = raw.rename(columns=str.capitalize).assign(**{"Stock Splits": 0.0})
    frame.loc[PREVIOUS_CLOSE, "Stock Splits"] = split

    async def no_alpaca(*_):
        return []

    def history(**options):
        assert options["actions"] is True
        return frame

    monkeypatch.setattr(charts, "_alpaca_rows", no_alpaca)
    monkeypatch.setattr("yfinance.Ticker", lambda code: SimpleNamespace(history=history))
    result = charts.load_report_technical_chart(db, record_id)
    previous, latest = result["bars"][-2:]
    assert previous["date"] == PREVIOUS_CLOSE.isoformat() and previous["volume"] is None
    assert latest["date"] == EARLY_CLOSE.isoformat() and latest["volume"] == raw.loc[EARLY_CLOSE, "volume"]
    archived = read_us_chart_bars(db, "AAPL", "1d", PREVIOUS_CLOSE, EARLY_CLOSE)
    assert [(bar.session, bar.volume) for bar in archived] == [(PREVIOUS_CLOSE, None), (EARLY_CLOSE, latest["volume"])]


def test_legacy_database_does_not_use_post_report_revisions_or_partials(db, monkeypatch):
    record_id = _report(db, phase_time=AFTER_CLOSE)
    rows = _price_rows()
    db.save_daily_data(rows, "AAPL", "YfinanceFetcher")
    with db.get_session() as session:
        session.execute(update(StockDaily).where(StockDaily.code == "AAPL").values(
            updated_at=datetime(2026, 11, 27, 16, 0, tzinfo=timezone.utc).astimezone().replace(tzinfo=None),
        ))
        session.execute(update(StockDaily).where(StockDaily.date == PREVIOUS_CLOSE).values(
            updated_at=datetime(2026, 12, 1, 12, 0),
        ))
        session.commit()
    monkeypatch.setattr(charts, "_provider_window", lambda *_, **__: (None, False))
    result = charts.load_report_technical_chart(db, record_id)
    assert result["as_of_session"] == EARLY_CLOSE.isoformat()
    assert result["data_mode"] == "local_reconstruction"
    assert result["status"] == "partial"
    assert result["reason"] == "missing_sessions"
    assert all(bar["date"] not in {EARLY_CLOSE.isoformat(), PREVIOUS_CLOSE.isoformat()} for bar in result["bars"])


def test_endpoint_uses_only_numeric_saved_report_ids_and_rejects_wrong_scope(db, monkeypatch):
    review_id = _report(db, code="MARKET", report_type="market_review")
    mismatch_id = _report(db, code="7203.T", market="us")
    no_clock_id = _report(db, phase_time=None)
    failed_id = _report(db)
    with db.get_session() as session:
        session.get(AnalysisHistory, failed_id).raw_result = '{"success": false}'
        session.commit()
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/history")
    app.dependency_overrides[get_database_manager] = lambda: db

    def unexpected(*_):
        pytest.fail("An unknown report, missing time, or wrong market must not fetch data")

    monkeypatch.setattr(charts, "_provider_window", unexpected)
    with TestClient(app) as client:
        assert client.get("/api/v1/history/9999/technical-chart").status_code == 404
        assert client.get("/api/v1/history/shared-running-task/technical-chart").status_code == 422
        assert client.get(f"/api/v1/history/{review_id}/technical-chart?limit=500").status_code == 422
        for report_id, reason in [
            (review_id, "unsupported_asset"), (mismatch_id, "invalid_report_identity"), (no_clock_id, "missing_report_time"),
            (failed_id, "report_failed"),
        ]:
            response = client.get(f"/api/v1/history/{report_id}/technical-chart")
            assert response.status_code == 200
            body = response.json()
            assert body["report_id"] == report_id
            assert body["status"] == "unavailable"
            assert body["reason"] == reason
            assert body["bars"] == []


def test_detail_keeps_compact_candles_in_storage_and_off_general_api(db, monkeypatch):
    db.save_daily_data(_price_rows(), "AAPL", "YfinanceFetcher")
    snapshot = charts.capture_report_technical_chart(
        stock_code="AAPL", db_manager=db,
        market_phase_summary={"market": "us", "market_local_time": BEFORE_CLOSE},
    )
    assert isinstance(snapshot["bars"][-1], list)
    assert len(snapshot["bars"][-1]) == 6
    record_id = _report(db, frozen=snapshot)
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/history")
    app.dependency_overrides[get_database_manager] = lambda: db
    with TestClient(app) as client:
        raw = client.get(f"/api/v1/history/{record_id}")
        assert raw.status_code == 200, raw.text
        assert "technical_chart_snapshot" not in raw.json()["details"]["context_snapshot"]
        chart = client.get(f"/api/v1/history/{record_id}/technical-chart")
        assert chart.status_code == 200
        payload = chart.json()
        assert payload["data_mode"] == "report_snapshot"
        assert payload["indicators"]["ema"] == {"periods": [20, 50], "average": "ema_sma_seed"}
        assert payload["indicators"]["bollinger"] == {
            "period": 20, "stddev_multiplier": 2.0, "middle_average": "sma", "stddev": "population",
        }
        assert payload["indicators"]["macd"] == {
            "fast_period": 12, "slow_period": 26, "signal_period": 9, "average": "ema_sma_seed",
            "histogram": "dif_minus_dea",
        }
        assert payload["indicators"]["volume_sma"] == {"period": 20, "average": "sma"}
        assert payload["bars"][-1]["ema20"] is not None
        assert "ema20" not in payload["momentum_indicators"]["points"][-1]
    assert json.loads(db.get_analysis_history_by_id(record_id).context_snapshot)[charts.SNAPSHOT_KEY] == snapshot


def _hourly_edition(slots, *, omit=None):
    raw = []
    for index, slot in enumerate(slots):
        if slot.start == omit:
            continue
        close = 100 + index
        raw.append((slot.start, {
            "open": close - 1, "high": close + 2, "low": close - 2, "close": close, "volume": 1000,
        }))
    # An in-progress next slot can have a provider row but is never a candle.
    raw.append((slots[-1].end, {"open": 999, "high": 999, "low": 999, "close": 999, "volume": 10}))
    return hourly._Edition(hourly._bars(raw, slots), "Yahoo Finance", slots[-1].end, slots[-1].end)


def test_saved_hourly_route_keeps_daily_default_and_clips_at_actual_close(db, monkeypatch):
    db.save_daily_data(_price_rows(), "AAPL", "YfinanceFetcher")
    snapshot = charts.capture_report_technical_chart(
        stock_code="AAPL", db_manager=db,
        market_phase_summary={"market": "us", "market_local_time": BEFORE_CLOSE},
    )
    before = _report(db, frozen=snapshot)
    after = _report(db, phase_time=AFTER_CLOSE)
    unsupported = _report(db, code="MARKET", report_type="market_review")
    calls = []

    def resolve(_, symbol, slots, _now):
        calls.append((symbol, slots[-1].end))
        return _hourly_edition(slots), False

    monkeypatch.setattr(hourly, "_resolve", resolve)
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/history")
    app.dependency_overrides[get_database_manager] = lambda: db
    path = f"/api/v1/history/{before}/technical-chart"
    with TestClient(app) as client:
        daily = client.get(path).json()
        assert daily == client.get(path, params={"interval": "1d"}).json()
        assert daily["interval"] == "1d"
        assert daily["as_of_session"] == PREVIOUS_CLOSE.isoformat()
        assert not calls
        assert client.get(path, params={"interval": "30m"}).status_code == 422
        assert client.get(path, params={"interval": "1h", "limit": 19}).status_code == 422
        assert client.get("/api/v1/history/9999/technical-chart", params={"interval": "1h"}).status_code == 404
        empty = client.get(f"/api/v1/history/{unsupported}/technical-chart", params={"interval": "1h"}).json()
        assert (empty["status"], empty["reason"], empty["bars"]) == ("unavailable", "unsupported_asset", [])
        assert not calls

        params = {"interval": "1h", "limit": 20}
        response = client.get(path, params=params)
        assert response.status_code == 200, response.text
        before_data = response.json()
        after_data = client.get(f"/api/v1/history/{after}/technical-chart", params=params).json()
    assert len(calls) == 2
    assert before_data["report_id"] == before
    assert before_data["interval"] == "1h"
    assert before_data["market"] == "us"
    assert before_data["session_timezone"] == "America/New_York"
    assert before_data["status"] == "available"
    assert before_data["as_of_at"] == "2026-11-27T12:30:00-05:00"
    assert before_data["bars"][-1]["timestamp"] == "2026-11-27T11:30:00-05:00"
    assert not before_data["bars"][-1]["shortened"]
    assert after_data["report_id"] == after
    assert after_data["as_of_at"] == "2026-11-27T13:00:00-05:00"
    assert after_data["bars"][-1]["timestamp"] == "2026-11-27T12:30:00-05:00"
    assert after_data["bars"][-1]["shortened"]
    assert all(bar["close"] != 999 for bar in before_data["bars"] + after_data["bars"])

    bars = before_data["bars"]
    last = bars[-1]
    points = before_data["momentum_indicators"]["points"]
    assert len(bars) == len(points) == 20
    assert [(bar["date"], bar["timestamp"]) for bar in bars] == [
        (point["date"], point["timestamp"]) for point in points
    ]
    assert len({bar["date"] for bar in bars}) < len(bars)
    assert not any(bar["session_break"] for bar in bars)
    assert last["ema20"] == pytest.approx(sum(bar["close"] for bar in bars) / len(bars))
    assert last["ema50"] is not None
    assert last["bb_upper"] > last["bb_lower"]
    assert last["macd"] == pytest.approx(7.0)
    assert last["volume_sma20"] == 1000
    assert last["ai_score"] is not None
    assert points[-1]["tsi"] == pytest.approx(100)
    assert points[-1]["rsi"] == pytest.approx(100)
    assert points[-1]["squeeze_state"] is not None


def test_hourly_indicators_reset_at_an_omitted_exchange_slot(db, monkeypatch):
    record_id = _report(db)

    def resolve(_, _symbol, slots, _now):
        return _hourly_edition(slots, omit=slots[-5].start), False

    monkeypatch.setattr(hourly, "_resolve", resolve)
    chart = charts.load_report_technical_chart(db, record_id, interval="1h", limit=20)
    assert chart["status"] == "partial"
    assert chart["reason"] == "missing_sessions"
    assert chart["bars"][-5]["ema20"] is not None
    assert chart["bars"][-4]["session_break"]
    assert len([bar for bar in chart["bars"] if bar["session_break"]]) == 1
    for bar, point in zip(chart["bars"][-4:], chart["momentum_indicators"]["points"][-4:], strict=True):
        assert bar["timestamp"] == point["timestamp"]
        assert bar["ema20"] is bar["supertrend"] is bar["macd"] is None
        assert point["squeeze_state"] is point["tsi"] is point["rsi"] is None


def test_provider_failure_cooldown_allows_retry_and_coalesces_active_fetch(monkeypatch):
    scheduled = []

    def submit(*_):
        job = Future()
        scheduled.append(job)
        return job

    monkeypatch.setattr(charts, "_FETCHES", {})
    monkeypatch.setattr(charts, "_FETCH_POOL", SimpleNamespace(submit=submit))
    monkeypatch.setattr(charts, "_FETCH_TIMEOUT_SECONDS", 0)
    now = [10.0]
    monkeypatch.setattr(charts, "monotonic", lambda: now[0])
    anchor = charts._anchor("us", datetime.fromisoformat(AFTER_CLOSE), None)
    identity = charts._identity("AAPL", "us")
    assert charts._provider_window(identity, anchor) == (None, True)
    assert charts._provider_window(identity, anchor) == (None, True)
    assert len(scheduled) == 1
    scheduled[0].set_result(charts._ProviderResolution(None, retry_soon=True))
    now[0] += 4
    assert charts._provider_window(identity, anchor) == (None, False)
    assert len(scheduled) == 1
    now[0] += 2
    assert charts._provider_window(identity, anchor) == (None, True)
    assert len(scheduled) == 2
    confirmed = charts._Window([], "fixture", "unadjusted", "provider_reconstruction")
    scheduled[1].set_result(charts._ProviderResolution(confirmed))
    now[0] += 20
    assert charts._provider_window(identity, anchor) == (confirmed, False)
    assert len(scheduled) == 2


def _provider_prices(anchor, *, value=100, size=None):
    dates = anchor.sessions if size is None else anchor.sessions[-size:]
    return charts._Window(
        [
            {
                "date": day.isoformat(), "open": value, "high": value + 2,
                "low": value - 1, "close": value + 1, "volume": 1000,
            }
            for day in dates
        ],
        "Yahoo Finance", "provider_adjusted", "provider_reconstruction",
    )


def test_saved_prices_survive_restart_and_reuse_across_aliases_and_limits(db, monkeypatch):
    monkeypatch.setattr(charts, "_FETCHES", {})
    calls = []

    def download(identity, anchor):
        calls.append((identity.normalized_code, anchor.session))
        return _provider_prices(anchor, value=120 if identity.normalized_code == "MSFT" else 100)

    monkeypatch.setattr(charts, "_download_window", download)
    first = _report(db, code="AAPL", phase_time=AFTER_CLOSE)
    same = _report(db, code="AAPL.US", phase_time="2026-11-27T13:06:00-05:00")
    other_day = _report(db, code="AAPL", phase_time=BEFORE_CLOSE)
    another_symbol = _report(db, code="MSFT", phase_time=AFTER_CLOSE)

    saved = charts.load_report_technical_chart(db, first, limit=20)
    assert saved["price_cache"] == "saved"
    assert len(saved["bars"]) == 20
    assert saved["data_mode"] == "provider_reconstruction"
    with db.get_session() as session:
        record = session.get(AnalysisHistory, first)
        assert charts.SNAPSHOT_KEY not in json.loads(record.context_snapshot)
        assert session.query(StockDaily).count() == 0
        saved_window = session.query(ReportChartPriceWindow).filter(
            ~ReportChartPriceWindow.cache_key.startswith("us-bar-archive-v1:"),
        ).one()
        assert saved_window.expires_at is None
        stored_payload = json.loads(saved_window.payload)
        assert set(stored_payload) == {"key", "source", "price_basis", "bars"}
        assert len(stored_payload["bars"]) == charts._MAX_STORED_BARS
        assert all(len(price) == 6 for price in stored_payload["bars"])

    DatabaseManager.reset_instance()
    monkeypatch.setattr(charts, "_FETCHES", {})
    reopened = DatabaseManager.get_instance()
    same_view = charts.load_report_technical_chart(reopened, same, limit=120)
    first_view = charts.load_report_technical_chart(reopened, first, limit=60)
    assert same_view["stock_code"] == "AAPL.US"
    assert same_view["price_cache"] == first_view["price_cache"] == "reused"
    assert len(same_view["bars"]) == 120 and len(first_view["bars"]) == 60
    assert same_view["bars"][-20:] == saved["bars"]
    assert same_view["bars"][-1]["ema50"] == pytest.approx(101)
    assert same_view["bars"][-1]["bb_upper"] == pytest.approx(101)
    assert same_view["bars"][-1]["macd_histogram"] == pytest.approx(0)
    assert same_view["bars"][-1]["volume_sma20"] == pytest.approx(1000)
    assert calls == [("AAPL", EARLY_CLOSE)]

    prior_view = charts.load_report_technical_chart(reopened, other_day)
    detached = charts.load_report_technical_chart(reopened, another_symbol)
    assert prior_view["bars"][-1]["date"] == PREVIOUS_CLOSE.isoformat()
    assert prior_view["price_cache"] == "reused"
    assert detached["bars"][-1]["close"] == 121
    assert calls == [("AAPL", EARLY_CLOSE), ("MSFT", EARLY_CLOSE)]


def test_expired_partial_refresh_does_not_replace_a_better_window(db, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(charts, "_FETCHES", {})
    monkeypatch.setattr(charts, "monotonic", lambda: now[0])
    monkeypatch.setattr(durables, "time", lambda: now[0])
    samples = [40, 10, 238]
    calls = []

    def download(_identity, anchor):
        size = samples[len(calls)]
        calls.append(size)
        return _provider_prices(anchor, size=size)

    monkeypatch.setattr(charts, "_download_window", download)
    report_id = _report(db, phase_time=AFTER_CLOSE)
    first = charts.load_report_technical_chart(db, report_id)
    same = charts.load_report_technical_chart(db, report_id)
    assert first["status"] == "partial"
    assert first["price_cache"] == "saved"
    assert same["price_cache"] == "reused"
    assert len(same["bars"]) == 40 and calls == [40]

    now[0] += durables._PARTIAL_TTL_SECONDS + 1
    weaker = charts.load_report_technical_chart(db, report_id)
    assert weaker["price_cache"] == "reused"
    assert weaker["bars"] == same["bars"]
    assert calls == [40, 10]
    now[0] += durables._FAILED_REFRESH_COOLDOWN_SECONDS + 1
    replaced = charts.load_report_technical_chart(db, report_id)
    assert replaced["status"] == "available"
    assert replaced["price_cache"] == "saved"
    assert len(replaced["bars"]) == 60 and calls == [40, 10, 238]


def test_cold_worker_is_shared_and_finishes_persistence_after_http_wait(db, monkeypatch):
    monkeypatch.setattr(charts, "_FETCHES", {})
    monkeypatch.setattr(charts, "_FETCH_TIMEOUT_SECONDS", 0.04)
    called = Event()
    release_download = Event()
    calls = []

    def download(identity, anchor):
        calls.append(identity.normalized_code)
        called.set()
        assert release_download.wait(5)
        return _provider_prices(anchor)

    monkeypatch.setattr(charts, "_download_window", download)
    first = _report(db, phase_time=AFTER_CLOSE)
    second = _report(db, code="AAPL.US", phase_time=AFTER_CLOSE)
    try:
        initial = charts.load_report_technical_chart(db, first)
        assert initial["reason"] == "provider_pending"
        assert initial["price_cache"] is None
        assert called.wait(1)
        first_future = next(iter(charts._FETCHES.values()))[1]
        # An independent process does not share the first local Future.
        monkeypatch.setattr(charts, "_FETCHES", {})
        concurrent = charts.load_report_technical_chart(db, second)
        assert concurrent["reason"] == "provider_pending" and calls == ["AAPL"]
    finally:
        release_download.set()
    assert first_future.result(timeout=4).window.price_cache == "saved"
    reused = charts.load_report_technical_chart(db, second)
    assert reused["price_cache"] == "reused" and reused["status"] == "available"
    assert calls == ["AAPL"]


def test_scoped_cache_database_failure_falls_back_to_provider(db, tmp_path, monkeypatch):
    monkeypatch.setattr(charts, "_FETCHES", {})
    calls = []

    def download(_identity, anchor):
        calls.append(anchor.session)
        return _provider_prices(anchor, value=100 * len(calls))

    monkeypatch.setattr(charts, "_download_window", download)
    first = _report(db, phase_time=AFTER_CLOSE)
    assert charts.load_report_technical_chart(db, first)["price_cache"] == "saved"
    isolated = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'other-report.sqlite'}")
    second = _report(isolated, phase_time=AFTER_CLOSE)
    with isolated.get_session() as session:
        session.execute(text("DROP TABLE report_chart_price_windows"))
        session.commit()
    fallback = charts.load_report_technical_chart(isolated, second)
    assert fallback["status"] == "available"
    assert fallback["price_cache"] is None
    assert fallback["bars"][-1]["close"] == 201
    assert calls == [EARLY_CLOSE, EARLY_CLOSE]


def test_stolen_lease_cannot_overwrite_persisted_provider_edition(db, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(durables, "time", lambda: now[0])
    first = durables.claim_chart_prices(db, "test-key")
    assert first.token and durables.claim_chart_prices(db, "test-key").pending
    now[0] += durables._LEASE_SECONDS + 1
    second = durables.claim_chart_prices(db, "test-key")
    assert second.token and second.token != first.token
    assert not durables.finish_chart_prices(db, "test-key", first.token, payload="obsolete", complete=True)
    assert durables.finish_chart_prices(db, "test-key", second.token, payload="complete", complete=True)
    now[0] += 365 * 24 * 3600
    assert durables.read_chart_prices(db, "test-key").payload == "complete"
    assert durables.claim_chart_prices(db, "test-key").cached.is_fresh()
