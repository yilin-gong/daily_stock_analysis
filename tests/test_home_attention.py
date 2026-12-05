"""Persisted US homepage events, source coverage, and closing refresh regressions."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient as HttpClient

from api.deps import get_config_dep, get_database_manager, get_system_config_service
from api.v1.endpoints import home_attention as endpoint
from api.v1.schemas.home_attention import HomeAttentionResponse
from src.config import Config
from src.core.trading_calendar import get_trading_dates
from src.repositories.decision_signal_repo import DecisionSignalRepository
from src.repositories.portfolio_repo import PortfolioRepository
from src.services import home_attention, portfolio_service
from src.services.portfolio_service import PortfolioService
from src.services.us_earnings_calendar import TrackedEarnings
from src.storage import AnalysisHistory, DatabaseManager, StockDaily

NY = ZoneInfo("America/New_York")
SATURDAY = datetime(2026, 12, 5, 12, tzinfo=NY)
FRIDAY = date(2026, 12, 4)


@pytest.fixture
def database(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.touch()
    monkeypatch.setenv("ENV_FILE", str(env_file))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "home.sqlite"))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    monkeypatch.setattr(portfolio_service, "get_us_portfolio_prices", lambda *_: pytest.fail("Unexpected quotes"))
    yield DatabaseManager.get_instance()
    DatabaseManager.reset_instance()
    Config.reset_instance()


def _account(db, *symbols):
    portfolio = PortfolioService(PortfolioRepository(db))
    account_id = portfolio.create_account(name="Synthetic", broker=None, market="us", base_currency="USD")["id"]
    for code in symbols:
        portfolio.record_trade(
            account_id=account_id, symbol=code, trade_date=date(2026, 10, 1), side="buy",
            quantity=1, price=100, market="us", currency="USD",
        )
    return account_id


def _signal(db, code, action, at, *, report_code=None, status="active", profile="balanced"):
    # Keep report timestamps in the application-local legacy SQLite convention.
    with db.get_session() as session:
        report = AnalysisHistory(
            code=report_code or code, report_type="simple", raw_result='{"success": true}',
            created_at=(at - timedelta(minutes=1)).astimezone().replace(tzinfo=None),
        )
        session.add(report)
        session.commit()
        report_id = report.id
    DecisionSignalRepository(db).create({
        "stock_code": code, "market": "us", "source_type": "analysis", "source_report_id": report_id,
        "trigger_source": "api", "action": action, "created_at": at, "status": status,
        "decision_profile": profile, "horizon": "swing",
    })
    return report_id


def _daily(db, code, *, saved_at=None, missing_date=None, current_day=FRIDAY):
    sessions = get_trading_dates("us", current_day - timedelta(days=60), current_day)[-21:]
    revision = (saved_at or datetime(2026, 12, 4, 18, tzinfo=NY)).astimezone().replace(tzinfo=None)
    with db.get_session() as session:
        for index, label in enumerate(sessions):
            if label.date() == missing_date:
                continue
            price = 120 if index == 20 else 95 if index == 19 else 100
            session.add(StockDaily(
                code=code, date=label.date(), close=price, volume=300 if index == 20 else 100,
                data_source="YfinanceFetcher", updated_at=revision,
            ))
        session.commit()


def _public(*symbols, report_date="2026-12-07", certainty="confirmed"):
    return TrackedEarnings(events=[{
        "symbol": code, "report_date": report_date, "report_date_end": None,
        "source": "yfinance", "name": code, "time_of_day": "unknown", "date_certainty": certainty,
    } for code in symbols], fetched_at=SATURDAY)


def _build(db, *watchlist, account_id=None, now=SATURDAY):
    result = home_attention.build_home_attention(
        db_manager=db, config=Config(), read_watchlist=lambda: list(watchlist), now=now, account_id=account_id,
    )
    return HomeAttentionResponse.model_validate(result).model_dump(mode="json")


def test_real_events_use_canonical_scope_completed_closes_and_exact_report(database, monkeypatch):
    primary = _account(database, "BRK.B")
    _account(database, "BRK.B", "AAPL")
    later = datetime(2026, 12, 4, 18, tzinfo=NY)
    _signal(database, "BRK-B", "hold", later - timedelta(days=1))
    report_id = _signal(database, "BRK.B.US", "reduce", later, report_code="BRK-B")
    _daily(database, "BRK.B")
    _daily(database, "MSFT", saved_at=datetime(2026, 12, 4, 15, tzinfo=NY))

    def public(codes, *, config, now, end):
        assert codes == ["BRK.B", "MSFT"]
        assert end == date(2026, 12, 11)
        return _public("BRK.B", "MSFT")

    monkeypatch.setattr(home_attention, "get_tracked_us_earnings", public)
    result = _build(database, "MSFT", "brk-b.us", "BRK.B", "600519", account_id=primary)
    attention = result["attention"]
    assert attention["status"] == "partial"
    assert set(attention["unavailable_sources"]) == {"daily_prices", "signals"}
    assert {event["kind"] for event in attention["items"]} == {"signal_changed", "earnings", "volume_spike", "ma_cross"}
    assert len(attention["items"]) == len({event["id"] for event in attention["items"]}) == 4
    assert attention["weekly_overlap_count"] == 1
    signal = attention["items"][0]
    assert signal["stock_code"] == "BRK.B"
    assert signal["navigation"] == {"kind": "report", "report_id": report_id}
    assert (signal["details"]["previous_action"], signal["details"]["action"]) == ("hold", "reduce")
    signals = next(row for row in attention["coverage"] if row["source"] == "signals")
    assert (signals["checked_count"], signals["requested_count"], signals["reason"]) == (1, 2, "partial_history")
    volume = next(event for event in attention["items"] if event["kind"] == "volume_spike")
    assert (volume["details"]["ratio"], volume["source"], volume["date"]) == (3.0, "YfinanceFetcher", "2026-12-04")
    cross = next(event for event in attention["items"] if event["kind"] == "ma_cross")
    assert (cross["details"]["direction"], cross["details"]["moving_average_period"]) == ("up", 20)
    weekly = result["weekly_events"]
    assert (weekly["status"], weekly["week_start"], weekly["week_end"]) == ("ready", "2026-12-07", "2026-12-11")
    assert [(event["stock_code"], event["time_of_day"]) for event in weekly["items"]] == [("BRK.B", "unknown")]


def test_weekly_duplicates_do_not_consume_attention_slots(database, monkeypatch):
    positions = ("AAPL", "BRK.B", "GOOG", "MSFT", "NVDA")
    _account(database, *positions)
    _daily(database, "TSLA")
    monkeypatch.setattr(home_attention, "get_tracked_us_earnings", lambda *_a, **_kw: _public(*positions))

    result = _build(database, "TSLA")
    assert result["attention"]["weekly_overlap_count"] == 5
    assert {item["kind"] for item in result["attention"]["items"]} == {"volume_spike", "ma_cross"}
    assert [item["stock_code"] for item in result["weekly_events"]["items"]] == list(positions)


def test_gaps_and_unlinked_archived_cross_profile_reports_do_not_emit_events(database, monkeypatch):
    _account(database, "AAPL", "MSFT", "NVDA")
    stamp = datetime(2026, 12, 4, 18, tzinfo=NY)
    _signal(database, "AAPL", "hold", stamp - timedelta(days=1))
    _signal(database, "AAPL", "reduce", stamp, status="archived")
    _signal(database, "MSFT", "hold", stamp - timedelta(days=1))
    _signal(database, "MSFT", "reduce", stamp, report_code="NVDA")
    _signal(database, "NVDA", "hold", stamp - timedelta(days=1), profile="aggressive")
    _signal(database, "NVDA", "reduce", stamp)
    _daily(database, "AAPL", missing_date=date(2026, 12, 3))
    monkeypatch.setattr(home_attention, "get_tracked_us_earnings", lambda *_args, **_kwargs: _public(
        "AAPL", "MSFT", "NVDA", report_date="2026-12-21",
    ))
    result = _build(database)
    assert result["attention"]["items"] == []
    assert result["attention"]["status"] == "partial"
    assert next(row for row in result["attention"]["coverage"] if row["source"] == "signals")["reason"] == "no_history"
    assert result["weekly_events"]["status"] == "empty"


def test_weekly_earnings_unavailable_differs_from_confirmed_empty(database, monkeypatch):
    _account(database, "AAPL")
    monkeypatch.setattr(home_attention, "get_tracked_us_earnings", lambda *_a, **_kw: _public())
    result = _build(database)
    assert result["weekly_events"]["status"] == "unavailable"
    assert result["weekly_events"]["unavailable_sources"] == ["earnings"]
    assert result["weekly_events"]["items"] == []
    assert result["weekly_events"]["coverage"][-1]["reason_counts"] == {"unverified": 1}

    monkeypatch.setattr(home_attention, "get_tracked_us_earnings", lambda *_a, **_kw: _public("AAPL", report_date="2026-12-14"))
    result = _build(database)
    assert result["weekly_events"]["status"] == "empty"
    assert result["weekly_events"]["coverage"][-1]["reason_counts"] == {"confirmed_no_event": 1}


def test_weekly_earnings_preserves_estimate_pending_and_non_reporting_states(database, monkeypatch):
    _account(database, "AAPL", "SPY", "MSFT")
    evidence = _public("AAPL", certainty="estimated")
    evidence.non_earnings.add("SPY")
    evidence.pending.add("MSFT")
    monkeypatch.setattr(home_attention, "get_tracked_us_earnings", lambda *_a, **_kw: evidence)
    week = _build(database)["weekly_events"]
    coverage = week["coverage"][-1]
    assert week["status"] == "partial" and coverage["checked_count"] == 0
    assert coverage["reason_counts"] == {"estimated_date": 1, "not_applicable": 1, "pending": 1}
    assert coverage["refresh_pending"]
    assert week["items"][0]["details"]["date_certainty"] == "estimated"


def test_estimated_next_date_outside_week_remains_unverified_observation(database, monkeypatch):
    _account(database, "AAPL", "MSFT")
    evidence = _public("AAPL", report_date="2026-12-14", certainty="estimated")
    evidence.pending.add("AAPL")
    monkeypatch.setattr(home_attention, "get_tracked_us_earnings", lambda *_a, **_kw: evidence)
    week = _build(database)["weekly_events"]
    coverage = week["coverage"][-1]
    assert week["status"] == "partial" and week["items"] == []
    assert coverage["reason_counts"] == {"estimated_date": 1, "unverified": 1}
    assert coverage["refresh_pending"] and coverage["checked_count"] == 0


@pytest.mark.parametrize(("now", "expected"), [
    (datetime(2026, 11, 27, 12, 45, tzinfo=NY), datetime(2026, 11, 27, 13, 16, tzinfo=NY)),
    (datetime(2026, 12, 4, 15, 55, tzinfo=NY), datetime(2026, 12, 4, 16, 16, tzinfo=NY)),
    (datetime(2026, 12, 4, 19, 0, tzinfo=NY), datetime(2026, 12, 5, 0, 0, tzinfo=NY)),
])
def test_home_refresh_includes_early_and_regular_close_then_weekend_rollover(now, expected):
    state, due_at = home_attention._home_refresh_schedule(now)
    assert state == ("open" if now.hour < 16 else "closed")
    assert due_at == expected


def test_api_rejects_inactive_accounts_and_uses_server_watchlist(database, monkeypatch):
    active = _account(database)
    inactive = _account(database, "MSFT")
    PortfolioService(PortfolioRepository(database)).deactivate_account(inactive)
    monkeypatch.setattr(home_attention, "get_tracked_us_earnings", lambda *_a, **_kw: _public())
    app = FastAPI()
    app.include_router(endpoint.router, prefix="/api/v1/home")
    app.dependency_overrides[get_database_manager] = lambda: database
    app.dependency_overrides[get_system_config_service] = lambda: SimpleNamespace(
        get_config=lambda **_kw: {"items": [{"key": "STOCK_LIST", "value": ""}]},
    )
    app.dependency_overrides[get_config_dep] = lambda: Config()
    with HttpClient(app) as client:
        current = client.get("/api/v1/home/attention", params={"account_id": active})
        absent = client.get("/api/v1/home/attention", params={"account_id": inactive})
    assert current.status_code == 200
    assert current.json()["attention"]["status"] == "empty"
    assert current.json()["weekly_events"]["status"] == "empty"
    assert absent.status_code == 404
    assert absent.json()["detail"]["error"] == "portfolio_account_not_found"
