# -*- coding: utf-8 -*-
import unittest
from unittest.mock import patch, MagicMock, PropertyMock

from data_provider.base import DataFetcherManager
from data_provider.yfinance_fetcher import YfinanceFetcher
from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote

try:
    import yfinance  # noqa: F401

    HAS_YFINANCE = True
except Exception:
    HAS_YFINANCE = False


class TestStooqFallback(unittest.TestCase):
    def setUp(self):
        self.fetcher = YfinanceFetcher()

    def test_manager_records_actual_stooq_success(self):
        manager = DataFetcherManager(fetchers=[self.fetcher])
        stooq_quote = UnifiedRealtimeQuote(code="AAPL", source=RealtimeSource.STOOQ, price=184.45)
        with patch.object(self.fetcher, "get_realtime_quote", return_value=stooq_quote), patch(
            "data_provider.base.record_provider_run",
        ) as record_run:
            self.assertIs(manager._try_fetcher_quote("AAPL", "YfinanceFetcher"), stooq_quote)
        attempts = [attempt.kwargs for attempt in record_run.call_args_list]
        self.assertEqual([(item["provider"], item["success"]) for item in attempts], [
            ("YfinanceFetcher", False), ("Stooq", True),
        ])
        self.assertEqual(attempts[0]["fallback_to"], "Stooq")
        self.assertEqual(attempts[1]["fallback_from"], "YfinanceFetcher")

    @patch('data_provider.yfinance_fetcher.urlopen')
    def test_stooq_success_logic(self, mock_urlopen):
        """测试 Stooq 正常抓取与解析逻辑"""
        # 模拟 Stooq 返回的 CSV 格式数据（实时 + 日线历史）
        mock_realtime_payload = (
            "Symbol,Date,Time,Open,High,Low,Close,Volume\n"
            "AAPL.US,2026-03-10,22:00:00,180.50,185.20,179.80,184.45,50000000\n"
        )
        mock_history_payload = (
            "Date,Open,High,Low,Close,Volume\n"
            "2026-03-09,178.00,181.00,177.00,179.00,48000000\n"
            "2026-03-10,180.50,185.20,179.80,184.45,50000000\n"
        )

        mock_realtime_response = MagicMock()
        mock_realtime_response.read.return_value = mock_realtime_payload.encode('utf-8')
        mock_realtime_response.__enter__.return_value = mock_realtime_response

        mock_history_response = MagicMock()
        mock_history_response.read.return_value = mock_history_payload.encode('utf-8')
        mock_history_response.__enter__.return_value = mock_history_response

        mock_urlopen.side_effect = [mock_realtime_response, mock_history_response]

        quote = self.fetcher._get_us_stock_quote_from_stooq("AAPL")

        self.assertIsNotNone(quote)
        self.assertEqual(quote.code, "AAPL")
        self.assertEqual(quote.price, 184.45)
        self.assertEqual(quote.open_price, 180.50)
        self.assertEqual(quote.high, 185.20)
        self.assertEqual(quote.low, 179.80)
        self.assertEqual(quote.volume, 50000000)
        self.assertEqual(quote.source, RealtimeSource.STOOQ)
        self.assertEqual(quote.fallback_from, RealtimeSource.YFINANCE.value)
        self.assertEqual(quote.quote_date, "2026-03-10")
        self.assertIsNone(quote.provider_timestamp)
        self.assertEqual(quote.pre_close, 179.00)
        self.assertAlmostEqual(quote.change_amount, 5.45, places=2)
        self.assertAlmostEqual(quote.change_pct, 3.04, places=2)
        self.assertAlmostEqual(quote.amplitude, 3.02, places=2)

        manager = DataFetcherManager(fetchers=[self.fetcher])
        self.assertEqual(
            manager._enrich_realtime_quote(quote).fallback_from,
            RealtimeSource.YFINANCE.value,
        )
        self.assertEqual(
            manager._enrich_realtime_quote(quote, fallback_from="longbridge").fallback_from,
            "longbridge",
        )

    @unittest.skipUnless(HAS_YFINANCE, "yfinance is required for this test")
    @patch('yfinance.Ticker')
    def test_fetcher_integration_with_fallback(self, mock_ticker_class):
        """测试 yfinance 失败后自动触发 Stooq 逻辑"""
        # 1. 模拟 yfinance 完全失效
        mock_ticker = MagicMock()
        # 模拟 fast_info 属性访问抛出异常
        type(mock_ticker).fast_info = PropertyMock(side_effect=Exception("API Error"))
        # 模拟 history 返回空
        mock_ticker.history.return_value = MagicMock(empty=True)
        mock_ticker_class.return_value = mock_ticker

        # 2. 模拟 Stooq 成功返回
        with patch.object(self.fetcher, '_get_us_stock_quote_from_stooq') as mock_stooq:
            mock_stooq.return_value = MagicMock(code="NVDA", price=900.0)

            quote = self.fetcher.get_realtime_quote("NVDA")

            self.assertIsNotNone(quote)
            self.assertEqual(quote.price, 900.0)
            mock_stooq.assert_called_once_with("NVDA")


if __name__ == '__main__':
    unittest.main()
