"""US watchlist session boundaries and persisted quote refresh behavior."""

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.services import watchlist_quotes as quotes
from src.services import watchlist_extended_quotes as extended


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


def _freeze_schedule(monkeypatch, tmp_path, when, *, quotes_enabled=True, hourly=True, delay=16):
    from src.services import us_session_scheduler

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            stamp = datetime.fromisoformat(when)
            return stamp.astimezone(tz) if tz else stamp.replace(tzinfo=None)

    monkeypatch.setattr(quotes, "datetime", FrozenDateTime)
    monkeypatch.setattr(quotes, "_snapshot_path", lambda: tmp_path / "quotes.json")
    monkeypatch.setenv("DSA_WATCHLIST_AUTO_QUOTES_ENABLED", str(quotes_enabled))
    monkeypatch.setattr(us_session_scheduler, "us_session_report_schedule", lambda _config: (hourly, delay))


@pytest.mark.parametrize(
    "when, next_hourly, next_review",
    [
        ("2026-12-04T14:29:59+00:00", "2026-12-04T14:30:00+00:00", "2026-12-04T21:16:00+00:00"),
        ("2026-12-04T14:30:00+00:00", "2026-12-04T15:30:00+00:00", "2026-12-04T21:16:00+00:00"),
        ("2026-12-04T20:45:00+00:00", "2026-12-07T14:30:00+00:00", "2026-12-04T21:16:00+00:00"),
        ("2026-12-04T21:15:59+00:00", "2026-12-07T14:30:00+00:00", "2026-12-04T21:16:00+00:00"),
        ("2026-12-04T21:16:00+00:00", "2026-12-07T14:30:00+00:00", "2026-12-07T21:16:00+00:00"),
        ("2026-12-05T16:45:00+00:00", "2026-12-07T14:30:00+00:00", "2026-12-07T21:16:00+00:00"),
        ("2026-11-26T16:00:00+00:00", "2026-11-27T14:30:00+00:00", "2026-11-27T18:16:00+00:00"),
        ("2026-11-27T18:00:00+00:00", "2026-11-30T14:30:00+00:00", "2026-11-27T18:16:00+00:00"),
        ("2026-11-27T18:16:00+00:00", "2026-11-30T14:30:00+00:00", "2026-11-30T21:16:00+00:00"),
    ],
)
def test_public_watchlist_schedule_reports_only_future_nominal_kickoffs(when, next_hourly, next_review, tmp_path, monkeypatch):
    _freeze_schedule(monkeypatch, tmp_path, when)

    response = quotes.read_watchlist_quotes(["AAPL.US"])
    assert response.auto_quotes_enabled and response.hourly_analysis_enabled
    assert response.next_refresh_at == response.next_analysis_at
    assert response.next_analysis_at.isoformat() == next_hourly
    assert response.next_review_at.isoformat() == next_review
    assert response.next_analysis_at > datetime.fromisoformat(when)
    assert response.next_review_at > datetime.fromisoformat(when)


