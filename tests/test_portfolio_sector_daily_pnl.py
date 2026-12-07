"""Test sector attribution with recorded executions, corporate actions, and sourced closes."""

import json
from datetime import date, datetime, timezone
from functools import partial

import pandas as pd
import pytest

from api.v1.schemas.portfolio import PortfolioRiskResponse
from src.config import Config
from src.repositories.portfolio_repo import PortfolioRepository
from src.services import alpaca_volume_data, portfolio_market_quotes, portfolio_risk_service, portfolio_sector_pnl
from src.services.portfolio_market_quotes import UsPortfolioHistory, _download_us_history, completed_us_session
from src.services.portfolio_sectors import UsSector
from src.services.portfolio_service import PortfolioService
from src.storage import DatabaseManager


REFERENCE = date(2026, 1, 8)
SESSION = date(2026, 1, 9)
WEEKEND = date(2026, 1, 10)
MONDAY = date(2026, 1, 12)


def _freeze_market(monkeypatch, now):
    monkeypatch.setattr(portfolio_sector_pnl, "get_market_now", lambda _: now)
    monkeypatch.setattr(portfolio_sector_pnl, "completed_us_session", partial(completed_us_session, now=now))


@pytest.fixture
def portfolio(tmp_path, monkeypatch):
    env_file = tmp_path / "runtime.env"
    env_file.touch()
    monkeypatch.setenv("ENV_FILE", str(env_file))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "portfolio.sqlite"))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    _freeze_market(monkeypatch, datetime(2026, 1, 9, 23, tzinfo=timezone.utc))
    try:
        repo = PortfolioRepository(DatabaseManager.get_instance())
        service = PortfolioService(repo=repo)
        risk = portfolio_risk_service.PortfolioRiskService(repo=repo, portfolio_service=service)
        monkeypatch.setattr(risk, "_ensure_drawdown_snapshot_window", lambda **_: None)
        monkeypatch.setattr(risk, "_fetch_belong_boards", lambda *_: [])
        monkeypatch.setattr(portfolio_risk_service, "get_us_portfolio_sectors", lambda *_: {})
        monkeypatch.setattr(portfolio_sector_pnl, "get_us_portfolio_sectors", lambda symbols, **_: {
            symbol: UsSector("available", "Technology") for symbol in symbols if symbol != "SOXX"
        })
        yield repo, service, risk
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def _account(service, name="US account", market="us", currency="USD"):
    return service.create_account(name=name, broker=None, market=market, base_currency=currency)["id"]


def _trade(service, account, symbol, day, side, quantity, price, **kwargs):
    return service.record_trade(
        account_id=account, symbol=symbol, trade_date=day, side=side, quantity=quantity, price=price, **kwargs,
    )


def _attribution(risk, *, day=SESSION, account=None):
    response = risk.get_risk_report(account_id=account, as_of=day, include_realtime=False)
    return PortfolioRiskResponse(**response).model_dump()["sector_daily_pnl"]


