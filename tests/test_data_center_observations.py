"""Only verified persisted events contribute to the public dashboard facts."""

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from src.services import data_center_observations, watchlist_quotes
from src.services.data_center_observations import DataCenterObservation, load_data_center_evidence, load_data_center_observations
from src.storage import AnalysisHistory


NOW = datetime(2026, 12, 4, 20, tzinfo=timezone.utc)


class ObservationDatabase:
    def __init__(self):
        self.engine = create_engine("sqlite://")
        AnalysisHistory.__table__.create(self.engine)

    def get_session(self):
        return Session(self.engine)

    def add(self, code, *, market=None, diagnostic_code=None, runs=(), profile=None, snapshot=None, report_at=NOW):
        if snapshot is None:
            snapshot = json.dumps({
                "private_report_content": "DO NOT EXPOSE",
                "market_phase_summary": {"market": market},
                "diagnostics": {"stock_code": diagnostic_code or code, "provider_runs": list(runs)},
                "us_volume_profile": profile,
            })
        with self.get_session() as session:
            session.add(AnalysisHistory(
                code=code,
                context_snapshot=snapshot,
                created_at=report_at.astimezone().replace(tzinfo=None),
            ))
            session.commit()


def provider_run(provider, operation, minutes, **overrides):
    data_type = {
        "get_realtime_quote": "realtime_quote",
        "get_daily_data": "daily_data",
        "search_stock_news": "news_search",
    }[operation]
    return {
        "provider": provider,
        "operation": operation,
        "data_type": data_type,
        "created_at": (NOW - timedelta(minutes=minutes)).isoformat(),
        "success": True,
        "record_count": 1,
        "error_message_sanitized": "DO NOT EXPOSE",
        **overrides,
    }


def volume_profile(stock_code="AAPL", source="alpaca_sip", **overrides):
    return {
        "status": "available",
        "stock_code": stock_code,
        "source": source,
        "method": "minute_close",
        "session_count": 2,
        "bar_count": 20,
        "total_volume": 1000.0,
        "bins": [{"price_low": 100, "price_high": 105, "volume": 1000.0, "volume_percent": 100.0}],
        "window_start": "2026-12-03T10:00:00-05:00",
        "window_end": "2026-12-04T14:00:00-05:00",
        "retrieved_at": "2026-12-04T19:50:00+00:00",
        **overrides,
    }


def test_load_uses_latest_confirmed_provider_success_per_market():
    db = ObservationDatabase()
    db.add("AAPL", market="us", runs=[
        provider_run("LongbridgeFetcher", "get_realtime_quote", 7),
        provider_run("YfinanceFetcher", "get_daily_data", 5),
        provider_run("Tavily", "search_stock_news", 4),
    ])
    db.add("MSFT", market="us", runs=[
        provider_run("YfinanceFetcher", "get_realtime_quote", 2),
        provider_run("LongbridgeFetcher", "get_realtime_quote", 1, success=False),
        provider_run("Brave", "search_stock_news", 1, record_count=0),
        provider_run("codex_web", "search_stock_news", 2, record_count=2),
        provider_run("codex_web", "search_stock_news", 1, record_count=2, cache_hit=True),
    ])
    db.add("600519", market="cn", runs=[provider_run("AkshareFetcher", "get_realtime_quote", 3)])
    db.add("7203.T", market="jp", runs=[provider_run("YfinanceFetcher", "get_daily_data", 6)])

    actual = load_data_center_observations(db, now=NOW)

    assert actual == {
        ("quote.realtime", "us"): DataCenterObservation("yfinance", "2026-12-04T19:58:00+00:00"),
        ("quote.realtime", "cn"): DataCenterObservation("akshare", "2026-12-04T19:57:00+00:00"),
        ("kline.daily", "us"): DataCenterObservation("yfinance", "2026-12-04T19:55:00+00:00"),
        ("kline.daily", "jp"): DataCenterObservation("yfinance", "2026-12-04T19:54:00+00:00"),
        ("news.events", "us"): DataCenterObservation("codex_web", "2026-12-04T19:58:00+00:00"),
    }
    assert asdict(actual[("quote.realtime", "us")]) == {
        "provider": "yfinance", "last_success": "2026-12-04T19:58:00+00:00", "status": "ok",
    }
    assert load_data_center_evidence(db, now=NOW).providers == {
        ("longbridge", "us"): DataCenterObservation("longbridge", "2026-12-04T19:53:00+00:00"),
        ("yfinance", "us"): DataCenterObservation("yfinance", "2026-12-04T19:58:00+00:00"),
        ("yfinance", "jp"): DataCenterObservation("yfinance", "2026-12-04T19:54:00+00:00"),
        ("akshare", "cn"): DataCenterObservation("akshare", "2026-12-04T19:57:00+00:00"),
        ("tavily", "us"): DataCenterObservation("tavily", "2026-12-04T19:56:00+00:00"),
        ("codex_web", "us"): DataCenterObservation("codex_web", "2026-12-04T19:58:00+00:00"),
    }


