"""Regression coverage for rebuilding U.S. portfolio drawdown history."""

import json
from datetime import date

import pytest

from src.config import Config
from src.repositories.portfolio_repo import PortfolioRepository
from src.services import alpaca_volume_data, portfolio_market_quotes, portfolio_risk_service, portfolio_service
from src.services.portfolio_market_quotes import UsPortfolioHistory, UsPortfolioPrice
from src.services.portfolio_risk_service import PortfolioRiskService
from src.services.portfolio_service import PortfolioService
from src.storage import DatabaseManager


MONDAY = date(2026, 1, 5)
TUESDAY = date(2026, 1, 6)
WEDNESDAY = date(2026, 1, 7)


@pytest.fixture
def usd_portfolio(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.touch()
    monkeypatch.setenv("ENV_FILE", str(env_file))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "portfolio.sqlite"))
    monkeypatch.setenv("PORTFOLIO_RISK_DRAWDOWN_ALERT_PCT", "15")
    monkeypatch.setattr(portfolio_service, "get_us_portfolio_prices", lambda *_: {})
    monkeypatch.setattr(PortfolioRiskService, "_fetch_belong_boards", lambda *_: [])
    Config.reset_instance()
    DatabaseManager.reset_instance()
    try:
        repository = PortfolioRepository(DatabaseManager.get_instance())
        service = PortfolioService(repo=repository)
        risk_service = PortfolioRiskService(repo=repository, portfolio_service=service)
        account_id = service.create_account(
            name="USD drawdown regression", broker=None, market="us", base_currency="USD",
        )["id"]
        service.record_cash_ledger(
            account_id=account_id, event_date=MONDAY, direction="in", amount=1000, currency="USD",
        )
        service.record_trade(
            account_id=account_id, symbol="AAPL", trade_date=MONDAY, side="buy",
            quantity=10, price=100, market="us", currency="USD",
        )
        service.get_portfolio_snapshot(account_id=account_id, as_of=MONDAY, include_realtime=False)
        yield repository, risk_service, account_id
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def _history_rows(repository, account_id, *, as_of=WEDNESDAY):
    return {
        row.snapshot_date: row
        for row in repository.list_daily_snapshots_for_risk(
            as_of=as_of, cost_method="fifo", account_id=account_id,
        )
    }


def test_us_drawdown_repairs_missing_price_snapshot_without_replaying_priced_history(usd_portfolio, monkeypatch):
    repository, risk_service, account_id = usd_portfolio
    cached = _history_rows(repository, account_id)[MONDAY]
    assert json.loads(cached.payload)["positions"][0]["price_available"] is False

    def download_history(symbols, start, completed):
        assert set(symbols) == {"AAPL"}
        assert start <= MONDAY
        assert completed == TUESDAY
        return {"AAPL": {MONDAY: 100.0, TUESDAY: 80.0, WEDNESDAY: 190.0}}

    monkeypatch.setattr(portfolio_risk_service, "get_us_portfolio_history", download_history)

    drawdown = risk_service.get_risk_report(
        account_id=account_id, as_of=TUESDAY, include_realtime=False,
    )["drawdown"]
    assert drawdown["series_points"] == 2
    assert drawdown["first_snapshot_date"] == MONDAY.isoformat()
    assert drawdown["latest_snapshot_date"] == TUESDAY.isoformat()
    assert drawdown["max_drawdown_pct"] == pytest.approx(20.0)
    assert drawdown["current_drawdown_pct"] == pytest.approx(20.0)
    assert drawdown["unavailable_reason"] is None
    assert drawdown["excluded_missing_price_dates"] == 0
    assert drawdown["excluded_missing_fx_dates"] == 0

    repaired_rows = _history_rows(repository, account_id)
    assert set(repaired_rows) == {MONDAY, TUESDAY}
    repaired = repaired_rows[MONDAY]
    assert repaired.id == cached.id
    assert json.loads(repaired.payload)["positions"][0]["price_available"] is True
    assert repaired.total_equity == pytest.approx(1000.0)
    assert repaired_rows[TUESDAY].total_equity == pytest.approx(800.0)
    repaired_at = repaired.updated_at

    subsequent_drawdown = risk_service.get_risk_report(
        account_id=account_id, as_of=TUESDAY, include_realtime=False,
    )["drawdown"]
    assert subsequent_drawdown == drawdown
    assert _history_rows(repository, account_id)[MONDAY].updated_at == repaired_at