def test_values_real_executions_fees_dividends_and_full_liquidation(portfolio, monkeypatch):
    _, service, risk = portfolio
    account = _account(service)
    other_account = _account(service, "Another US account")
    _trade(service, account, "AAPL", REFERENCE, "buy", 10, 100)
    _trade(service, account, "MSFT", REFERENCE, "buy", 2, 50)
    _trade(service, account, "AAPL", SESSION, "sell", 4, 105, fee=2, tax=1)
    _trade(service, account, "MSFT", SESSION, "sell", 2, 40)
    _trade(service, account, "SOXX", SESSION, "buy", 2, 100, fee=2)
    _trade(service, other_account, "AAPL", REFERENCE, "buy", 1, 100)
    _trade(service, account, "NVDA", MONDAY, "buy", 10, 100)
    service.record_corporate_action(
        account_id=account, symbol="AAPL", effective_date=SESSION,
        action_type="cash_dividend", cash_dividend_per_share=2,
    )
    service.record_cash_ledger(account_id=account, event_date=SESSION, direction="in", amount=5000)
    service.record_cash_ledger(account_id=account, event_date=SESSION, direction="out", amount=200)

    monkeypatch.setattr(portfolio_sector_pnl, "completed_us_session", partial(
        completed_us_session, now=datetime(2026, 1, 12, 16, 30, tzinfo=timezone.utc),
    ))

    def prices(symbols, reference, session, *, wait_seconds):
        assert symbols == ["AAPL", "MSFT", "SOXX"]
        assert (reference, session) == (REFERENCE, SESSION)
        assert wait_seconds <= 1
        return UsPortfolioHistory({
            "AAPL": {REFERENCE: 100.0, SESSION: 110.0, MONDAY: 1000.0},
            "MSFT": {REFERENCE: 50.0},
            "SOXX": {SESSION: 105.0},
        }, {})

    monkeypatch.setattr(portfolio_sector_pnl, "get_us_portfolio_history_with_splits", prices)
    selected = _attribution(risk, day=MONDAY, account=account)
    combined = _attribution(risk, day=MONDAY)

    assert (selected["session_date"], selected["reference_date"]) == (SESSION.isoformat(), REFERENCE.isoformat())
    assert selected["status"] == "available"
    assert selected["price_source"] == "yfinance_daily_close"
    assert selected["total_pnl_base"] == 85
    assert selected["rows"] == [
        {"sector": "Technology", "pnl_base": 77.0, "position_count": 2},
        {"sector": None, "pnl_base": 8.0, "position_count": 1},
    ]
    assert selected["priced_count"] == selected["position_count"] == 3
    assert selected["classified_count"] == 2
    assert combined["total_pnl_base"] == 95
    assert combined["currency"] == "USD"
    assert combined["position_count"] == 4


def test_separates_missing_prices_and_unsupported_corporate_actions(portfolio, monkeypatch):
    _, service, risk = portfolio
    account = _account(service)
    for symbol in ["AAPL", "SOXX", "MSFT"]:
        _trade(service, account, symbol, REFERENCE, "buy", 1, 100)
    service.record_corporate_action(
        account_id=account, symbol="MSFT", effective_date=SESSION, action_type="split_adjustment", split_ratio=2,
    )
    _trade(service, account, "NVDA", WEEKEND, "buy", 2, 100)
    monkeypatch.setattr(portfolio_sector_pnl, "get_us_portfolio_history_with_splits", lambda *_, **__: UsPortfolioHistory({
        "AAPL": {REFERENCE: 100, SESSION: 80},
        "SOXX": {REFERENCE: 100, MONDAY: 125},
        "MSFT": {REFERENCE: 100, SESSION: 60},
    }, {}))
    block = _attribution(risk, account=account)
    assert block["status"] == "partial"
    assert block["total_pnl_base"] == -20
    assert block["position_count"] == 3
    assert block["priced_count"] == block["classified_count"] == 1
    assert block["exclusions"] == {
        "missing_prices": 1, "unsupported_events": 1, "missing_fx": 0, "stale_fx": 0,
    }


@pytest.mark.parametrize("fx_status", ["available", "missing_fx", "stale_fx"])
def test_values_each_day_at_its_fx_rate_or_exposes_unavailable(portfolio, monkeypatch, fx_status):
    repo, service, risk = portfolio
    account = _account(service, currency="CNY")
    _trade(service, account, "AAPL", REFERENCE, "buy", 1, 100)
    monkeypatch.setattr(portfolio_sector_pnl, "get_us_portfolio_history_with_splits", lambda *_, **__: UsPortfolioHistory({
        "AAPL": {REFERENCE: 100, SESSION: 105},
    }, {}))
    if fx_status != "missing_fx":
        repo.save_fx_rate(
            from_currency="USD", to_currency="CNY", rate_date=REFERENCE,
            rate=7, source="fixture", is_stale=fx_status == "stale_fx",
        )
        repo.save_fx_rate(
            from_currency="USD", to_currency="CNY", rate_date=SESSION, rate=7.2, source="fixture", is_stale=False,
        )
    block = _attribution(risk, account=account)
    assert block["currency"] == "CNY"
    if fx_status == "available":
        assert block["status"] == "available"
        assert block["total_pnl_base"] == 56  # 105 × 7.2 minus 100 × 7
    else:
        assert block["status"] == "unavailable"
        assert block["reason"] == fx_status
        assert block["total_pnl_base"] is None
        assert block["exclusions"][fx_status] == 1


