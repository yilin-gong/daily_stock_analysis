"""HTTP contract for an exact saved selection run, including unsupported rows."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient as HttpClient

from api.deps import get_config_dep, get_database_manager
from api.v1.endpoints.screening import router
from src.config import Config
from src.storage import DatabaseManager


@pytest.fixture
def client(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.touch()
    monkeypatch.setenv("ENV_FILE", str(env_file))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "scorecard.sqlite"))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    db = DatabaseManager.get_instance()
    for run_id, market in (("historical-cn", "cn"), ("historical-us", "us")):
        assert db.save_screening_run({
            "run_id": run_id, "strategy": "synthetic", "market": market,
            "candidate_count": 0, "candidates": [],
        })
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/screening")
    app.dependency_overrides[get_config_dep] = lambda: Config(screening_enabled=True)
    app.dependency_overrides[get_database_manager] = lambda: db
    try:
        with HttpClient(app) as test_client:
            yield test_client
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def test_scorecard_returns_exact_run_and_public_metadata(client):
    response = client.get("/api/v1/screening/history/historical-us/scorecard")
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["run_id"] == "historical-us"
    assert row["market"] == "us"
    assert row["candidate_count"] == 0
    assert row["run_created_at"].endswith("Z")
    assert row["comparison"]["status"] == "unavailable"
    assert row["comparison"]["reason"] == "no_previous_run"
    assert row["performance"] == {
        "baseline_date": None, "baseline": "next_session_open", "price_basis": "split_dividend_adjusted",
        "benchmark": "SPY", "reason": "empty_cohort", "refresh_pending": False, "can_retry": False, "windows": [],
    }
    unsupported = client.get("/api/v1/screening/history/historical-cn/scorecard")
    assert unsupported.status_code == 200, unsupported.text
    assert unsupported.json()["reason"] == "unsupported_market"
    assert unsupported.json()["comparison"]["changes"] == []


def test_scorecard_missing_run_uses_existing_not_found_contract(client):
    result = client.get("/api/v1/screening/history/unknown-run/scorecard")
    assert result.status_code == 404
    assert result.json()["detail"]["error"] == "screening_run_not_found"