def test_public_watchlist_schedule_respects_independent_jobs_and_eligible_symbols(tmp_path, monkeypatch):
    now = "2026-12-04T14:45:00+00:00"
    _freeze_schedule(monkeypatch, tmp_path, now, quotes_enabled=False, delay=None)
    response = quotes.read_watchlist_quotes(["MSFT"])
    assert not response.auto_quotes_enabled and response.hourly_analysis_enabled
    assert response.next_refresh_at is None and response.next_review_at is None
    assert response.next_analysis_at is not None
    assert response.next_scheduled_extended_refresh_at is None
    assert response.next_market_phase_at.isoformat() == "2026-12-04T21:00:00+00:00"

    _freeze_schedule(monkeypatch, tmp_path, now, hourly=False)
    response = quotes.read_watchlist_quotes(["MSFT"])
    assert response.auto_quotes_enabled and not response.hourly_analysis_enabled
    assert response.next_refresh_at is not None and response.next_review_at is not None
    assert response.next_analysis_at is None

    _freeze_schedule(monkeypatch, tmp_path, now)
    response = quotes.read_watchlist_quotes(["600519"])
    assert response.next_refresh_at is None and response.next_analysis_at is None
    assert response.next_review_at is not None
    assert response.next_scheduled_extended_refresh_at is None
    assert response.regular_session_open_at is not None
    index_only = quotes.read_watchlist_quotes(["^GSPC"])
    assert index_only.next_refresh_at is not None and index_only.next_analysis_at is None

    monkeypatch.setattr(quotes.trading_calendar, "_XCALS_AVAILABLE", False)
    response = quotes.read_watchlist_quotes(["MSFT"])
    assert response.market_state == "unknown"
    assert response.next_refresh_at is None and response.next_analysis_at is None and response.next_review_at is None
    assert response.next_market_phase_at is None and response.next_scheduled_extended_refresh_at is None
    assert response.regular_session_open_at is None and response.regular_session_close_at is None


@pytest.mark.parametrize(
    "when, state, phase, boundary, nominal, regular_open, regular_close",
    [
        ("2026-12-07T08:59:59Z", "closed", None, "2026-12-07T09:00Z", "2026-12-07T09:00Z", "2026-12-07T14:30Z", "2026-12-07T21:00Z"),
        ("2026-12-07T09:00:00Z", "closed", "premarket", "2026-12-07T14:30Z", "2026-12-07T09:05Z", "2026-12-07T14:30Z", "2026-12-07T21:00Z"),
        ("2026-12-07T14:29:00Z", "closed", "premarket", "2026-12-07T14:30Z", "2026-12-07T21:00Z", "2026-12-07T14:30Z", "2026-12-07T21:00Z"),
        ("2026-12-07T14:30:00Z", "open", None, "2026-12-07T21:00Z", "2026-12-07T21:00Z", "2026-12-07T14:30Z", "2026-12-07T21:00Z"),
        ("2026-12-07T15:00:00Z", "open", None, "2026-12-07T21:00Z", "2026-12-07T21:00Z", "2026-12-07T14:30Z", "2026-12-07T21:00Z"),
        ("2026-12-07T21:00:00Z", "closed", "postmarket", "2026-12-08T01:00Z", "2026-12-07T21:05Z", "2026-12-07T14:30Z", "2026-12-07T21:00Z"),
        ("2026-12-08T00:58:00Z", "closed", "postmarket", "2026-12-08T01:00Z", "2026-12-08T09:00Z", "2026-12-07T14:30Z", "2026-12-07T21:00Z"),
        ("2026-12-08T01:00:00Z", "closed", None, "2026-12-08T09:00Z", "2026-12-08T09:00Z", "2026-12-07T14:30Z", "2026-12-07T21:00Z"),
        ("2026-11-26T15:00:00Z", "closed", None, "2026-11-27T09:00Z", "2026-11-27T09:00Z", None, None),
        ("2026-11-27T17:59:59Z", "open", None, "2026-11-27T18:00Z", "2026-11-27T18:00Z", "2026-11-27T14:30Z", "2026-11-27T18:00Z"),
        ("2026-11-27T18:00:00Z", "closed", "postmarket", "2026-11-27T22:00Z", "2026-11-27T18:05Z", "2026-11-27T14:30Z", "2026-11-27T18:00Z"),
        ("2026-11-27T21:58:00Z", "closed", "postmarket", "2026-11-27T22:00Z", "2026-11-30T09:00Z", "2026-11-27T14:30Z", "2026-11-27T18:00Z"),
        ("2026-11-27T22:00:00Z", "closed", None, "2026-11-30T09:00Z", "2026-11-30T09:00Z", "2026-11-27T14:30Z", "2026-11-27T18:00Z"),
        ("2026-11-28T15:00:00Z", "closed", None, "2026-11-30T09:00Z", "2026-11-30T09:00Z", None, None),
        ("2026-03-09T14:00:00Z", "open", None, "2026-03-09T20:00Z", "2026-03-09T20:00Z", "2026-03-09T13:30Z", "2026-03-09T20:00Z"),
    ],
)
def test_watchlist_clock_metadata_follows_exchange_phase_and_skips_catchup(
    when, state, phase, boundary, nominal, regular_open, regular_close, tmp_path, monkeypatch,
):
    _freeze_schedule(monkeypatch, tmp_path, when)
    monkeypatch.setattr(extended, "fetch_extended_watchlist_quotes", lambda *args, **kwargs: pytest.fail("read fetched a quote"))

    result = quotes.read_watchlist_quotes(["AAPL"])

    assert (result.market_state, result.extended_market_phase) == (state, phase)
    assert result.next_market_phase_at == datetime.fromisoformat(boundary)
    assert result.next_scheduled_extended_refresh_at == datetime.fromisoformat(nominal)
    assert result.regular_session_open_at == (datetime.fromisoformat(regular_open) if regular_open else None)
    assert result.regular_session_close_at == (datetime.fromisoformat(regular_close) if regular_close else None)
    if when == "2026-12-07T15:00:00Z":
        assert result.next_extended_refresh_at == datetime.fromisoformat(when) + timedelta(seconds=30)
        assert result.next_refresh_at == datetime.fromisoformat("2026-12-07T15:30Z")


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
    [("2026-12-03", None), (None, "2026-12-03T21:00:00Z")],
)
def test_last_sessions_quote_is_stale_when_fetched_this_session(provider_date, provider_timestamp):
    manager = SimpleNamespace(get_realtime_quote=lambda *args, **kwargs: SimpleNamespace(
        price=230.0, quote_date=provider_date, provider_timestamp=provider_timestamp,
        fetched_at="2026-12-04T14:30:00Z", is_stale=False,
    ))
    quote = quotes._fetch_quote(manager, "AAPL", date(2026, 12, 4)).quote
    assert quote.stale is True
    assert quote.fetched_at.isoformat() == "2026-12-04T14:30:00+00:00"
    assert quote.provider_timestamp is None if provider_timestamp is None else quote.provider_timestamp is not None