def test_explains_non_us_mixed_and_cash_only_scopes_without_price_requests(portfolio, monkeypatch):
    _, service, risk = portfolio
    us_account = _account(service)
    cn_account = _account(service, name="A-share account", market="cn", currency="CNY")
    _trade(service, cn_account, "600519", REFERENCE, "buy", 1, 100)
    service.record_cash_ledger(account_id=us_account, event_date=SESSION, direction="in", amount=20)

    def unexpected_prices(*_):
        pytest.fail("An empty or unsupported scope must not fetch prices")

    monkeypatch.setattr(portfolio_sector_pnl, "get_us_portfolio_history_with_splits", unexpected_prices)
    assert _attribution(risk, account=us_account)["reason"] == "no_positions"
    assert _attribution(risk, account=cn_account)["reason"] == "unsupported_market"
    assert _attribution(risk)["reason"] == "unsupported_market"


def test_excludes_non_session_trade_and_prices_round_trip_from_executions(portfolio, monkeypatch):
    _, service, risk = portfolio
    _freeze_market(monkeypatch, datetime(2026, 1, 12, 23, tzinfo=timezone.utc))
    account = _account(service)
    _trade(service, account, "AAPL", WEEKEND, "buy", 2, 100)
    _trade(service, account, "MSFT", MONDAY, "buy", 2, 80, fee=1)
    _trade(service, account, "MSFT", MONDAY, "sell", 2, 70, tax=2)

    def unexpected_prices(*_):
        pytest.fail("A same-day round trip without opening/closing shares needs no price")

    monkeypatch.setattr(portfolio_sector_pnl, "get_us_portfolio_history_with_splits", unexpected_prices)
    block = _attribution(risk, day=MONDAY, account=account)
    assert block["status"] == "partial"
    assert block["total_pnl_base"] == -23
    assert block["price_source"] is None
    assert block["position_count"] == 2
    assert block["priced_count"] == 1
    assert block["exclusions"]["unsupported_events"] == 1


def test_yahoo_split_in_batch_and_later_ledger_split_prevent_bad_share_basis(portfolio, monkeypatch):
    _, service, risk = portfolio
    account = _account(service)
    _trade(service, account, "AAPL", REFERENCE, "buy", 1, 100)
    _trade(service, account, "MSFT", REFERENCE, "buy", 1, 100)
    service.record_corporate_action(
        account_id=account, symbol="MSFT", effective_date=MONDAY, action_type="split_adjustment", split_ratio=2,
    )
    calls = []

    def yahoo_download(tickers, **kwargs):
        calls.append(tickers)
        assert kwargs["actions"] is True
        return pd.DataFrame(
            {"Close": [50, 55], "Stock Splits": [0, 2]}, index=pd.to_datetime([REFERENCE, SESSION]),
        )

    monkeypatch.setattr("yfinance.download", yahoo_download)
    monkeypatch.setattr(
        portfolio_sector_pnl, "get_us_portfolio_history_with_splits",
        lambda symbols, start, end, **_: _download_us_history(tuple(symbols), start, end),
    )
    block = _attribution(risk, account=account)
    assert calls == [["AAPL"]]
    assert block["status"] == "unavailable"
    assert block["reason"] == "unsupported_events"
    assert block["total_pnl_base"] is None
    assert block["position_count"] == block["exclusions"]["unsupported_events"] == 2


