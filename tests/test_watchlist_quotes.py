"""US watchlist session boundaries and persisted quote refresh behavior."""

from datetime import date, datetime
from types import SimpleNamespace

import pytest

from src.services import watchlist_quotes as quotes


@pytest.mark.parametrize(
    "when, market_state, current, next_refresh",
    [
        ("2026-12-04T14:29:00+00:00", "closed", None, "2026-12-04T14:30:00+00:00"),
        ("2026-12-04T14:45:00+00:00", "open", "2026-12-04T14:30:00+00:00", "2026-12-04T15:30:00+00:00"),
        ("2026-12-04T20:40:00+00:00", "open", "2026-12-04T20:30:00+00:00", "2026-12-07T14:30:00+00:00"),
        ("2026-12-04T21:00:00+00:00", "closed", None, "2026-12-07T14:30:00+00:00"),
        ("2026-12-05T16:00:00+00:00", "closed", None, "2026-12-07T14:30:00+00:00"),
        ("2026-11-26T16:00:00+00:00", "closed", None, "2026-11-27T14:30:00+00:00"),
        ("2026-11-27T17:45:00+00:00", "open", "2026-11-27T17:30:00+00:00", "2026-11-30T14:30:00+00:00"),
        ("2026-11-27T18:00:00+00:00", "closed", None, "2026-11-30T14:30:00+00:00"),
        ("2026-03-09T13:45:00+00:00", "open", "2026-03-09T13:30:00+00:00", "2026-03-09T14:30:00+00:00"),
    ],
)
def test_session_slots_follow_nyse_calendar(when, market_state, current, next_refresh):
    slot = quotes._session_slot(datetime.fromisoformat(when))
    assert slot.market_state == market_state
    assert (slot.current.isoformat() if slot.current else None) == current
    assert slot.next.isoformat() == next_refresh


def test_missing_calendar_is_fail_closed(monkeypatch):
    monkeypatch.setattr(quotes.trading_calendar, "_XCALS_AVAILABLE", False)
    slot = quotes._session_slot(datetime.fromisoformat("2026-12-04T17:45:00+00:00"))
    assert slot.market_state == "unknown"
    assert slot.current is None
    assert slot.next is None


def test_us_symbols_keep_order_and_canonicalize_ticker_aliases():
    assert quotes._us_symbols(["aapl.us", "BRK-B", "AAPL", "BRK.B", "600519.SH", "^GSPC", "700.HK"]) == [
        "AAPL", "BRK.B", "^GSPC",
    ]


def test_hourly_refresh_uses_current_us_watchlist_and_retains_last_good_quote(tmp_path, monkeypatch, caplog):
    from data_provider import base
    from src import config

    requested = []
    responses = {
        "AAPL": SimpleNamespace(price=230.0, change_pct=1.4, provider_timestamp="2026-12-04T14:40:00Z"),
        "NVDA": SimpleNamespace(price=170.0, change_pct=-0.6),
    }

    class Manager:
        def get_realtime_quote(self, code, *, log_final_failure):
            assert log_final_failure is False
            requested.append(code)
            return responses.get(code)

    cfg = SimpleNamespace(
        stock_list=["aapl", "NVDA", "AAPL", "600519"],
        database_path=str(tmp_path / "stock_analysis.db"),
        refresh_stock_list=lambda: None,
    )
    monkeypatch.setattr(config, "get_config", lambda: cfg)
    monkeypatch.setattr(base, "DataFetcherManager", Manager)
    caplog.set_level("INFO", logger=quotes.__name__)

    quotes._refresh_due(datetime.fromisoformat("2026-12-04T14:40:00+00:00"))
    quotes._refresh_due(datetime.fromisoformat("2026-12-04T14:55:00+00:00"))
    quotes._refresh_due(datetime.fromisoformat("2026-12-05T14:55:00+00:00"))
    assert sorted(requested) == ["AAPL", "NVDA"]
    assert "requested=2 updated=2 retained=0" in caplog.text
    assert "AAPL" not in caplog.text

    responses["AAPL"] = None
    responses["NVDA"] = SimpleNamespace(price=float("nan"))
    quotes._refresh_due(datetime.fromisoformat("2026-12-04T15:40:00+00:00"))
    assert len(requested) == 4
    assert "requested=2 updated=0 retained=2" in caplog.text
    stored = quotes._read_snapshot(tmp_path / "stock_analysis.db.watchlist-quotes.json")
    assert stored["quotes"]["AAPL"]["current_price"] == 230.0
    assert stored["quotes"]["AAPL"]["provider_timestamp"] == "2026-12-04T14:40:00Z"
    assert stored["quotes"]["AAPL"]["stale"] is True
    assert stored["quotes"]["NVDA"]["current_price"] == 170.0
    assert stored["quotes"]["NVDA"]["provider_timestamp"] is None
    assert [q.stock_code for q in quotes.read_watchlist_quotes(["600519", "NVDA"]).quotes] == ["NVDA"]


@pytest.mark.parametrize(
    "provider_date, provider_timestamp",
    [("2026-12-03", None), (None, "2026-12-04T01:00:00Z")],
)
def test_last_sessions_quote_is_stale_when_fetched_this_session(provider_date, provider_timestamp):
    manager = SimpleNamespace(get_realtime_quote=lambda *args, **kwargs: SimpleNamespace(
        price=230.0, quote_date=provider_date, provider_timestamp=provider_timestamp,
        fetched_at="2026-12-04T14:30:00Z", is_stale=False,
    ))
    quote = quotes._fetch_quote(manager, "AAPL", date(2026, 12, 4))
    assert quote.stale is True
    assert quote.fetched_at.isoformat() == "2026-12-04T14:30:00+00:00"
    assert quote.provider_timestamp is None if provider_timestamp is None else quote.provider_timestamp is not None