@pytest.mark.parametrize("observed", ["2026-12-04T13:00:00Z", "2026-12-04T22:30:00Z"])
def test_regular_refresh_excludes_explicit_extended_hours_timestamps(observed):
    manager = SimpleNamespace(get_realtime_quote=lambda *args, **kwargs: SimpleNamespace(
        price=230.0, change_pct=1.4, provider_timestamp=observed,
    ))
    assert quotes._fetch_quote(manager, "AAPL", date(2026, 12, 4)) is None


def _extended_row(code, session, *, price=110.0, timestamp=None, phase=None, reference_date=None):
    time = timestamp if timestamp is not None else session.starts_at + timedelta(minutes=7)
    return SimpleNamespace(
        stock_code=code, session_date=session.session_date, phase=phase or session.phase,
        current_price=price, change_percent=900.0, provider_timestamp=time, observed_through=time,
        source="alpaca_iex", price_kind="trade", reference_price=100.0,
        reference_date=reference_date or session.reference_session_date, reference_source="yfinance",
    )


def _extended_test_config(monkeypatch, symbols):
    from src import config
    from src.services import alpaca_volume_data

    cfg = SimpleNamespace(stock_list=symbols, refresh_stock_list=lambda: None)
    monkeypatch.setattr(config, "get_config", lambda: cfg)
    monkeypatch.setattr(alpaca_volume_data, "alpaca_volume_configured", lambda: False)
    return cfg