def test_uses_exact_verified_cached_closes_when_yahoo_is_pending(portfolio, monkeypatch):
    repo, service, risk = portfolio
    account = _account(service)
    _trade(service, account, "AAPL", REFERENCE, "buy", 2, 100)
    _trade(service, account, "SOXX", REFERENCE, "buy", 1, 100)
    for day, close in [(REFERENCE, 100), (SESSION, 130)]:
        trusted_mark = {
            "symbol": "AAPL", "market": "us", "last_price": close, "price_date": day.isoformat(),
            "price_available": True, "price_stale": False, "price_source": "history_close", "price_provider": "yfinance",
        }
        unrelated_mark = {**trusted_mark, "symbol": "SOXX", "price_source": "realtime_quote"}
        repo.upsert_daily_snapshot(
            account_id=account, snapshot_date=day, cost_method="fifo", base_currency="USD", total_cash=0,
            total_market_value=0, total_equity=0, unrealized_pnl=0, realized_pnl=0, fee_total=0, tax_total=0,
            fx_stale=False, payload=json.dumps({"positions": [trusted_mark, unrelated_mark]}),
        )
    monkeypatch.setattr(
        portfolio_sector_pnl, "get_us_portfolio_history_with_splits",
        lambda *_, **__: UsPortfolioHistory({}, {}, pending=True),
    )
    block = _attribution(risk, account=account)
    assert block["status"] == "partial"
    assert block["total_pnl_base"] == 60
    assert block["price_source"] == "yfinance_daily_close"
    assert block["priced_count"] == 1
    assert block["exclusions"]["missing_prices"] == 1
    assert block["refresh_pending"] is True


def test_flags_only_unfinished_classification_for_retry(portfolio, monkeypatch):
    _, service, risk = portfolio
    account = _account(service)
    _trade(service, account, "AAPL", REFERENCE, "buy", 1, 100)
    monkeypatch.setattr(
        portfolio_sector_pnl, "get_us_portfolio_history_with_splits",
        lambda *_, **__: UsPortfolioHistory({"AAPL": {REFERENCE: 100, SESSION: 110}}, {}),
    )
    monkeypatch.setattr(
        portfolio_sector_pnl, "get_us_portfolio_sectors",
        lambda *_, **__: {"AAPL": UsSector("pending")},
    )
    pending = _attribution(risk, account=account)
    assert pending["status"] == "available"
    assert pending["refresh_pending"] is True
    assert pending["rows"] == [{"sector": None, "pnl_base": 10.0, "position_count": 1}]
    monkeypatch.setattr(
        portfolio_sector_pnl, "get_us_portfolio_sectors",
        lambda *_, **__: {"AAPL": UsSector("failed")},
    )
    failed = _attribution(risk, account=account)
    assert failed["rows"] == pending["rows"]
    assert failed["refresh_pending"] is False


@pytest.mark.parametrize("split_date", [MONDAY, SESSION, None])
def test_historical_marks_use_raw_closes_and_verified_split_window(portfolio, monkeypatch, split_date):
    _, service, risk = portfolio
    _freeze_market(monkeypatch, datetime(2026, 1, 12, 23, tzinfo=timezone.utc))
    account = _account(service)
    _trade(service, account, "AAPL", REFERENCE, "buy", 1, 100)
    raw = UsPortfolioHistory({"AAPL": {REFERENCE: 100, SESSION: 110}}, {})
    scaled = UsPortfolioHistory(
        {"AAPL": {REFERENCE: 50, SESSION: 55}},
        {"AAPL": frozenset({split_date})} if split_date else {},
        split_checked_dates={"AAPL": frozenset({SESSION})} if split_date else {},
    )
    seen = []

    def fetch_raw(symbols, reference, session, *, wait_seconds):
        seen.append((symbols, reference, session, wait_seconds))
        return raw

    monkeypatch.setattr(portfolio_sector_pnl, "get_us_portfolio_raw_history", fetch_raw)
    monkeypatch.setattr(portfolio_sector_pnl, "get_us_portfolio_history_with_splits", lambda *_, **__: scaled)
    block = _attribution(risk, account=account)
    assert seen == [(["AAPL"], REFERENCE, SESSION, 1.0)]
    if split_date == MONDAY:
        assert block["status"] == "available"
        assert block["total_pnl_base"] == 10
        assert block["price_source"] == "alpaca_daily_close"
    else:
        assert block["status"] == "unavailable"
        assert block["total_pnl_base"] is None
        assert block["reason"] == ("unsupported_events" if split_date == SESSION else "missing_prices")


