"""Exercise the scorecard quote contract with isolated storage and offline providers."""

import sys
from datetime import date, datetime, timezone
from threading import Event
from types import SimpleNamespace

import pandas as pd
import pytest

from src.services import screening_scorecard_prices as prices
from src.storage import DatabaseManager


_DAYS = (date(2025, 8, 27), date(2025, 8, 28), date(2025, 8, 29))
_CLOSE = datetime(2025, 8, 29, 20, tzinfo=timezone.utc)


def _rows(source, dates=_DAYS):
    return {day: prices.ScorecardDailyBar(100 + idx, 102 + idx, source) for idx, day in enumerate(dates)}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(prices, "_utc_now", lambda: datetime(2025, 8, 29, 20, 18, tzinfo=timezone.utc))
    monkeypatch.setattr(prices, "_RESPONSE_WAIT_SECONDS", 1.0)
    url = f"sqlite:///{tmp_path / 'scorecard.sqlite'}"
    db = DatabaseManager(url)
    yield db, url
    db._engine.dispose()


def test_uses_one_adjusted_provider_window_per_ticker_and_persists_benchmark(store, monkeypatch):
    db, url = store
    calls = []

    def alpaca(symbols, sessions, close):
        calls.append(("alpaca", symbols, sessions, close))
        return {"AAPL": _rows(prices._ALPACA, _DAYS[:2]), "SPY": _rows(prices._ALPACA)}

    def yahoo(symbols, sessions):
        calls.append(("yahoo", symbols, sessions))
        return {symbol: _rows(prices._YAHOO) for symbol in symbols}

    monkeypatch.setattr(prices, "_alpaca_prices", alpaca)
    monkeypatch.setattr(prices, "_yahoo_prices", yahoo)

    result = prices.get_scorecard_prices(db, ["AAPL", "AAPL.US", "INVALID-PAIR"], sessions=_DAYS)
    assert set(result.bars) == {"AAPL", "SPY"}
    assert not result.refresh_pending
    assert result.price_basis == "split_dividend_adjusted"
    assert result.bars["AAPL"] == _rows(prices._YAHOO)
    assert result.bars["SPY"] == _rows(prices._ALPACA)
    assert calls == [("alpaca", ("SPY", "AAPL"), _DAYS, _CLOSE), ("yahoo", ("AAPL",), _DAYS)]

    second_instance = DatabaseManager(url)
    try:
        assert prices.get_scorecard_prices(second_instance, ["AAPL"], sessions=_DAYS) == result
        assert len(calls) == 2
    finally:
        second_instance._engine.dispose()


def test_empty_half_windows_are_not_stitched_or_given_missing_prices(store, monkeypatch):
    db, _ = store
    monkeypatch.setattr(prices, "_alpaca_prices", lambda *args: {"AAPL": _rows(prices._ALPACA, (_DAYS[0],)),
                                                               "SPY": _rows(prices._ALPACA)})
    monkeypatch.setattr(prices, "_yahoo_prices", lambda *args: {"AAPL": _rows(prices._YAHOO, _DAYS[1:])})
    result = prices.get_scorecard_prices(db, ["AAPL"], sessions=_DAYS)

    assert result.bars["AAPL"] == _rows(prices._ALPACA, (_DAYS[0],))
    assert _DAYS[2] not in result.bars["AAPL"]
    assert len(result.bars["SPY"]) == 3


def test_still_forming_or_unverified_sessions_never_trigger_providers(store, monkeypatch):
    db, _ = store
    attempts = []
    monkeypatch.setattr(prices, "_alpaca_prices", lambda *args: attempts.append(args) or {})
    before_settled = datetime(2025, 8, 29, 20, 15, 29, tzinfo=timezone.utc)
    monkeypatch.setattr(prices, "_utc_now", lambda: before_settled)
    settling = prices.get_scorecard_prices(db, ["AAPL"], sessions=_DAYS)
    assert settling.bars == {} and settling.refresh_pending
    monkeypatch.setattr(prices, "_utc_now", lambda: datetime(2025, 8, 29, 19, 59, tzinfo=timezone.utc))
    active = prices.get_scorecard_prices(db, ["AAPL"], sessions=_DAYS)
    assert active.bars == {} and not active.refresh_pending
    monkeypatch.setattr(prices, "_utc_now", lambda: datetime(2025, 9, 2, 21, tzinfo=timezone.utc))
    assert prices.get_scorecard_prices(db, ["AAPL"], sessions=(_DAYS[0], _DAYS[2])).bars == {}
    holiday = date(2025, 9, 1)
    assert prices.get_scorecard_prices(db, ["AAPL"], sessions=(*_DAYS, holiday)).bars == {}
    assert attempts == []