def test_weekend_cold_backfill_is_durable_coalesced_and_dated(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.deps import get_system_config_service
    from api.v1.endpoints import stocks

    weekend = "2026-12-05T16:00:00+00:00"
    now = datetime.fromisoformat(weekend)
    _freeze_schedule(monkeypatch, tmp_path, weekend)
    _extended_test_config(monkeypatch, ["AAPL.US", "MSFT", "^GSPC", "600519"])
    calls = []

    def fetch(symbols, *, session, now, config):
        calls.append((session.phase, session.session_date, symbols))
        if "AAPL" not in symbols:
            return {}
        timestamp = session.ends_at - timedelta(minutes=1)
        return {"AAPL": _extended_row("AAPL", session, timestamp=timestamp)}

    monkeypatch.setattr(extended, "fetch_extended_watchlist_quotes", fetch)
    snapshot = quotes.read_watchlist_quotes(["AAPL", "MSFT"])
    assert snapshot.session_date == date(2026, 12, 4)
    assert snapshot.extended_market_phase is None
    assert snapshot.quotes == []
    assert snapshot.next_extended_refresh_at == now + timedelta(seconds=30)
    assert calls == []

    quotes._refresh_extended_due(now)
    assert calls == [
        ("premarket", date(2026, 12, 4), ("AAPL", "MSFT")),
        ("postmarket", date(2026, 12, 4), ("AAPL", "MSFT")),
    ]
    quotes._refresh_extended_due(now + timedelta(minutes=1))
    assert len(calls) == 2
    app = FastAPI()
    app.include_router(stocks.router, prefix="/api/v1/stocks")
    app.dependency_overrides[get_system_config_service] = lambda: SimpleNamespace(
        get_watchlist_snapshot=lambda: (["AAPL", "MSFT"], "test"),
    )
    with TestClient(app) as client:
        response = client.get("/api/v1/stocks/watchlist/quotes")
    assert response.status_code == 200
    snapshot = response.json()
    row, = snapshot["quotes"]
    assert row["current_price"] is None and row["change_percent"] is None and row["stale"]
    assert row["fetched_at"] == "2026-12-05T16:00:00Z"
    assert row["pre_market"]["provider_timestamp"] == "2026-12-04T14:29:00Z"
    assert row["post_market"]["provider_timestamp"] == "2026-12-05T00:59:00Z"
    assert row["post_market"]["session_date"] == "2026-12-04"
    assert row["pre_market"]["reference_date"] == "2026-12-03"
    assert row["post_market"]["reference_date"] == "2026-12-04"
    assert row["post_market"]["change_percent"] == pytest.approx(10)
    assert snapshot["next_extended_refresh_at"] == "2026-12-05T16:30:00Z"
    assert snapshot["next_market_phase_at"] == snapshot["next_scheduled_extended_refresh_at"] == "2026-12-07T09:00:00Z"
    assert snapshot["regular_session_open_at"] is None and snapshot["regular_session_close_at"] is None
    assert len(calls) == 2

    # Both retry counters were persisted. Only the missing symbol retries,
    # and there is no third attempt after another half hour.
    quotes._refresh_extended_due(now + timedelta(minutes=30))
    quotes._refresh_extended_due(now + timedelta(hours=1))
    assert calls[-2:] == [
        ("premarket", date(2026, 12, 4), ("MSFT",)),
        ("postmarket", date(2026, 12, 4), ("MSFT",)),
    ]
    assert len(calls) == 4
    _freeze_schedule(monkeypatch, tmp_path, "2026-12-07T05:05:00+00:00")
    monday = quotes.read_watchlist_quotes(["AAPL", "MSFT"])
    assert monday.session_date == date(2026, 12, 7)
    assert monday.quotes == []
    assert monday.next_extended_refresh_at == datetime.fromisoformat("2026-12-07T09:00:00+00:00")


def test_extended_worker_keeps_regular_slot_and_fills_new_symbols_in_same_phase_slot(tmp_path, monkeypatch):
    at = "2026-11-27T18:09:00+00:00"
    now = datetime.fromisoformat(at)
    _freeze_schedule(monkeypatch, tmp_path, at)
    cfg = _extended_test_config(monkeypatch, ["AAPL"])
    calls = []

    def fetch(symbols, *, session, now, config):
        calls.append((session.phase, symbols))
        return {
            code: _extended_row(
                code, session,
                reference_date=date(2026, 11, 24) if code == "MSFT" else None,
                phase="regular" if code == "BAD" else session.phase,
            ) for code in symbols
        }

    monkeypatch.setattr(extended, "fetch_extended_watchlist_quotes", fetch)
    quotes._save_snapshot(tmp_path / "quotes.json", {
        "quotes": {
            "AAPL": {
                "stock_code": "AAPL", "current_price": 100, "change_percent": 2,
                "fetched_at": "2026-11-27T18:01:00Z", "provider_timestamp": "2026-11-27T18:00:00Z",
                "stale": False,
            },
            "MSFT": {
                "stock_code": "MSFT", "current_price": 999, "change_percent": 9,
                "fetched_at": "2026-11-27T18:02:00Z", "provider_timestamp": "2026-11-27T18:01:00Z",
                "stale": False,
            },
        },
    })
    quotes._refresh_extended_due(now)
    quotes._refresh_extended_due(now + timedelta(seconds=10))
    cfg.stock_list = ["AAPL", "MSFT", "BAD"]
    quotes._refresh_extended_due(now + timedelta(seconds=20))
    assert calls == [
        ("premarket", ("AAPL",)), ("postmarket", ("AAPL",)),
        ("premarket", ("MSFT", "BAD")), ("postmarket", ("MSFT", "BAD")),
    ]
    # Move the HTTP read forward past actual retrieval of the added symbols.
    _freeze_schedule(monkeypatch, tmp_path, "2026-11-27T18:09:21+00:00")
    snapshot = quotes.read_watchlist_quotes(cfg.stock_list).model_dump(mode="json")
    assert snapshot["market_state"] == "closed"
    assert snapshot["extended_market_phase"] == "postmarket"
    assert snapshot["next_extended_refresh_at"] == "2026-11-27T13:10:00-05:00"
    assert snapshot["next_refresh_at"] == "2026-11-30T14:30:00Z"
    aapl, msft = snapshot["quotes"]
    assert aapl["current_price"] == 100 and aapl["post_market"]["price"] == 110
    assert msft["current_price"] is None and msft["post_market"]["price"] == 110
    assert msft["post_market"]["change_percent"] is None and msft["post_market"]["reference_date"] is None
    assert len(calls) == 4


def test_worker_records_actual_us_equity_retrieval_by_provider_without_schema_changes(tmp_path, monkeypatch):
    from data_provider import base
    from data_provider.realtime_types import RealtimeSource
    from src import config

    def at(hhmm):
        return datetime.fromisoformat(f"2026-12-04T{hhmm}+00:00")

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = at("16:15")
            return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)

    responses = {
        "AAPL": SimpleNamespace(
            price=200, source=RealtimeSource.FINNHUB, fetched_at="2026-12-04T14:40:00Z",
            provider_timestamp="2026-12-03T21:00:00Z", is_stale=True,
        ),
        "MSFT": SimpleNamespace(price=400, source="yfinance", fetched_at="2026-12-04T15:12:00Z"),
        "IBM": SimpleNamespace(price=250, source="longbridge", fetched_at="2026-12-04T15:05:00Z"),
        "CAT": SimpleNamespace(price=350, source="alphavantage"),
        "ORCL": SimpleNamespace(price=250, source="finnhub", fetched_at="2026-12-04T16:16:00Z"),
        "GLD": SimpleNamespace(price=400, source="alphavantage", fetched_at="2026-12-04T15:15:00Z", cache_hit=True),
        "SPY": SimpleNamespace(price=400, source="finnhub", fetched_at="2026-12-04T14:25:00Z"),
        "V": SimpleNamespace(price=300, source="stooq", fetched_at="2026-12-04T15:15:00Z"),
        "^GSPC": SimpleNamespace(price=5000, source="yfinance", fetched_at="2026-12-04T15:30:00Z"),
    }
    symbols = list(responses)
    cfg = SimpleNamespace(
        stock_list=symbols,
        database_path=str(tmp_path / "analysis.db"),
        refresh_stock_list=lambda: None,
    )
    manager = SimpleNamespace(get_realtime_quote=lambda code, **kwargs: responses.get(code))
    monkeypatch.setattr(config, "get_config", lambda: cfg)
    monkeypatch.setattr(base, "DataFetcherManager", lambda: manager)
    monkeypatch.setattr(quotes, "datetime", FrozenDateTime)
    (tmp_path / "analysis.db.watchlist-quotes.json").write_text(json.dumps({
        "quotes": {}, "provider_successes": {"yfinance": "2099-01-01T00:00:00Z"},
    }), encoding="utf-8")

    quotes._refresh_due(at("15:15"))
    expected = {"yfinance": at("15:12"), "longbridge": at("15:05"), "finnhub": at("14:40")}
    assert quotes.read_watchlist_provider_successes(since=at("14:30"), until=at("15:12")) == expected
    assert quotes.read_watchlist_provider_successes(since=at("15:12"), until=at("15:12")) == {
        "yfinance": at("15:12"),
    }
    assert quotes.read_watchlist_provider_successes(since=at("15:00"), until=at("15:11")) == {
        "longbridge": at("15:05"),
    }
    public_quote = quotes.read_watchlist_quotes(["MSFT"]).quotes[0]
    assert "observed_provider" not in public_quote.model_dump()
    assert "source" not in public_quote.model_dump()

    responses.clear()
    quotes._refresh_due(at("15:45"))
    stored = quotes._read_snapshot(tmp_path / "analysis.db.watchlist-quotes.json")
    assert stored["quotes"]["MSFT"]["stale"] is True
    assert stored["provider_successes"] == {provider: stamp.isoformat() for provider, stamp in expected.items()}
    assert quotes.read_watchlist_provider_successes(since=at("14:30"), until=at("16:15")) == expected


