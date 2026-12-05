"""US daily fetches include the requested close without accepting an intraday or stale result."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
import sys

import pandas as pd
import pytest

from data_provider.base import DataFetcherManager, normalize_stock_code
from data_provider.yfinance_fetcher import YfinanceFetcher
from src.core.pipeline import StockAnalysisPipeline
from src.core.trading_calendar import get_trading_session_close
from src.storage import DatabaseManager, StockDaily


def test_yahoo_includes_requested_end_date_and_one_session_range(monkeypatch):
    day = "2026-11-27"
    def download(**kwargs):
        assert kwargs["start"] == day and kwargs["end"] == "2026-11-28"
        assert kwargs["tickers"] == "BRK-B"
        return pd.DataFrame({"Close": [20.0]}, index=pd.to_datetime([day]))
    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=download))
    assert normalize_stock_code("brk-b.us") == "BRK.B"
    assert len(YfinanceFetcher()._fetch_raw_data("BRK.B", day, day)) == 1


def test_provider_fallback_if_target_close_absent_and_cut_future_bars():
    target = date(2026, 12, 4)
    frames = [pd.DataFrame({"date": ["2026-12-03"], "close": [20.0]}),
              pd.DataFrame({"date": ["2026-12-03", "2026-12-04", "2026-12-07"], "close": [20, 22, 31]})]
    providers = [SimpleNamespace(name=name, priority=i + 1, get_daily_data=Mock(return_value=frame))
                 for i, (name, frame) in enumerate(zip(("FinnhubFetcher", "YfinanceFetcher"), frames))]
    manager = DataFetcherManager(fetchers=providers)
    data, source = manager.get_daily_data("AAPL", end_date=target.isoformat(), required_us_session=target)
    assert source == "YfinanceFetcher"
    assert data["close"].tolist() == [20, 22]
    assert all(p.get_daily_data.called for p in providers)


def test_early_close_cache_and_pipeline_target(tmp_path):
    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path}/bars.db")
    try:
        target = date(2026, 11, 27)
        close = get_trading_session_close("us", target)
        assert close == datetime(2026, 11, 27, 18, tzinfo=timezone.utc)
        stamp = (close - timedelta(minutes=1)).astimezone().replace(tzinfo=None)
        with db.session_scope() as session:
            session.add(StockDaily(code="AAPL", date=target, close=20, updated_at=stamp))
        pipe = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
        pipe.db = db
        pipe.fetcher_manager = Mock()
        frame = pd.DataFrame([{"date": target, "open": 20.0, "low": 20.0, "high": 22.0, "close": 21.0, "volume": 50}])
        pipe.fetcher_manager.get_daily_data.return_value = (frame, "YfinanceFetcher")
        at = close + timedelta(hours=1)
        assert pipe.fetch_and_save_stock_data("AAPL", current_time=at)[0]
        pipe.fetcher_manager.get_daily_data.assert_called_once_with(
            "AAPL", days=30, end_date=target.isoformat(), required_us_session=target,
        )
        # Use a fixed post-close stamp even when the test suite runs before this fixture date.
        with db.session_scope() as session:
            row = session.query(StockDaily).filter_by(code="AAPL", date=target).one()
            assert row.close == 21.0
            row.updated_at = close.astimezone().replace(tzinfo=None)
        assert pipe.fetch_and_save_stock_data("AAPL", current_time=at + timedelta(days=1))[0]
        assert pipe.fetcher_manager.get_daily_data.call_count == 1
    finally:
        DatabaseManager.reset_instance()


def test_watchlist_worker_schedules_cold_daily_sync_once_across_quote_ticks(monkeypatch):
    import asyncio
    from src.services import watchlist_quotes

    calls = []
    monkeypatch.setattr(watchlist_quotes, "_refresh_completed_daily_coverage", lambda: calls.append("daily"))
    monkeypatch.setattr(watchlist_quotes, "_refresh_due", lambda: calls.append("quote"))
    monkeypatch.setattr(watchlist_quotes, "_refresh_extended_due", lambda: calls.append("extended"))

    async def tick(_delay):
        if calls.count("quote") == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", tick)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(watchlist_quotes.run_watchlist_quote_worker())
    assert calls == ["daily", "quote", "extended", "quote", "extended"]