def test_us_drawdown_adjusts_flows_without_hiding_market_loss(usd_portfolio, monkeypatch):
    _, risk_service, account_id = usd_portfolio
    service = risk_service.portfolio_service
    service.record_trade(account_id=account_id, symbol="AAPL", trade_date=TUESDAY, side="sell",
                         quantity=5, price=100, market="us", currency="USD")
    service.record_cash_ledger(account_id=account_id, event_date=TUESDAY, direction="out", amount=500, currency="USD")
    service.record_cash_ledger(account_id=account_id, event_date=WEDNESDAY, direction="in", amount=600, currency="USD")
    monkeypatch.setattr(portfolio_risk_service, "get_us_portfolio_history", lambda *_: {
        "AAPL": {MONDAY: 100, TUESDAY: 100, WEDNESDAY: 80},
    })
    withdrawal = risk_service.get_risk_report(account_id=account_id, as_of=TUESDAY, include_realtime=False)["drawdown"]
    after_market_loss = risk_service.get_risk_report(account_id=account_id, as_of=WEDNESDAY, include_realtime=False)["drawdown"]

    assert withdrawal["max_drawdown_pct"] == 0
    assert withdrawal["alert"] is False
    assert after_market_loss["max_drawdown_pct"] == pytest.approx(20)
    assert after_market_loss["alert"] is True
    assert after_market_loss["method"] == "cashflow_adjusted_end_of_period"


def test_same_currency_transfer_nets_for_aggregate_and_adjusts_selected_account(usd_portfolio, monkeypatch):
    _, risk_service, investing_id = usd_portfolio
    service = risk_service.portfolio_service
    receiving_id = service.create_account(name="Other account", broker=None, market="us", base_currency="USD")["id"]
    service.record_cash_ledger(account_id=receiving_id, event_date=MONDAY, direction="in", amount=500, currency="USD")
    service.record_cash_ledger(account_id=investing_id, event_date=TUESDAY, direction="out", amount=100, currency="USD")
    service.record_cash_ledger(account_id=receiving_id, event_date=TUESDAY, direction="in", amount=100, currency="USD")
    monkeypatch.setattr(portfolio_risk_service, "get_us_portfolio_history", lambda *_: {
        "AAPL": {MONDAY: 100, TUESDAY: 80},
    })
    all_accounts = risk_service.get_risk_report(as_of=TUESDAY, include_realtime=False)["drawdown"]
    investing = risk_service.get_risk_report(account_id=investing_id, as_of=TUESDAY, include_realtime=False)["drawdown"]
    receiving = risk_service.get_risk_report(account_id=receiving_id, as_of=TUESDAY, include_realtime=False)["drawdown"]

    assert all_accounts["max_drawdown_pct"] == pytest.approx(100 * 200 / 1500, abs=0.0001)
    assert investing["max_drawdown_pct"] == pytest.approx(20)
    assert receiving["max_drawdown_pct"] == 0


def test_us_drawdown_reports_missing_prices_when_no_history_can_be_repaired(usd_portfolio, monkeypatch):
    repository, risk_service, account_id = usd_portfolio
    monkeypatch.setattr(portfolio_risk_service, "get_us_portfolio_history", lambda *_, **__: {})

    drawdown = risk_service.get_risk_report(
        account_id=account_id, as_of=TUESDAY, include_realtime=False,
    )["drawdown"]

    assert drawdown["series_points"] == 0
    assert drawdown["unavailable_reason"] == "missing_prices"
    assert drawdown["first_snapshot_date"] is None
    assert drawdown["latest_snapshot_date"] is None
    assert drawdown["excluded_missing_price_dates"] == 2
    assert drawdown["excluded_missing_fx_dates"] == 0
    assert drawdown["alert"] is False
    assert WEDNESDAY not in _history_rows(repository, account_id)