def test_provider_success_reader_ignores_legacy_invalid_and_unrecognized_evidence(tmp_path, monkeypatch):
    snapshot = tmp_path / "quotes.json"
    monkeypatch.setattr(quotes, "_snapshot_path", lambda: snapshot)
    since = datetime(2026, 12, 4, tzinfo=timezone.utc)
    until = datetime(2026, 12, 5, tzinfo=timezone.utc)

    assert quotes.read_watchlist_provider_successes(since=since, until=until) == {}
    snapshot.write_text(json.dumps({
        "quotes": {"IBM": {"source": "yfinance", "fetched_at": "2026-12-04T15:00:00Z"}},
        "updated_at": "2026-12-04T15:00:00Z",
    }), encoding="utf-8")
    assert quotes.read_watchlist_provider_successes(since=since, until=until) == {}
    snapshot.write_text(json.dumps({
        "quotes": {},
        "provider_successes": {
            "yfinance": "2026-12-04T10:20:00-05:00",
            "finnhub": "2026-12-04T15:00:00",
            "alphavantage": "0001-01-01T00:00:00+01:00",
            "longbridge": "2026-12-06T15:00:00Z",
            "stooq": "2026-12-04T15:00:00Z",
        },
    }), encoding="utf-8")
    assert quotes.read_watchlist_provider_successes(since=since, until=until) == {
        "yfinance": datetime(2026, 12, 4, 15, 20, tzinfo=timezone.utc),
    }
    assert quotes.read_watchlist_provider_successes(since=since.replace(tzinfo=None), until=until) == {}
    snapshot.write_text("not JSON", encoding="utf-8")
    assert quotes.read_watchlist_provider_successes(since=since, until=until) == {}
