"""US watchlist session boundaries and persisted quote refresh behavior."""

import json
from datetime import date, datetime, timezone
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

    _freeze_schedule(monkeypatch, tmp_path, now, hourly=False)
    response = quotes.read_watchlist_quotes(["MSFT"])
    assert response.auto_quotes_enabled and not response.hourly_analysis_enabled
    assert response.next_refresh_at is not None and response.next_review_at is not None
    assert response.next_analysis_at is None

    _freeze_schedule(monkeypatch, tmp_path, now)
    response = quotes.read_watchlist_quotes(["600519"])
    assert response.next_refresh_at is None and response.next_analysis_at is None
    assert response.next_review_at is not None
    index_only = quotes.read_watchlist_quotes(["^GSPC"])
    assert index_only.next_refresh_at is not None and index_only.next_analysis_at is None

    monkeypatch.setattr(quotes.trading_calendar, "_XCALS_AVAILABLE", False)
    response = quotes.read_watchlist_quotes(["MSFT"])
    assert response.market_state == "unknown"
    assert response.next_refresh_at is None and response.next_analysis_at is None and response.next_review_at is None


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
    quote = quotes._fetch_quote(manager, "AAPL", date(2026, 12, 4)).quote
    assert quote.stale is True
    assert quote.fetched_at.isoformat() == "2026-12-04T14:30:00+00:00"
    assert quote.provider_timestamp is None if provider_timestamp is None else quote.provider_timestamp is not None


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
