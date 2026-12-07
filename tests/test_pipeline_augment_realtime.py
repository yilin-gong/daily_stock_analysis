# -*- coding: utf-8 -*-
"""Tests that _augment_historical_with_realtime uses market-local date."""

import unittest
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd

from src.core.pipeline import StockAnalysisPipeline


_NEW_YORK = ZoneInfo("America/New_York")


def _make_pipeline():
    p = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    p.config = SimpleNamespace(enable_realtime_technical_indicators=True)
    return p


def _make_df(dates_and_closes):
    rows = [
        {"code": "AAPL", "date": d, "open": c, "high": c, "low": c, "close": c, "volume": 100, "amount": 0, "pct_chg": 0}
        for d, c in dates_and_closes
    ]
    return pd.DataFrame(rows)


class AugmentRealtimeMarketDateTestCase(unittest.TestCase):
    """Verify _augment_historical_with_realtime uses market-local date, not server date."""

    @patch("src.core.pipeline.get_market_now")
    def test_appends_virtual_row_with_verified_market_local_date(self, mock_now):
        mock_now.return_value = datetime(2026, 3, 27, 11, tzinfo=_NEW_YORK)

        df = _make_df([(date(2026, 3, 26), 150.0)])
        quote = SimpleNamespace(price=155.0, quote_date="2026-03-27")

        pipeline = _make_pipeline()
        result = pipeline._augment_historical_with_realtime(df, quote, "AAPL")

        self.assertEqual(len(result), 2)
        appended_date = result.iloc[-1]["date"]
        if hasattr(appended_date, "date"):
            appended_date = appended_date.date()
        self.assertEqual(appended_date, date(2026, 3, 27))

    @patch("src.core.pipeline.get_market_now")
    def test_preserves_recorded_close_after_session(self, mock_now):
        mock_now.return_value = datetime(2026, 3, 27, 17, tzinfo=_NEW_YORK)

        df = _make_df([(date(2026, 3, 26), 150.0), (date(2026, 3, 27), 152.0)])
        quote = SimpleNamespace(price=155.0, quote_date="2026-03-27")

        pipeline = _make_pipeline()
        result = pipeline._augment_historical_with_realtime(df, quote, "AAPL")

        self.assertIs(result, df)
        self.assertEqual(result.iloc[-1]["close"], 152.0)

    @patch("src.core.pipeline.get_market_now")
    def test_rejects_old_unverified_or_explicitly_stale_us_quotes(self, mock_now):
        mock_now.return_value = datetime(2026, 3, 27, 11, tzinfo=_NEW_YORK)
        df = _make_df([(date(2026, 3, 26), 150.0)])
        pipeline = _make_pipeline()
        for quote_metadata in (
            {"quote_date": "2026-03-26"},
            {"fetched_at": "2026-03-27T15:00:00Z"},
            {"quote_date": "2026-03-27", "is_stale": True},
        ):
            with self.subTest(quote_metadata=quote_metadata):
                quote = SimpleNamespace(price=155.0, **quote_metadata)
                result = pipeline._augment_historical_with_realtime(df, quote, "AAPL")
                self.assertIs(result, df)

    @patch("src.core.pipeline.is_market_open", return_value=False)
    @patch("src.core.pipeline.get_market_now")
    @patch("src.core.pipeline.get_market_for_stock", return_value="cn")
    def test_skips_augmentation_on_non_trading_day(
        self, _mock_market, mock_now, _mock_open
    ):
        """Weekend/holiday: returns df unchanged."""
        mock_now.return_value = datetime(2026, 3, 28, 10, 0)

        df = _make_df([(date(2026, 3, 27), 30.0)])
        quote = SimpleNamespace(price=31.0, open_price=30.5, high=31.5, low=29.5, volume=100, amount=None, change_pct=1.0, pre_close=None)

        pipeline = _make_pipeline()
        result = pipeline._augment_historical_with_realtime(df, quote, "600519")

        self.assertEqual(len(result), 1)
        self.assertEqual(result.iloc[0]["close"], 30.0)


if __name__ == "__main__":
    unittest.main()