def test_us_drawdown_reprices_friday_intraday_snapshot_and_ignores_weekend_rows(usd_portfolio, monkeypatch):
    repository, risk_service, account_id = usd_portfolio
    thursday = date(2026, 1, 8)
    friday = date(2026, 1, 9)
    saturday = date(2026, 1, 10)
    sunday = date(2026, 1, 11)
    service = risk_service.portfolio_service
    service.get_portfolio_snapshot(
        account_id=account_id,
        as_of=friday,
        include_realtime=False,
        historical_us_prices={"AAPL": UsPortfolioPrice(150.0, friday, "realtime_quote", "fixture", False)},
        snapshot_only=True,
    )
    service.get_portfolio_snapshot(
        account_id=account_id,
        as_of=saturday,
        include_realtime=False,
        historical_us_prices={"AAPL": UsPortfolioPrice(80.0, friday, "history_close", "fixture", False)},
        snapshot_only=True,
    )
    cached = _history_rows(repository, account_id, as_of=sunday)
    assert json.loads(cached[friday].payload)["positions"][0]["price_source"] == "realtime_quote"
    assert cached[friday].total_equity == pytest.approx(1500.0)
    assert cached[saturday].total_equity == pytest.approx(800.0)

    def download_history(symbols, start, completed):
        assert set(symbols) == {"AAPL"}
        assert start <= MONDAY
        assert completed == friday
        return {"AAPL": {
            MONDAY: 100.0, TUESDAY: 105.0, WEDNESDAY: 103.0,
            thursday: 120.0, friday: 80.0,
        }}

    monkeypatch.setattr(portfolio_risk_service, "get_us_portfolio_history", download_history)

    drawdown = risk_service.get_risk_report(
        account_id=account_id, as_of=sunday, include_realtime=False,
    )["drawdown"]

    assert drawdown["series_points"] == 5
    assert drawdown["latest_snapshot_date"] == friday.isoformat()
    assert drawdown["max_drawdown_pct"] == pytest.approx(33.3333)
    assert drawdown["current_drawdown_pct"] == pytest.approx(33.3333)
    assert drawdown["excluded_missing_price_dates"] == 0
    rows = _history_rows(repository, account_id, as_of=sunday)
    assert rows[friday].id == cached[friday].id
    assert rows[friday].total_equity == pytest.approx(800.0)
    assert json.loads(rows[friday].payload)["positions"][0]["price_source"] == "history_close"
    assert rows[saturday].updated_at == cached[saturday].updated_at
    assert sunday not in rows


def test_us_drawdown_resumes_bounded_repairs_without_rewriting_completed_days(usd_portfolio, monkeypatch):
    repository, risk_service, account_id = usd_portfolio
    thursday = date(2026, 1, 8)
    closes = {MONDAY: 100.0, TUESDAY: 90.0, WEDNESDAY: 110.0, thursday: 120.0}
    monkeypatch.setattr(portfolio_risk_service, "_MAX_DRAWDOWN_REPLAYS", 2)
    monkeypatch.setattr(portfolio_risk_service, "get_us_portfolio_history", lambda *_: {"AAPL": closes})

    def drawdown_report():
        return risk_service.get_risk_report(
            account_id=account_id, as_of=thursday, include_realtime=False,
        )["drawdown"]

    first = drawdown_report()
    assert first["series_points"] == 2
    assert first["first_snapshot_date"] == WEDNESDAY.isoformat()
    before = _history_rows(repository, account_id, as_of=thursday)
    completed_days = {day: before[day].updated_at for day in (WEDNESDAY, thursday)}
    assert TUESDAY not in before

    second = drawdown_report()
    assert second["series_points"] == 4
    assert second["first_snapshot_date"] == MONDAY.isoformat()
    after = _history_rows(repository, account_id, as_of=thursday)
    assert {day: after[day].updated_at for day in completed_days} == completed_days


