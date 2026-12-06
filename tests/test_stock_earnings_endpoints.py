"""HTTP integration for fiscal-period selection and immutable saved-report cutoffs."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.deps import get_config_dep, get_database_manager
from api.v1.endpoints import stock_earnings
from src.services.report_technical_chart import SNAPSHOT_KEY


@pytest.fixture
def stock_view(monkeypatch):
    observed_at = "2025-11-07T10:12:00-05:00"
    record = SimpleNamespace(
        code="BRK.B.US", report_type="detailed", context_snapshot={
            SNAPSHOT_KEY: {"stock_code": "BRK.B.US", "market": "us", "report_at": observed_at}
        }, raw_result={}, created_at=datetime(2025, 11, 8, tzinfo=timezone.utc),
    )
    seen = []
    quarter = {
        "period_start": "2025-06-30", "period_end": "2025-09-27", "fiscal_year": 2026, "fiscal_quarter": 1,
        "filing": {"accession": "0000000000-25-000001", "form": "10-Q", "filed": "2025-11-03",
                   "accepted_at": "2025-11-03T22:00:00Z", "url": "https://www.sec.gov/Archives/example.htm"},
        "metrics": {"revenue": 1000, "diluted_eps": None}, "metric_methods": {"revenue": "reported"},
        "metric_filings": {}, "comparisons": {"qoq": {}, "yoy": {}}, "currency": "USD",
    }

    def history(symbol, *, as_of, db_manager):
        seen.append(("history", symbol, as_of))
        return {"source": "sec_edgar", "cik": "0000000000", "status": "partial", "reason": "incomplete_metrics", "quarters": [quarter]}

    def call(symbol, **kwargs):
        seen.append(("call", symbol, kwargs))
        return {"status": "available", "fiscal_year": kwargs["fiscal_year"], "fiscal_quarter": kwargs["fiscal_quarter"],
                "source_kind": "full_transcript", "summary": [{"category": "guidance", "text": "Management expects growth."}]}

    app = FastAPI()
    app.include_router(stock_earnings.router, prefix="/api/v1/stocks")
    app.dependency_overrides[get_config_dep] = lambda: None
    app.dependency_overrides[get_database_manager] = lambda: SimpleNamespace(get_analysis_history_by_id=lambda i: record if i == 8 else None)
    monkeypatch.setattr(stock_earnings, "load_stock_earnings_history", history)
    def guidance(history, *, as_of):
        seen.append(("guidance", as_of))
        forecast = {"low": 940, "high": 1030, "basis": "reported", "currency": "USD",
                    "source_label": "Company release", "source_url": "https://example.org/company-outlook",
                    "known_by": "2025-06-23T21:00:00Z", "actual": 1000, "outcome": "within",
                    "actual_source_url": quarter["filing"]["url"]}
        return {**history, "quarters": [{**quarter, "issuer_guidance": {"revenue": forecast}}]}

    def expectations(history, *, symbol, as_of, db_manager, live, include_forward=False, config=None):
        assert seen[-2:] == [("history", symbol, as_of), ("guidance", as_of)]
        assert live == (as_of.year != 2025)
        consensus = {"basis": "reported", "currency": "USD", "source_label": "Analysts", "estimate": 980,
                     "source_url": "https://example.org/revenue", "known_by": "2025-11-05T21:00:00Z"}
        forward = [{"period_end": "2026-12-31", "period_end_basis": "provider", "estimates": {
            "revenue": {**consensus, "analyst_count": 15, "estimate_low": 930, "estimate_high": 1010},
        }}] if include_forward else []
        return {**history, "forward_estimates": forward, "expectations_pending": live,
                "quarters": [{**history["quarters"][0], "analyst_estimates": {"revenue": consensus},
            "expectations": {"eps": {
            "actual": 2, "estimate": 1.8, "delta": .2, "surprise_pct": 100 / 9, "outcome": "beat",
            "basis": "adjusted", "currency": "USD", "source_label": "Consensus provider",
            "source_url": "https://example.org/earnings", "known_by": "2025-11-05T21:00:00Z",
        }}}]}
    monkeypatch.setattr(stock_earnings, "attach_issuer_guidance", guidance)
    monkeypatch.setattr(stock_earnings, "add_earnings_expectations", expectations)
    monkeypatch.setattr(stock_earnings, "get_us_earnings_call", call)
    return TestClient(app), seen, record


def test_views_resolve_financial_period_and_capture_time_before_loading_call(stock_view):
    client, seen, _ = stock_view
    path = "/api/v1/stocks/BRK-B/earnings-"
    live = client.get(path + "history")
    assert live.status_code == 200
    assert live.json()["symbol"] == "BRK.B" and live.json()["report_id"] is None
    assert live.json()["quarters"][0]["metrics"]["diluted_eps"] is None
    assert live.json()["quarters"][0]["expectations"]["eps"]["outcome"] == "beat"
    quarter = live.json()["quarters"][0]
    assert quarter["analyst_estimates"]["revenue"]["estimate"] == 980 and quarter["metrics"]["revenue"] == 1000
    assert quarter["issuer_guidance"]["revenue"]["outcome"] == "within"
    assert "revenue" not in quarter["expectations"]
    assert live.json()["expectations_pending"] is True
    assert live.json()["forward_estimates"] == []
    assert [item[0] for item in seen] == ["history", "guidance"]

    cutoff = datetime(2025, 11, 7, 15, 12, tzinfo=timezone.utc)
    saved = client.get(path + "history?report_id=8")
    assert saved.status_code == 200
    assert seen[-2:] == [("history", "BRK.B", cutoff), ("guidance", cutoff)]
    assert saved.json()["expectations_pending"] is False
    call = client.get(path + "call", params={"period_end": "2025-09-27", "report_id": 8})
    assert call.status_code == 200
    assert call.json()["period_end"] == "2025-09-27" and call.json()["report_id"] == 8
    args = seen[-1][2]
    assert (args["fiscal_year"], args["fiscal_quarter"]) == (2026, 1)
    assert args["cutoff"] == cutoff and args["period_end"].isoformat() == "2025-09-27"

    wrong = client.get(path + "call", params={"period_end": "2025-10-31", "report_id": 8})
    assert wrong.json()["reason"] == "quarter_unavailable" and seen[-1][0] == "history"


def test_stock_forecast_is_opt_in_and_ignores_opt_in_on_a_saved_report(stock_view):
    client, _, _ = stock_view
    url = "/api/v1/stocks/BRK-B/earnings-history"
    body = client.get(url, params={"include_forward": True}).json()
    estimate = body["forward_estimates"][0]["estimates"]["revenue"]
    assert (estimate["analyst_count"], estimate["estimate_low"], estimate["estimate_high"]) == (15, 930, 1010)
    saved = client.get(url, params={"include_forward": True, "report_id": 8}).json()
    assert saved["forward_estimates"] == []


def test_unknown_or_unverifiable_saved_report_never_falls_back_to_current_results(stock_view):
    client, seen, record = stock_view
    assert client.get("/api/v1/stocks/MSFT/earnings-history?report_id=8").status_code == 404
    assert client.get("/api/v1/stocks/BRK-B/earnings-history?report_id=9").status_code == 404
    record.created_at = datetime(2025, 12, 1)
    record.context_snapshot = {}
    for route in ("history?report_id=8", "call?report_id=8&period_end=2025-09-27"):
        result = client.get("/api/v1/stocks/BRK-B/earnings-" + route)
        assert result.status_code == 200
        assert result.json()["reason"] == "missing_report_time" and result.json()["as_of"] is None
        if route.startswith("history"):
            assert result.json()["expectations_pending"] is False
    assert seen == []
