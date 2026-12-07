import json
from collections import OrderedDict
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient as ApiTestClient
import pytest

from api.v1.endpoints import stocks
from src.services import us_analyst_price_targets as targets


_NOW = datetime(2026, 12, 4, 18, tzinfo=timezone.utc)
_INFO = {
    "symbol": "BRK-B",
    "quoteType": "EQUITY",
    "market": "us_market",
    "currency": "USD",
    "financialCurrency": "CAD",
    "targetMeanPrice": 550,
    "targetMedianPrice": 548,
    "targetLowPrice": 510,
    "targetHighPrice": 590,
    "currentPrice": 517,
    "regularMarketTime": 1796403600,
    "numberOfAnalystOpinions": 29,
}


def test_provider_identity_currency_and_actual_target_fields():
    report = targets._from_yahoo("BRK.B", _INFO, _NOW)
    assert report.status == "ready"
    assert (report.mean, report.median, report.low, report.high) == (550, 548, 510, 590)
    assert report.currency == "USD"
    assert report.source == "yfinance"
    assert report.source_url == "https://finance.yahoo.com/quote/BRK-B/analysis/"
    assert report.fetched_at == report.checked_at == _NOW
    assert report.analyst_count is report.provider_as_of is None


def test_mean_only_data_and_no_false_instrument_facts():
    mean_only = {**_INFO, "currency": None, "targetMedianPrice": float("nan"), "targetLowPrice": None, "targetHighPrice": True}
    result = targets._from_yahoo("BRK.B", mean_only, _NOW)
    assert result.status == "ready" and result.mean == 550
    assert result.currency is result.median is result.low is result.high is None
    for changes in [
        {"symbol": "AAPL"},
        {"quoteType": None},
        {"market": "ca_market"},
        {"market": []},
        {"targetMeanPrice": 20},
    ]:
        rejected = targets._from_yahoo("BRK.B", {**_INFO, **changes}, _NOW)
        assert rejected.status == "unavailable" and rejected.reason == "unverified_targets"
        assert rejected.mean is None
    etf = targets._from_yahoo("BRK.B", {**_INFO, "quoteType": "ETF"}, _NOW)
    assert etf.status == "not_applicable" and etf.reason == "non_equity"
    assert etf.mean is etf.source is None


def test_recent_cache_coalesces_aliases_and_fails_stale_without_refreshing_fetched_time(monkeypatch):
    now = _NOW
    jobs = {}

    class Pool:
        def submit(self, function, code, path):
            assert function is targets._refresh
            assert path is None
            assert code not in jobs
            jobs[code] = Future()
            return jobs[code]

    monkeypatch.setattr(targets, "_now", lambda: now)
    monkeypatch.setattr(targets, "_POOL", Pool())
    monkeypatch.setattr(targets, "_CACHE", OrderedDict())
    monkeypatch.setattr(targets, "_ACTIVE", {})
    monkeypatch.setattr(targets, "_COOLDOWN_UNTIL", None)
    lookup = targets.get_us_analyst_price_targets
    assert lookup("HK00700").status == "not_applicable"
    assert lookup("BRK.B.US").status == "pending"
    assert lookup("brk-b").refresh_pending
    assert set(jobs) == {"BRK.B"}
    jobs.pop("BRK.B").set_result(targets._from_yahoo("BRK.B", _INFO, now))
    assert lookup("BRK.B").status == "ready"
    assert lookup("BRK.B").fetched_at == _NOW
    assert not jobs

    now += targets._CACHE_TTL
    warm = lookup("BRK.B")
    assert warm.status == "stale" and warm.refresh_pending
    jobs.pop("BRK.B").set_result(
        targets.AnalystPriceTargets("BRK.B", "unavailable", checked_at=now, reason="provider_rate_limited")
    )
    stale = lookup("BRK.B")
    assert stale.status == "stale" and stale.reason == "provider_rate_limited"
    assert stale.checked_at == now and stale.fetched_at == _NOW and stale.mean == 550
    assert not stale.refresh_pending
    assert lookup("AAPL").reason == "provider_rate_limited"
    assert not jobs

    now += timedelta(days=7)
    expired = lookup("BRK.B")
    assert expired.status == "pending" and expired.fetched_at is expired.mean is None