def test_ignores_invalid_cache_unknown_market_and_out_of_window_events():
    db = ObservationDatabase()
    quote = provider_run("YfinanceFetcher", "get_realtime_quote", 1)
    db.add("^GSPC", market="us", runs=[quote])
    db.add("SH000001", market="cn", runs=[quote])
    db.add("AAPL", market="cn", runs=[quote])
    db.add("AAPL", market="us", diagnostic_code="MSFT", runs=[quote])
    db.add("AAPL", market="us", snapshot="{malformed")
    db.add("AAPL", market="us", runs=[quote], report_at=NOW - timedelta(days=15))
    db.add("AAPL", market="us", runs=[
        "primitive is valid JSON but not a provider run",
        {**quote, "provider": "https://private.example/secret"},
        {**quote, "cache_hit": True},
        {**quote, "success": "true"},
        {**quote, "record_count": "1"},
        {**quote, "created_at": "2026-11-01T01:30:00+00:00"},
        {**quote, "created_at": "2026-12-04T21:00:00+00:00"},
        {**quote, "created_at": "invalid"},
    ])
    assert load_data_center_observations(db, now=NOW) == {}


def test_stooq_fallback_is_observed_without_crediting_failed_yahoo():
    db = ObservationDatabase()
    db.add("AAPL", market="us", runs=[
        provider_run("YfinanceFetcher", "get_realtime_quote", 4, success=False, fallback_to="Stooq"),
        provider_run("Stooq", "get_realtime_quote", 4, fallback_from="YfinanceFetcher"),
    ])
    evidence = load_data_center_evidence(db, now=NOW)
    expected = DataCenterObservation("stooq", "2026-12-04T19:56:00+00:00")
    assert evidence.datasets == {("quote.realtime", "us"): expected}
    assert evidence.providers == {("stooq", "us"): expected}


def test_scan_is_bounded_and_uses_server_clock_for_legacy_event_times():
    db = ObservationDatabase()
    db.add("AAPL", market="us", profile=volume_profile(), runs=[provider_run("YfinanceFetcher", "get_realtime_quote", 5)])
    for _ in range(64):
        db.add("MSFT", market="us")
    assert load_data_center_observations(db, now=NOW) == {}

    legacy_time = (NOW - timedelta(minutes=3)).astimezone().replace(tzinfo=None).isoformat()
    db.add("MSFT", market="us", runs=[provider_run("LongbridgeFetcher", "get_realtime_quote", 3, created_at=legacy_time)])
    assert load_data_center_observations(db, now=NOW) == {
        ("quote.realtime", "us"): DataCenterObservation("longbridge", "2026-12-04T19:57:00+00:00"),
    }


def test_volume_profile_evidence_uses_original_retrieval_time_and_preserves_both_sources():
    db = ObservationDatabase()
    db.add("BRK-B", market="us", profile=volume_profile("BRK.B"), report_at=NOW - timedelta(minutes=4))
    cached_profile = volume_profile(source="akshare_eastmoney", retrieved_at="2026-12-04T19:52:00+00:00")
    db.add("AAPL", market="us", profile=cached_profile, report_at=NOW - timedelta(minutes=2))
    db.add("AAPL", market="us", profile=cached_profile, report_at=NOW)

    evidence = load_data_center_evidence(db, now=NOW)

    assert evidence.datasets == {
        ("volume.profile", "us"): DataCenterObservation("akshare", "2026-12-04T19:52:00+00:00"),
    }
    assert evidence.providers == {
        ("alpaca", "us"): DataCenterObservation("alpaca", "2026-12-04T19:50:00+00:00"),
        ("akshare", "us"): DataCenterObservation("akshare", "2026-12-04T19:52:00+00:00"),
    }