@pytest.mark.parametrize(("after_split_close", "expected_drawdown"), [(200.0, 0.0), (180.0, 10.0)])
def test_drawdown_rejects_then_repairs_cached_reverse_split_marks(usd_portfolio, monkeypatch, after_split_close, expected_drawdown):
    repo, risk_service, account_id = usd_portfolio
    service = risk_service.portfolio_service
    service.record_corporate_action(
        account_id=account_id, symbol="AAPL", effective_date=TUESDAY,
        action_type="split_adjustment", split_ratio=0.5, market="us", currency="USD",
    )
    service.get_portfolio_snapshot(
        account_id=account_id, as_of=MONDAY, include_realtime=False,
        historical_us_prices={"AAPL": UsPortfolioPrice(200, MONDAY, "history_close", "yfinance", False)},
    )
    monkeypatch.setattr(portfolio_risk_service, "get_us_portfolio_history", lambda *args: {
        "AAPL": {MONDAY: 200, TUESDAY: after_split_close},
    })
    monkeypatch.setattr(portfolio_risk_service, "get_us_portfolio_raw_history", lambda *a, **kw: UsPortfolioHistory({}, {}))

    def report():
        return risk_service.get_risk_report(account_id=account_id, as_of=TUESDAY, include_realtime=False)["drawdown"]

    unavailable = report()
    assert unavailable["unavailable_reason"] == "missing_prices"
    assert unavailable["excluded_missing_price_dates"] == 1
    assert not unavailable["alert"]
    assert _history_rows(repo, account_id)[MONDAY].total_equity == 2000

    monkeypatch.setattr(portfolio_risk_service, "get_us_portfolio_raw_history", lambda *a, **kw: UsPortfolioHistory({
        "AAPL": {MONDAY: 100},
    }, {}))
    repaired = report()
    assert repaired["series_points"] == 2
    assert repaired["unavailable_reason"] is None
    assert repaired["current_drawdown_pct"] == pytest.approx(expected_drawdown)
    row = _history_rows(repo, account_id)[MONDAY]
    assert json.loads(row.payload)["positions"][0]["price_provider"] == "alpaca_sip_raw"


def test_cash_only_withdrawal_keeps_investment_drawdown_flat(usd_portfolio):
    _, risk_service, _ = usd_portfolio
    service = risk_service.portfolio_service
    account = service.create_account(name="Cash-only fixture", broker=None, market="us", base_currency="USD")["id"]
    service.record_cash_ledger(account_id=account, event_date=MONDAY, direction="in", amount=100, currency="USD")
    service.record_cash_ledger(account_id=account, event_date=TUESDAY, direction="out", amount=50, currency="USD")
    result = risk_service.get_risk_report(account_id=account, as_of=TUESDAY, include_realtime=False)["drawdown"]
    assert result["series_points"] == 2
    assert result["max_drawdown_pct"] == result["current_drawdown_pct"] == 0
    assert result["unavailable_reason"] is None


def test_raw_drawdown_provider_keeps_interior_exchange_sessions(monkeypatch):
    monkeypatch.setattr(alpaca_volume_data, "_credentials", lambda: ("fixture", "fixture"))

    async def raw(symbols, start, end, credentials):
        assert (symbols, start, end) == (("AAPL",), MONDAY, WEDNESDAY)
        return {"bars": {"AAPL": [
            {"t": "2026-01-04T05:00:00Z", "c": 999},
            {"t": "2026-01-05T05:00:00Z", "c": 100},
            {"t": "2026-01-06T05:00:00Z", "c": 104},
            {"t": "2026-01-07T05:00:00Z", "c": 98},
            {"t": "2026-01-08T05:00:00Z", "c": 999},
        ]}}

    monkeypatch.setattr(portfolio_market_quotes, "_request_alpaca_raw_history", raw)
    result = portfolio_market_quotes._download_us_raw_history(("AAPL",), MONDAY, WEDNESDAY)
    assert result.closes == {"AAPL": {MONDAY: 100, TUESDAY: 104, WEDNESDAY: 98}}