def test_sip_query_respects_exact_session_window_and_rejects_invalid_rows(monkeypatch):
    called = []

    async def response(_client, url, params):
        called.append((url, params))
        return {"bars": {
            "SPY": [
                {"t": "2025-08-27T04:00:00Z", "o": 95, "c": 100},
                {"t": "2025-08-28T04:00:00Z", "o": float("nan"), "c": 105},
                {"t": "2025-08-29T20:01:00Z", "o": 108, "c": 109},
                {"t": "2025-09-01T04:00:00Z", "o": 110, "c": 112},
            ],
            "AAPL": [
                {"t": "2025-08-27T04:00:00Z", "o": 95, "c": 100},
                {"t": "2025-08-27T04:00:00Z", "o": 96, "c": 100},
            ],
            "UNASKED": [{"t": "2025-08-29T04:00:00Z", "o": 10, "c": 11}],
        }, "next_page_token": None}

    monkeypatch.setattr(prices, "_read_page", response)
    monkeypatch.setattr(prices, "_credentials", lambda: ("synthetic-key", "synthetic-secret"))
    observed = prices._alpaca_prices(("SPY", "AAPL"), _DAYS, _CLOSE)
    assert observed == {"SPY": {_DAYS[0]: prices.ScorecardDailyBar(95, 100, prices._ALPACA)}, "AAPL": {}}
    url, params = called[0]
    assert url == "https://data.alpaca.markets/v2/stocks/bars"
    assert params["symbols"] == "SPY,AAPL" and params["adjustment"] == "all" and params["feed"] == "sip"
    assert params["start"] == "2025-08-27T04:00:00+00:00" and params["end"] == _CLOSE.isoformat()
    assert params["asof"] == "2025-08-27"


def test_yahoo_requests_dividend_adjusted_ohlc_and_checks_class_symbols(monkeypatch):
    called = []
    frame = pd.DataFrame({("BRK-B", "Open"): [20, 21], ("BRK-B", "Close"): [22, 23]},
                         index=pd.to_datetime(["2025-08-27", "2025-09-01"]))
    frame.loc[pd.NaT] = [24, 25]

    def download(symbols, **kwargs):
        called.append((symbols, kwargs))
        return frame

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=download))
    observed = prices._yahoo_prices(("BRK.B", "SPY"), _DAYS)
    assert observed == {"BRK.B": {_DAYS[0]: prices.ScorecardDailyBar(20, 22, prices._YAHOO)}}
    symbols, options = called[0]
    assert symbols == ["BRK-B", "SPY"]
    assert options["auto_adjust"] is True and options["group_by"] == "ticker"
    assert options["start"] == "2025-08-27" and options["end"] == "2025-08-30"


def test_concurrent_instances_observe_one_pending_lease_and_refill(store, monkeypatch):
    db, url = store
    db_other = DatabaseManager(url)
    seen, release = Event(), Event()
    calls = []

    def alpaca(symbols, sessions, close):
        calls.append(symbols)
        seen.set()
        release.wait(3)
        return {symbol: _rows(prices._ALPACA) for symbol in symbols}

    monkeypatch.setattr(prices, "_alpaca_prices", alpaca)
    monkeypatch.setattr(prices, "_RESPONSE_WAIT_SECONDS", 0.05)
    try:
        assert prices.get_scorecard_prices(db, ["AAPL"], sessions=_DAYS).refresh_pending
        assert seen.wait(1)
        assert prices.get_scorecard_prices(db_other, ["AAPL"], sessions=_DAYS).refresh_pending
        with prices._LOCK:
            jobs = list(prices._JOBS.values())
        release.set()
        for job in jobs:
            job.result(timeout=3)
        result = prices.get_scorecard_prices(db_other, ["AAPL"], sessions=_DAYS)
        assert set(result.bars) == {"AAPL", "SPY"} and not result.refresh_pending
        assert calls == [("SPY", "AAPL")]
    finally:
        release.set()
        db_other._engine.dispose()


