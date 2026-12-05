"""Exact closed sessions and coherent source tests for stock comparison evidence."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from src.services import stock_move_comparisons as comparison
from src.services.screening_scorecard_prices import ScorecardDailyBar, ScorecardPriceResult

NY = ZoneInfo("America/New_York")
SATURDAY = datetime(2026, 12, 5, 11, tzinfo=NY)
DATES = (date(2026, 12, 3), date(2026, 12, 4))
YAHOO = "yfinance_adjusted"
ALPACA = "alpaca_sip_all"


def _series(old, new, *, source=YAHOO, previous_source=None):
    return {
        DATES[0]: ScorecardDailyBar(old, old, previous_source or source),
        DATES[1]: ScorecardDailyBar(new, new, source),
    }


def test_verified_sector_market_and_stock_use_one_exact_window(monkeypatch):
    calls = []

    def prices(db, symbols, *, sessions):
        calls.append((db, symbols, sessions))
        return ScorecardPriceResult({
            "BRK.B": _series(100, 102), "SPY": _series(200, 201), "XLF": _series(100, 99),
        })

    monkeypatch.setattr(comparison, "get_scorecard_prices", prices)
    fundamentals = {
        "market": "us", "provider": "yfinance",
        "belong_boards": [{"name": "Financial Services", "type": "行业"}, {"name": "Insurance", "type": "概念"}],
    }
    result = comparison.get_stock_move_comparisons(
        "BRK-B.US", db_manager="db", now=SATURDAY, fundamental_context=fundamentals, target_session="2026-12-04",
    )
    assert calls == [("db", ["BRK.B", "SPY", "XLF"], DATES)]
    assert (result.prior_session_date, result.session_date) == DATES
    assert [row.role for row in result.series] == ["stock", "market", "sector"]
    assert [row.change_pct for row in result.series] == pytest.approx([2, 0.5, -1])
    assert [row.source_url.split("/")[-3] for row in result.series] == ["BRK-B", "SPY", "XLF"]
    assert all(row.basis == "completed_daily_close" and row.price_basis == "split_dividend_adjusted" for row in result.series)


@pytest.mark.parametrize("context", [
    {"market": "us", "provider": "yfinance", "belong_boards": [{"name": "Technology", "type": "概念"}]},
    {"market": "us", "provider": "unverified", "belong_boards": [{"name": "Technology", "type": "行业"}]},
    {"market": "us", "provider": "yfinance", "belong_boards": [
        {"name": "Technology", "type": "行业"}, {"name": "Communication Services", "type": "行业"},
    ]},
])
def test_unverified_sector_uses_only_the_broad_benchmark(context, monkeypatch):
    def prices(db, symbols, *, sessions):
        assert symbols == ["AAPL", "SPY"]
        return ScorecardPriceResult({"AAPL": _series(100, 101), "SPY": _series(200, 200)})

    monkeypatch.setattr(comparison, "get_scorecard_prices", prices)
    result = comparison.get_stock_move_comparisons("AAPL", db_manager="db", now=SATURDAY, fundamental_context=context)
    assert [row.symbol for row in result.series] == ["AAPL", "SPY"]


def test_partial_and_mixed_sources_cannot_be_aligned(monkeypatch):
    monkeypatch.setattr(comparison, "get_scorecard_prices", lambda *a, **k: ScorecardPriceResult({
        "AAPL": _series(100, 105, source=ALPACA), "SPY": _series(200, 201),
        "XLK": _series(210, 211, source=ALPACA, previous_source=YAHOO),
    }, refresh_pending=True))
    result = comparison.get_stock_move_comparisons("AAPL", db_manager="db", now=SATURDAY, sector="Technology")
    assert result.series == ()
    assert result.refresh_pending

    monkeypatch.setattr(comparison, "get_scorecard_prices", lambda *a, **k: ScorecardPriceResult({
        "AAPL": _series(100, 105, source=ALPACA),
        "SPY": {DATES[1]: ScorecardDailyBar(201, 201, ALPACA)},
        "XLK": _series(210, 211, source=ALPACA),
    }))
    result = comparison.get_stock_move_comparisons("AAPL", db_manager="db", now=SATURDAY, sector="Technology")
    assert [row.symbol for row in result.series] == ["AAPL", "XLK"]
    assert result.series[1].source_url == "https://docs.alpaca.markets/reference/stockbars"


def test_early_close_waits_for_settlement_and_skips_the_holiday(monkeypatch):
    friday, wednesday = date(2026, 11, 27), date(2026, 11, 25)
    calls = []

    def prices(db, symbols, *, sessions):
        calls.append(sessions)
        return ScorecardPriceResult()

    monkeypatch.setattr(comparison, "get_scorecard_prices", prices)
    early = datetime(2026, 11, 27, 13, 10, tzinfo=NY)
    settled = datetime(2026, 11, 27, 13, 16, tzinfo=NY)
    comparison.get_stock_move_comparisons("AAPL", db_manager="db", now=early, target_session=friday)
    comparison.get_stock_move_comparisons("AAPL", db_manager="db", now=settled, target_session=wednesday)
    assert not calls
    comparison.get_stock_move_comparisons("AAPL", db_manager="db", now=settled, target_session=friday)
    assert calls == [(wednesday, friday)]


@pytest.mark.parametrize("symbol", ["600519", "^GSPC", "0700.HK", "SPY"])
def test_ineligible_or_self_comparison_never_fetches(symbol, monkeypatch):
    monkeypatch.setattr(comparison, "get_scorecard_prices", lambda *a, **k: pytest.fail("Unexpected fetch"))
    assert not comparison.get_stock_move_comparisons(symbol, db_manager="db", now=SATURDAY).series