def test_alpaca_requests_unadjusted_sip_and_checks_session_dates(monkeypatch):
    monkeypatch.setattr(alpaca_volume_data, "_credentials", lambda: ("fixture-id", "fixture-secret"))

    async def read_page(_client, url, params):
        assert url.endswith("/v2/stocks/bars")
        assert params["feed"] == "sip"
        assert params["adjustment"] == "raw"
        assert params["asof"] == SESSION.isoformat()
        return {"bars": {"AAPL": [
            {"t": "2026-01-08T05:00:00Z", "c": 100},
            {"t": "2026-01-09T05:00:00Z", "c": 110},
            {"t": "2026-01-10T05:00:00Z", "c": 200},
        ]}}

    monkeypatch.setattr(alpaca_volume_data, "_read_page", read_page)
    assert portfolio_market_quotes._download_us_raw_history(("AAPL",), REFERENCE, SESSION).closes == {
        "AAPL": {REFERENCE: 100, SESSION: 110},
    }


def test_attribution_uses_the_same_replay_when_ledger_changes(portfolio, monkeypatch):
    _, service, risk = portfolio
    account = _account(service)
    _trade(service, account, "AAPL", REFERENCE, "buy", 10, 100)
    old_sale = _trade(service, account, "AAPL", SESSION, "sell", 4, 110)
    monkeypatch.setattr(
        portfolio_sector_pnl, "get_us_portfolio_history_with_splits",
        lambda *_, **__: UsPortfolioHistory({"AAPL": {REFERENCE: 100, SESSION: 110}}, {}),
    )
    build_concentration = risk._build_concentration

    def write_after_replay(*args, **kwargs):
        service.delete_trade_event(old_sale["id"])
        _trade(service, account, "AAPL", SESSION, "sell", 4, 90)
        monkeypatch.setattr(risk, "_build_concentration", build_concentration)
        return build_concentration(*args, **kwargs)

    monkeypatch.setattr(risk, "_build_concentration", write_after_replay)
    original = _attribution(risk, account=account)
    updated = _attribution(risk, account=account)
    assert original["total_pnl_base"] == 100
    assert updated["total_pnl_base"] == 20


def test_sector_reclassification_preserves_cent_rounded_total(portfolio, monkeypatch):
    _, service, risk = portfolio
    account = _account(service)
    for symbol in ["AAPL", "MSFT"]:
        _trade(service, account, symbol, REFERENCE, "buy", 1, 100)
    monkeypatch.setattr(
        portfolio_sector_pnl, "get_us_portfolio_history_with_splits",
        lambda *_, **__: UsPortfolioHistory(
            {symbol: {REFERENCE: 100, SESSION: 100.006} for symbol in ["AAPL", "MSFT"]}, {},
        ),
    )
    monkeypatch.setattr(portfolio_sector_pnl, "get_us_portfolio_sectors", lambda *_, **__: {})
    unknown = _attribution(risk, account=account)
    monkeypatch.setattr(
        portfolio_sector_pnl, "get_us_portfolio_sectors",
        lambda *_, **__: {"AAPL": UsSector("available", "A"), "MSFT": UsSector("available", "B")},
    )
    separate = _attribution(risk, account=account)
    assert unknown["total_pnl_base"] == separate["total_pnl_base"] == 0.01
    assert separate["rows"] == [
        {"sector": "A", "pnl_base": 0.01, "position_count": 1},
        {"sector": "B", "pnl_base": 0.0, "position_count": 1},
    ]
