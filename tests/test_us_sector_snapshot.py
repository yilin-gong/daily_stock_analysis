"""Regression coverage for the closed-session U.S. sector monitor."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Event
from types import ModuleType
from zoneinfo import ZoneInfo

from fastapi import FastAPI
from fastapi.testclient import TestClient as ApiClient

from api.app import create_app
from api.v1.endpoints import market
from src.services import us_sector_snapshot as sectors


def eastern(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=ZoneInfo("America/New_York"))


def price_batch(window, previous=100.0, latest=101.0):
    return {symbol: {window.previous: previous, window.latest: latest} for symbol in sectors._SYMBOLS}


def test_uses_the_last_two_completed_sessions_across_thanksgiving(monkeypatch, tmp_path):
    path = tmp_path / "sectors.json"
    monkeypatch.setattr(sectors, "_cache_path", lambda: path)
    requests = []

    def fetch(window):
        requests.append(window)
        return price_batch(window)

    monkeypatch.setattr(sectors, "_fetch_alpaca", fetch)
    monkeypatch.setattr(sectors, "_fetch_yahoo", lambda *_: {})

    open_market = sectors.get_us_sector_snapshot(eastern(27, 12, 59))
    assert open_market["previous_session_date"] == "2026-11-24"
    assert open_market["as_of_date"] == "2026-11-25"

    waiting = sectors.get_us_sector_snapshot(eastern(27, 13, 10))
    assert waiting["as_of_date"] == "2026-11-27"
    assert waiting["reason"] == "awaiting_daily_bars"
    assert len(requests) == 1

    closed = sectors.get_us_sector_snapshot(eastern(27, 13, 20))
    assert closed["as_of"] == "2026-11-27T13:00:00-05:00"
    assert closed["as_of_date"] == "2026-11-27"
    assert closed["previous_session_date"] == "2026-11-25"
    assert closed["provider"] == "alpaca_sip"
    assert len(closed["sectors"]) == 11
    assert all(row["change_pct"] == 1.0 for row in closed["sectors"])
    assert len(requests) == 2

    monkeypatch.setattr(sectors, "_memo", None)  # A different serving process reads the shared cache.
    assert sectors.get_us_sector_snapshot(eastern(28, 12)) == closed
    assert len(requests) == 2


def test_partial_sources_require_same_provider_and_exact_dates(monkeypatch, tmp_path):
    monkeypatch.setattr(sectors, "_cache_path", lambda: tmp_path / "sectors.json")

    def alpaca(window):
        return {"XLK": {window.previous: 100.0, window.latest: 100.0}, "XLV": {window.previous: 100.0}}

    requested = []

    def yahoo(symbols, window):
        requested.append(symbols)
        return {
            "XLE": {window.previous: 100.0, window.latest: 103.0},
            "XLV": {window.latest: 102.0},  # A pair cannot mix feeds.
            "XLF": {window.previous - timedelta(days=1): 100.0, window.latest: 105.0},
        }

    monkeypatch.setattr(sectors, "_fetch_alpaca", alpaca)
    monkeypatch.setattr(sectors, "_fetch_yahoo", yahoo)
    result = sectors.get_us_sector_snapshot(eastern(27, 15))
    rows = {row["symbol"]: row for row in result["sectors"]}

    assert result["status"] == "partial"
    assert result["provider"] == "mixed"
    assert result["reason"] == "partial_daily_bars"
    assert len(requested[0]) == 10 and "XLK" not in requested[0]
    assert rows["XLK"]["change_pct"] == 0
    assert rows["XLE"]["change_pct"] == 3.0 and rows["XLE"]["provider"] == "yfinance"
    assert rows["XLV"]["change_pct"] is None and rows["XLV"]["status"] == "missing"
    assert rows["XLF"]["change_pct"] is None and rows["XLF"]["status"] == "missing"
    assert len(result["missing_symbols"]) == 9


def test_coalesces_refresh_and_does_not_expose_mutable_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(sectors, "_cache_path", lambda: tmp_path / "sectors.json")
    started = Event()
    finish = Event()

    def alpaca(window):
        started.set()
        assert finish.wait(3)
        return price_batch(window)

    monkeypatch.setattr(sectors, "_fetch_alpaca", alpaca)
    with ThreadPoolExecutor(max_workers=1) as worker:
        in_flight = worker.submit(sectors.get_us_sector_snapshot, eastern(27, 15))
        try:
            assert started.wait(3)
            assert sectors.get_us_sector_snapshot(eastern(27, 15))["reason"] == "refresh_in_progress"
        finally:
            finish.set()
        snapshot = in_flight.result(timeout=3)

    assert snapshot["status"] == "ready"
    snapshot["sectors"][0]["change_pct"] = -999
    assert sectors.get_us_sector_snapshot(eastern(27, 15))["sectors"][0]["change_pct"] == 1.0


def test_alpaca_request_is_batched_split_adjusted_and_rejects_stale_dates(monkeypatch):
    window = sectors._completed_window(eastern(27, 15))
    requests = []

    async def read_page(client, url, params):
        requests.append((url, params, client.follow_redirects))
        return {
            "bars": {
                "XLK": [
                    {"t": "2026-11-24T05:00:00Z", "c": 190.0},
                    {"t": "2026-11-25T05:00:00Z", "c": 100.0},
                    {"t": "2026-11-27T05:00:00Z", "c": 101.0},
                ],
                "XLV": [
                    {"t": "2026-11-25T05:00:00Z", "c": 90.0},
                    {"t": "2026-11-27T05:00:00Z", "c": 91.0},
                    {"t": "2026-11-27T05:00:00Z", "c": 999.0},
                ],
            },
            "next_page_token": None,
        }

    monkeypatch.setattr(sectors, "_credentials", lambda: ("synthetic-key", "synthetic-secret"))
    monkeypatch.setattr(sectors, "_read_page", read_page)
    result = sectors._fetch_alpaca(window)
    assert result == {"XLK": {date(2026, 11, 25): 100.0, date(2026, 11, 27): 101.0}}
    assert len(requests) == 1
    url, params, redirects = requests[0]
    assert url == "https://data.alpaca.markets/v2/stocks/bars"
    assert len(params["symbols"].split(",")) == 11
    assert params["feed"] == "sip"
    assert params["adjustment"] == "split"
    assert params["end"] == "2026-11-27T18:00:00+00:00"
    assert redirects is False


def test_api_returns_schema_and_schedules_news_without_blocking(monkeypatch):
    window = sectors._completed_window(eastern(27, 15))
    monkeypatch.setattr(sectors, "_fetch_alpaca", price_batch)
    snapshot = sectors._refresh_snapshot(window, eastern(27, 15))
    monkeypatch.setattr(market, "get_us_sector_snapshot", lambda: snapshot)
    news_module = ModuleType("src.services.us_sector_news")
    calls = []
    refresh_complete = Event()

    def schedule(returned):
        calls.append((returned["as_of_date"], returned["previous_session_date"], returned["status"]) if returned else None)

    def read_cached_news(returned):
        news_status = "no_verified_news" if refresh_complete.is_set() else "pending"
        return {**returned, "sectors": [
            {**item, "news_status": news_status if item["status"] == "available" else "unavailable"}
            for item in returned["sectors"]
        ]}

    news_module.schedule_us_sector_news_refresh = schedule
    news_module.add_us_sector_news = read_cached_news
    monkeypatch.setitem(sys.modules, news_module.__name__, news_module)
    app = FastAPI()
    app.include_router(market.router, prefix="/api/v1/market")

    with ApiClient(app) as client:
        response = client.get("/api/v1/market/sectors", params={"market": "us"})
        invalid = client.get("/api/v1/market/sectors", params={"market": "cn"})
        assert not refresh_complete.is_set()
        refresh_complete.set()
        refreshed = client.get("/api/v1/market/sectors", params={"market": "us"})
        settling = sectors._blank_snapshot(window, "awaiting_daily_bars")
        monkeypatch.setattr(market, "get_us_sector_snapshot", lambda: settling)
        before_publish = client.get("/api/v1/market/sectors", params={"market": "us"})

    assert response.status_code == 200
    data = response.json()
    assert data["as_of_date"] == "2026-11-27"
    assert data["status"] == "ready"
    assert len(data["sectors"]) == 11
    assert data["sectors"][0]["name_zh"] == "通信服务"
    assert data["sectors"][0]["change_pct"] == 1.0
    assert data["sectors"][0]["news_status"] == "pending"
    assert data["sectors"][0]["news_evidence"] == []
    assert refreshed.json()["sectors"][0]["news_status"] == "no_verified_news"
    assert before_publish.json()["reason"] == "awaiting_daily_bars"
    assert before_publish.json()["sectors"][0]["news_status"] == "unavailable"
    assert calls == [("2026-11-27", "2026-11-25", "ready"), ("2026-11-27", "2026-11-25", "ready"), None]
    assert invalid.status_code == 422


def test_market_sector_static_api_contract_matches_runtime():
    spec_path = Path(__file__).resolve().parents[1] / "docs" / "architecture" / "api_spec.json"
    saved = json.loads(spec_path.read_text(encoding="utf-8"))
    runtime = create_app().openapi()
    assert saved["paths"]["/api/v1/market/sectors"] == runtime["paths"]["/api/v1/market/sectors"]
    for schema in ("MarketSectorSnapshot", "MarketSectorItem", "SectorNewsEvidence"):
        assert saved["components"]["schemas"][schema] == runtime["components"]["schemas"][schema]


def test_yahoo_partial_batch_retries_dropped_symbols_to_reach_ready(monkeypatch, tmp_path):
    monkeypatch.setattr(sectors, "_cache_path", lambda: tmp_path / "sectors.json")
    monkeypatch.setattr(sectors, "_fetch_alpaca", lambda _window: {})
    calls = []

    def fake_download(symbols, start, end):
        calls.append(tuple(symbols))
        if len(calls) == 1:
            return {
                symbol: {start: 100.0, end: 101.0}
                for symbol in symbols
                if symbol not in {"XLV", "XLRE"}
            }
        return {symbol: {start: 100.0, end: 102.0} for symbol in symbols}

    monkeypatch.setattr(sectors, "_download_us_close_history", fake_download)
    result = sectors.get_us_sector_snapshot(eastern(27, 15))

    assert result["status"] == "ready"
    assert result["missing_symbols"] == []
    assert len(calls) == 2
    assert set(calls[1]) == {"XLV", "XLRE"}
    rows = {row["symbol"]: row for row in result["sectors"]}
    assert rows["XLV"]["change_pct"] == 2.0
    assert rows["XLRE"]["change_pct"] == 2.0

