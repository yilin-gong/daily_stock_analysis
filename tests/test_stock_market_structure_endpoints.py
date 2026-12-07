from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.deps import get_config_dep, get_database_manager
from api.v1.endpoints import stock_market_structure
from src.services.report_technical_chart import SNAPSHOT_KEY


def test_market_structure_requests_one_section_and_replay_never_refreshes(monkeypatch):
    observed = datetime(2025, 11, 7, 15, 12, tzinfo=timezone.utc)
    record = SimpleNamespace(
        code="NVDA", report_type="detailed", raw_result={},
        context_snapshot={SNAPSHOT_KEY: {"stock_code": "NVDA", "market": "us", "report_at": observed.isoformat()}},
        created_at=datetime(2025, 11, 8, tzinfo=timezone.utc),
    )
    calls = []

    def market_structure(symbol, *, section, config, db_manager, as_of, refresh):
        calls.append((symbol, section, as_of, refresh))
        return {"symbol": symbol, "market": "us", "status": "unconfigured",
                "checked_at": datetime.now(timezone.utc), "as_of": as_of}

    app = FastAPI()
    app.include_router(stock_market_structure.router, prefix="/api/v1/stocks")
    app.dependency_overrides[get_config_dep] = lambda: None
    app.dependency_overrides[get_database_manager] = lambda: SimpleNamespace(get_analysis_history_by_id=lambda i: record if i == 8 else None)
    monkeypatch.setattr(stock_market_structure, "get_tradytics_market_structure", market_structure)
    client = TestClient(app)

    path = "/api/v1/stocks/NVDA/market-structure"
    current = client.get(path, params={"section": "options"})
    assert current.status_code == 200 and current.json()["report_id"] is None and current.json()["as_of"]
    saved = client.get(path, params={"section": "darkpool", "report_id": 8})
    assert saved.status_code == 200 and saved.json()["report_id"] == 8
    assert datetime.fromisoformat(saved.json()["as_of"]) == observed
    assert client.get("/api/v1/stocks/GOOGL/market-structure?section=gamma&report_id=8").status_code == 404
    assert client.get(path, params={"section": "all"}).status_code == 422
    unsupported = client.get("/api/v1/stocks/600000/market-structure?section=options")
    assert unsupported.status_code == 200 and unsupported.json()["reason"] == "unsupported_symbol"
    assert calls == [("NVDA", "options", None, True), ("NVDA", "darkpool", observed, False)]