def test_partial_target_observation_survives_process_restart(tmp_path, monkeypatch):
    stamp = datetime.now(timezone.utc).replace(microsecond=0)
    calls = []
    config = SimpleNamespace(database_path=str(tmp_path / "scope.db"))
    alternate = SimpleNamespace(database_path=str(tmp_path / "other-scope.db"))

    class ImmediatePool:
        def submit(self, function, code, path):
            result = Future()
            result.set_result(function(code, path))
            return result

    def fetch(code):
        calls.append(code)
        return targets._from_yahoo(code, {
            "symbol": "BRK-B",
            "quoteType": "EQUITY",
            "targetMeanPrice": 540,
        }, stamp)

    monkeypatch.setattr(targets, "_now", lambda: stamp)
    monkeypatch.setattr(targets, "_POOL", ImmediatePool())
    monkeypatch.setattr(targets, "_lookup", fetch)
    monkeypatch.setattr(targets, "_CACHE", OrderedDict())
    monkeypatch.setattr(targets, "_ACTIVE", {})
    monkeypatch.setattr(targets, "_COOLDOWN_UNTIL", None)
    lookup = targets.get_us_analyst_price_targets
    assert lookup("HK00700", config=config).status == "not_applicable"
    assert list(tmp_path.iterdir()) == []
    assert lookup("BRK.B", config=config).status == "pending"
    # Clear process-local state before querying the worker again. SQLite is the only copy.
    targets._CACHE.clear()
    targets._ACTIVE.clear()
    saved = lookup("BRK-B", config=config)
    assert saved.status == "ready" and not saved.refresh_pending
    assert saved.mean == 540 and saved.median is None
    assert saved.fetched_at == saved.checked_at == stamp
    assert calls == ["BRK.B"]
    assert lookup("BRK.B", config=alternate).status == "pending"
    assert calls == ["BRK.B", "BRK.B"]


@pytest.fixture
def app():
    app = FastAPI()
    app.include_router(stocks.router, prefix="/api/v1/stocks", tags=["Stocks"])
    return app


def test_response_route_and_static_openapi_match(app, monkeypatch):
    path = "/api/v1/stocks/{stock_code}/analyst-price-targets"
    calls = []

    def fetch(code, *, config):
        assert config is app.dependency_overrides[stocks.get_config_dep]()
        calls.append(code)
        return targets._from_yahoo(code, _INFO, _NOW)

    config = SimpleNamespace(database_path="/unused/analyst-targets-test.db")
    app.dependency_overrides[stocks.get_config_dep] = lambda: config
    monkeypatch.setattr(stocks, "get_us_analyst_price_targets", fetch)
    client = ApiTestClient(app)
    response = client.get(path.replace("{stock_code}", "BRK-B"))
    assert response.status_code == 200 and calls == ["BRK.B"]
    assert response.json()["stock_code"] == "BRK.B"
    assert response.json()["fetched_at"] == "2026-12-04T18:00:00Z"
    assert response.json()["mean"] == 550 and response.json()["analyst_count"] is None
    assert client.get(path.replace("{stock_code}", "never-a-valid-code")).status_code == 400
    assert calls == ["BRK.B"]

    spec = json.loads((Path(__file__).resolve().parents[1] / "docs/architecture/api_spec.json").read_text(encoding="utf-8"))
    runtime = app.openapi()
    assert spec["paths"][path] == runtime["paths"][path]
    assert spec["components"]["schemas"]["AnalystPriceTargetsResponse"] == runtime["components"]["schemas"]["AnalystPriceTargetsResponse"]