def test_volume_profile_ignores_unavailable_empty_untrusted_and_mismatched_samples():
    db = ObservationDatabase()
    for profile in (
        volume_profile(status="unavailable"),
        volume_profile(source="https://private.example/secret"),
        volume_profile(bar_count=0),
        volume_profile(bar_count="10"),
        volume_profile(session_count=0),
        volume_profile(total_volume=0),
        volume_profile(total_volume=True),
        volume_profile(bins=[]),
        volume_profile(bins=["not-a-bin"]),
        volume_profile(bins=[{"volume": -1.0}]),
        volume_profile(stock_code="MSFT"),
        volume_profile(window_end="2026-12-04T14:00:00"),
        volume_profile(window_end="2026-12-04T19:00:00-05:00"),
        volume_profile(window_start="2026-12-04T14:30:00-05:00"),
        volume_profile(retrieved_at=None),
        volume_profile(retrieved_at="2026-12-04T19:52:00"),
        volume_profile(retrieved_at="2026-12-04T17:00:00+00:00"),
        volume_profile(retrieved_at="2026-12-04T21:00:00+00:00"),
    ):
        db.add("AAPL", market="us", profile=profile)
    db.add("AAPL", market="cn", profile=volume_profile())
    db.add("AAPL", market="us", diagnostic_code="MSFT", profile=volume_profile())
    db.add("^GSPC", market="us", profile=volume_profile(stock_code="^GSPC"))
    db.add("600519", market="cn", profile=volume_profile(stock_code="600519"))
    db.add("AAPL", market="us", profile=volume_profile(), report_at=NOW - timedelta(days=15))
    db.add("AAPL", market="us", snapshot=json.dumps({
        "us_volume_profile": volume_profile(), "oversized": "x" * 262_144,
    }))

    evidence = load_data_center_evidence(db, now=NOW)

    assert evidence.datasets == {}
    assert evidence.providers == {}


def test_default_db_merges_newer_watchlist_quote_retrieval_and_preserves_report_diagnostics(monkeypatch):
    db = ObservationDatabase()
    db.add("AAPL", market="us", runs=[provider_run("YfinanceFetcher", "get_realtime_quote", 5)])
    db.add("600519", market="cn", runs=[provider_run("AkshareFetcher", "get_realtime_quote", 3)])
    monkeypatch.setattr(data_center_observations, "get_db", lambda: db)

    def read_successes(*, since, until):
        assert (since, until) == (NOW - timedelta(days=14), NOW)
        return {
            "finnhub": NOW - timedelta(minutes=1),
            "yfinance": NOW - timedelta(minutes=10),
            "alphavantage": NOW + timedelta(minutes=1),
            "https://private.example/secret": NOW,
        }

    monkeypatch.setattr(watchlist_quotes, "read_watchlist_provider_successes", read_successes, raising=False)
    evidence = load_data_center_evidence(now=NOW)

    assert evidence.datasets == {
        ("quote.realtime", "us"): DataCenterObservation("finnhub", "2026-12-04T19:59:00+00:00"),
        ("quote.realtime", "cn"): DataCenterObservation("akshare", "2026-12-04T19:57:00+00:00"),
    }
    assert evidence.providers == {
        ("finnhub", "us"): DataCenterObservation("finnhub", "2026-12-04T19:59:00+00:00"),
        ("yfinance", "us"): DataCenterObservation("yfinance", "2026-12-04T19:55:00+00:00"),
        ("akshare", "cn"): DataCenterObservation("akshare", "2026-12-04T19:57:00+00:00"),
    }
    assert ("finnhub", "us") not in load_data_center_evidence(db, now=NOW).providers


def test_evidence_still_loads_when_one_storage_source_is_unavailable(monkeypatch):
    def unavailable(**_):
        raise RuntimeError("Storage unavailable")

    db = ObservationDatabase()
    db.add("AAPL", market="us", profile=volume_profile())
    monkeypatch.setattr(data_center_observations, "get_db", lambda: db)
    monkeypatch.setattr(watchlist_quotes, "read_watchlist_provider_successes", unavailable, raising=False)
    assert ("alpaca", "us") in load_data_center_evidence(now=NOW).providers

    monkeypatch.setattr(data_center_observations, "get_db", unavailable)
    monkeypatch.setattr(watchlist_quotes, "read_watchlist_provider_successes", lambda **_: {"finnhub": NOW}, raising=False)
    assert ("finnhub", "us") in load_data_center_evidence(now=NOW).providers
