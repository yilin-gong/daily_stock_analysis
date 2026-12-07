"""Exercise position signal selection through the HTTP API and persisted SQLite records."""

import json
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient as HttpClient

import src.auth as auth
from api.app import create_app
from src.config import Config
from src.repositories.decision_signal_repo import DecisionSignalRepository
from src.services.portfolio_service import PortfolioService
from src.storage import AnalysisHistory, DatabaseManager, DecisionSignalRecord


_NEW_YORK = ZoneInfo("America/New_York")


@pytest.fixture
def portfolio_api(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("ADMIN_AUTH_ENABLED=false\nSTOCK_LIST=AAPL\n", encoding="utf-8")
    monkeypatch.setenv("ENV_FILE", str(env_file))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "portfolio.db"))
    monkeypatch.setenv("ADMIN_AUTH_ENABLED", "false")
    monkeypatch.setattr(auth, "_auth_enabled", None)
    Config.reset_instance()
    DatabaseManager.reset_instance()
    client = HttpClient(create_app(static_dir=tmp_path / "empty-static"))
    try:
        yield client, DatabaseManager.get_instance()
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def _positions(*symbols):
    portfolio = PortfolioService()
    account = portfolio.create_account(name="Fixtures", broker=None, market="us", base_currency="USD")
    opening = date.today() - timedelta(days=12)
    portfolio.record_cash_ledger(
        account_id=account["id"], event_date=opening, direction="in", amount=1000, currency="USD",
    )
    for symbol in symbols:
        portfolio.record_trade(
            account_id=account["id"], symbol=symbol, trade_date=opening,
            side="buy", quantity=1, price=100, market="us", currency="USD",
        )
    return account["id"]


def _observation(repo, symbol, action, created, expires, *, status="active", source_type="manual", report_id=None):
    return repo.create({
        "stock_code": symbol, "market": "us", "source_type": source_type,
        "source_report_id": report_id, "trigger_source": "api", "action": action,
        "created_at": created, "expires_at": expires, "status": status,
    }).id


def _snapshot(client, account_id, as_of=None):
    params = {"account_id": account_id, "include_realtime": False}
    if as_of is not None:
        params["as_of"] = as_of.isoformat()
    response = client.get("/api/v1/portfolio/snapshot", params=params)
    assert response.status_code == 200, response.text
    return {row["symbol"]: row for row in response.json()["accounts"][0]["positions"]}


def test_snapshot_keeps_expired_latest_and_archived_rows_out_of_current_signals(portfolio_api):
    client, db = portfolio_api
    account = _positions("AAPL", "TSLA", "GOOG", "NFLX")
    repo = DecisionSignalRepository(db)
    historical_day = date.today() - timedelta(days=7)
    previous = datetime.combine(historical_day, time(12), tzinfo=_NEW_YORK)
    replacement = previous + timedelta(days=2)
    future = datetime.now(timezone.utc) + timedelta(days=4)
    watch = _observation(repo, "AAPL", "watch", previous, future)
    reduce = _observation(repo, "AAPL", "reduce", replacement, replacement + timedelta(days=1), status="expired")
    sell = _observation(repo, "TSLA", "sell", previous, future)
    archived = _observation(repo, "TSLA", "watch", replacement, future, status="archived")
    unswept = _observation(repo, "NFLX", "reduce", replacement, replacement + timedelta(days=1))

    today = _snapshot(client, account)
    assert (today["AAPL"]["decision_signal_state"], today["AAPL"]["decision_signal"]["id"]) == (
        "historical", reduce,
    )
    assert today["AAPL"]["decision_signal"]["status"] == "expired"
    assert (today["NFLX"]["decision_signal_state"], today["NFLX"]["decision_signal"]["id"]) == (
        "historical", unswept,
    )
    for symbol in ("TSLA", "GOOG"):
        assert today[symbol]["decision_signal_state"] == "none"
        assert today[symbol]["decision_signal"] is None

    history = _snapshot(client, account, historical_day)
    assert (history["AAPL"]["decision_signal_state"], history["AAPL"]["decision_signal"]["id"]) == (
        "historical", watch,
    )
    assert (history["TSLA"]["decision_signal_state"], history["TSLA"]["decision_signal"]["id"]) == (
        "historical", sell,
    )
    with db.get_session() as session:
        assert session.get(DecisionSignalRecord, reduce).status == "expired"
        assert session.get(DecisionSignalRecord, archived).status == "archived"
        assert session.get(DecisionSignalRecord, unswept).status == "active"


def test_snapshot_displays_the_exact_same_company_holder_text_from_report(portfolio_api):
    client, db = portfolio_api
    account = _positions("BRK.B", "NVDA", "MSFT")
    repo = DecisionSignalRepository(db)
    instant = datetime.now(timezone.utc)
    holder_text = "Hold. Reduce only if support breaks."
    raw = json.dumps({
        "success": True,
        "decision_position_advice_sources": {"has_position": "model"},
        "dashboard": {"core_conclusion": {"position_advice": {
            "has_position": holder_text,
            "no_position": "Do not open a new position.",
        }}},
    })
    with db.get_session() as session:
        recorded_at = (instant - timedelta(minutes=5)).astimezone().replace(tzinfo=None)
        report = AnalysisHistory(
            code="BRK-B", report_type="simple", raw_result=raw, query_id="linked-advice", created_at=recorded_at,
        )
        session.add(report)
        session.commit()
        report_id = report.id

    expires = instant + timedelta(days=5)
    _observation(repo, "BRK.B.US", "watch", instant, expires, source_type="agent", report_id=report_id)
    _observation(repo, "NVDA", "hold", instant, expires, source_type="analysis", report_id=report_id)
    _observation(repo, "MSFT", "reduce", instant, expires)

    positions = _snapshot(client, account)
    berkshire = positions["BRK.B"]
    assert berkshire["decision_signal_state"] == "active"
    assert berkshire["decision_signal"]["action"] == "watch"
    assert berkshire["decision_signal"]["source_report_id"] == report_id
    assert berkshire["decision_signal"]["source_type"] == "agent"
    assert berkshire["holding_advice"] == holder_text
    assert positions["NVDA"]["decision_signal"].get("source_report_id") is None
    assert positions["NVDA"]["holding_advice"] is None
    assert positions["MSFT"]["holding_advice"] is None
    assert positions["NVDA"]["decision_signal"]["action"] == "hold"
    assert positions["MSFT"]["decision_signal"]["action"] == "reduce"
    with db.get_session() as session:
        assert session.get(AnalysisHistory, report_id).raw_result == raw
