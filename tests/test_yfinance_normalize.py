# -*- coding: utf-8 -*-
"""Regression tests for YfinanceFetcher daily data normalization."""

import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from data_provider.base import DataFetchError
from data_provider.yfinance_fetcher import YfinanceFetcher


def test_normalize_daily_data_recovers_unnamed_datetime_index_date_column() -> None:
    fetcher = YfinanceFetcher()
    raw = pd.DataFrame(
        {
            "Open": [10.0, 10.5],
            "High": [11.0, 11.2],
            "Low": [9.8, 10.1],
            "Close": [10.8, 11.0],
            "Volume": [1000, 1200],
        },
        index=pd.DatetimeIndex(["2026-05-25", "2026-05-26"]),
    )

    normalized = fetcher._normalize_data(raw, "DRAM")
    cleaned = fetcher._clean_data(normalized)

    assert "date" in normalized.columns
    assert cleaned["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-05-25", "2026-05-26"]


@pytest.mark.parametrize(("code", "ticker", "market_timezone"), [
    ("HK00700", "0700.HK", "Asia/Hong_Kong"),
    ("7203.T", "7203.T", "Asia/Tokyo"),
    ("005930.KS", "005930.KS", "Asia/Seoul"),
    ("2330.TW", "2330.TW", "Asia/Taipei"),
    ("600519", "600519.SS", "Asia/Shanghai"),
])
def test_daily_yahoo_query_keeps_the_requested_session_in_all_markets(code, ticker, market_timezone, monkeypatch):
    session_date = "2026-11-23"

    def download(**kwargs):
        assert kwargs["tickers"] == ticker
        assert kwargs["start"] == session_date
        assert kwargs["end"] == "2026-11-24"
        return pd.DataFrame(
            [[10, 1000, 100], [999, 1500, 200]],
            index=pd.DatetimeIndex([session_date, "2026-11-24"], tz=market_timezone, name="Date"),
            columns=pd.MultiIndex.from_tuples([("Close", ticker), ("Volume", ticker), ("Close", "OTHER")]),
        )

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=download))
    daily = YfinanceFetcher().get_daily_data(code, start_date=session_date, end_date=session_date)
    assert daily["date"].dt.strftime("%Y-%m-%d").tolist() == [session_date]
    assert daily["close"].tolist() == [10]


def test_daily_yahoo_end_date_guard_also_handles_date_columns(monkeypatch):
    frame = pd.DataFrame({"Date": ["2026-11-23", "unknown", "2026-11-24"], "Close": [10, 90, 99]})
    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=lambda **_kwargs: frame))

    raw = YfinanceFetcher()._fetch_raw_data("AAPL", "2026-11-23", "2026-11-23")
    assert raw["Close"].tolist() == [10]
    with pytest.raises(DataFetchError, match=r"7203\.T"):
        YfinanceFetcher()._fetch_raw_data("7203.T", "2026-11-20", "2026-11-20")
