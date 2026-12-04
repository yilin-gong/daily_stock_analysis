"""Only verified persisted events contribute to the public dashboard facts."""

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from src.services.data_center_observations import DataCenterObservation, load_data_center_observations
from src.storage import AnalysisHistory


NOW = datetime(2026, 12, 4, 20, tzinfo=timezone.utc)


class ObservationDatabase:
    def __init__(self):
        self.engine = create_engine("sqlite://")
        AnalysisHistory.__table__.create(self.engine)

    def get_session(self):
        return Session(self.engine)

    def add(self, code, *, market=None, diagnostic_code=None, runs=(), snapshot=None, report_at=NOW):
        if snapshot is None:
            snapshot = json.dumps({
                "private_report_content": "DO NOT EXPOSE",
                "market_phase_summary": {"market": market},
                "diagnostics": {"stock_code": diagnostic_code or code, "provider_runs": list(runs)},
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


def test_scan_is_bounded_and_uses_server_clock_for_legacy_event_times():
    db = ObservationDatabase()
    db.add("AAPL", market="us", runs=[provider_run("YfinanceFetcher", "get_realtime_quote", 5)])
    for _ in range(64):
        db.add("MSFT", market="us")
    assert load_data_center_observations(db, now=NOW) == {}

    legacy_time = (NOW - timedelta(minutes=3)).astimezone().replace(tzinfo=None).isoformat()
    db.add("MSFT", market="us", runs=[provider_run("LongbridgeFetcher", "get_realtime_quote", 3, created_at=legacy_time)])
    assert load_data_center_observations(db, now=NOW) == {
        ("quote.realtime", "us"): DataCenterObservation("longbridge", "2026-12-04T19:57:00+00:00"),
    }