def test_missing_yahoo_requests_are_bounded_and_spy_is_not_starved(store, monkeypatch):
    db, _ = store
    attempts = []
    monkeypatch.setattr(prices, "_alpaca_prices", lambda *args: {})
    monkeypatch.setattr(prices, "_yahoo_prices", lambda symbols, _requested: attempts.append(symbols) or {})
    symbols = [f"A{chr(64 + number)}" for number in range(1, 19)]

    assert prices.get_scorecard_prices(db, symbols, sessions=_DAYS).bars == {}
    assert attempts[0][0] == "SPY" and len(attempts[0]) == 12
    assert prices.get_scorecard_prices(db, symbols, sessions=_DAYS).bars == {}
    assert set(attempts[0]).isdisjoint(attempts[1])
    assert prices.get_scorecard_prices(db, symbols, sessions=_DAYS).bars == {}
    assert len(attempts) == 2


def test_fallback_rotates_even_after_negative_cooldown_expires(store, monkeypatch):
    db, _ = store
    attempts = []
    monkeypatch.setattr(prices, "_PARTIAL_COOLDOWN_SECONDS", 0)
    monkeypatch.setattr(prices, "_alpaca_prices", lambda *args: {})
    monkeypatch.setattr(prices, "_yahoo_prices", lambda symbols, _requested: attempts.append(symbols) or {})
    symbols = [f"A{chr(64 + number)}" for number in range(1, 24)]

    prices.get_scorecard_prices(db, symbols, sessions=_DAYS)
    prices.get_scorecard_prices(db, symbols, sessions=_DAYS)
    assert attempts[0][0] == attempts[1][0] == "SPY"
    assert set(attempts[0][1:]).isdisjoint(attempts[1][1:])


def test_later_windows_reuse_exact_archived_earlier_grades_and_ignore_other_gaps(store, monkeypatch):
    db, _ = store
    days = (*_DAYS, *(date(2025, 9, day) for day in (2, 3, 4, 5, 8, 9, 10)))
    calls = []
    monkeypatch.setattr(prices, "_utc_now", lambda: datetime(2025, 9, 11, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(prices, "_PARTIAL_COOLDOWN_SECONDS", 0)

    def alpaca(symbols, sessions, _close):
        calls.append(("alpaca", sessions))
        if len(sessions) == 1:
            return {symbol: _rows(prices._ALPACA, sessions) for symbol in symbols}
        if len(sessions) == 5:
            return {}
        return {
            symbol: _rows(prices._ALPACA, (days[0], days[4], days[9]) if symbol != "AAPL" else (days[0], days[9]))
            for symbol in symbols
        }

    def yahoo(symbols, sessions):
        calls.append(("yahoo", sessions))
        if len(sessions) == 5:
            return {symbol: _rows(prices._YAHOO, (days[0], days[4])) for symbol in symbols}
        return {}

    monkeypatch.setattr(prices, "_alpaca_prices", alpaca)
    monkeypatch.setattr(prices, "_yahoo_prices", lambda symbols, sessions: yahoo(symbols, sessions) if symbols else {})
    short = prices.get_scorecard_prices(db, ["AAPL"], sessions=days[:1])
    medium = prices.get_scorecard_prices(db, ["AAPL"], sessions=days[:5])
    long = prices.get_scorecard_prices(db, ["AAPL", "MSFT"], sessions=days)
    assert long.prior_bars[days[0]]["AAPL"] == short.bars["AAPL"]
    assert long.prior_bars[days[4]]["AAPL"] == medium.bars["AAPL"]
    assert set(long.prior_bars[days[4]]["MSFT"]) == {days[0], days[4]}
    assert set(long.bars["AAPL"]) == {days[0], days[9]}
    assert len(long.bars["SPY"]) == 3
    assert prices.get_scorecard_prices(db, ["AAPL", "MSFT"], sessions=days) == long
    assert calls == [("alpaca", days[:1]), ("alpaca", days[:5]), ("yahoo", days[:5]), ("alpaca", days), ("yahoo", days)]
