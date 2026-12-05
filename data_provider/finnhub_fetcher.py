# -*- coding: utf-8 -*-
"""
FinnhubFetcher — US market data source (Priority 2)

Data source: Finnhub.io REST API
Rate limit: 60 calls/min (free tier)
Markets: US only
"""

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from .base import BaseFetcher, DataFetchError, STANDARD_COLUMNS
from .realtime_types import UnifiedRealtimeQuote, RealtimeSource
from .us_index_mapping import is_us_stock_code

logger = logging.getLogger(__name__)

_FINNHUB_BASE_URL = "https://finnhub.io/api/v1"


def _request_failure(exc: Exception) -> str:
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        status = exc.response.status_code
        if isinstance(status, int) and 100 <= status <= 599:
            return f"HTTP {status}"
    return type(exc).__name__


class FinnhubFetcher(BaseFetcher):
    name = "FinnhubFetcher"
    priority = 2

    def __init__(self):
        from src.config import get_config
        config = get_config()
        self._api_key = getattr(config, 'finnhub_api_key', None) or os.getenv('FINNHUB_API_KEY')
        if not self._api_key:
            logger.debug("[Finnhub] API key not configured, fetcher disabled")

    def _is_us_stock(self, stock_code: str) -> bool:
        return is_us_stock_code(stock_code)

    def _request(self, path: str, params: dict, *, timeout: int) -> dict:
        response = requests.get(
            f"{_FINNHUB_BASE_URL}/{path}",
            params=params,
            headers={"X-Finnhub-Token": self._api_key},
            timeout=timeout,
            allow_redirects=False,
        )
        response.raise_for_status()
        if response.is_redirect is True:
            raise DataFetchError("[Finnhub] Unexpected redirect")
        data = response.json()
        if not isinstance(data, dict):
            raise DataFetchError("[Finnhub] Invalid response")
        return data

    def _fetch_raw_data(self, stock_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        if not self._api_key:
            raise DataFetchError("[Finnhub] API key not configured")
        if not self._is_us_stock(stock_code):
            raise DataFetchError(f"[Finnhub] {stock_code} is not a US stock")

        symbol = stock_code.strip().upper()
        # Daily candle labels are UTC dates, and Finnhub's end bound is inclusive.
        start = datetime.strptime(start_date, '%Y-%m-%d').replace(tzinfo=timezone.utc)
        end = datetime.strptime(end_date, '%Y-%m-%d').replace(tzinfo=timezone.utc) + timedelta(days=1)

        params = {
            'symbol': symbol,
            'resolution': 'D',
            'from': int(start.timestamp()),
            'to': int(end.timestamp()) - 1,
        }

        try:
            self.random_sleep(0.3, 0.8)
            data = self._request("stock/candle", params, timeout=15)
        except Exception as e:
            raise DataFetchError(f"[Finnhub] Candle request failed ({_request_failure(e)})") from None

        if data.get('s') != 'ok' or not data.get('c'):
            raise DataFetchError(f"[Finnhub] No data returned for {symbol}")

        return pd.DataFrame({
            'c': data['c'],
            'h': data['h'],
            'l': data['l'],
            'o': data['o'],
            't': data['t'],
            'v': data['v'],
        })

    def _normalize_data(self, df: pd.DataFrame, stock_code: str) -> pd.DataFrame:
        if df.empty:
            return df

        df = df.copy()
        df['date'] = pd.to_datetime(df['t'], unit='s').dt.date
        df = df.rename(columns={
            'o': 'open', 'h': 'high', 'l': 'low',
            'c': 'close', 'v': 'volume',
        })
        df['pct_chg'] = df['close'].pct_change() * 100
        df['pct_chg'] = df['pct_chg'].fillna(0).round(2)
        df['amount'] = df['volume'] * df['close']
        df['code'] = stock_code

        keep = ['code'] + STANDARD_COLUMNS
        df = df[[col for col in keep if col in df.columns]]
        return df

    def get_realtime_quote(self, stock_code: str) -> Optional[UnifiedRealtimeQuote]:
        if not self._api_key or not self._is_us_stock(stock_code):
            return None

        symbol = stock_code.strip().upper()
        try:
            self.random_sleep(0.3, 0.8)
            data = self._request("quote", {"symbol": symbol}, timeout=15)
        except Exception as e:
            logger.warning("[Finnhub] Realtime quote failed for %s (%s)", symbol, _request_failure(e))
            return None

        price = data.get('c')
        if not price:
            return None

        prev_close = data.get('pc', 0)
        change_pct = data.get('dp')
        change_amount = data.get('d')
        high = data.get('h')
        low = data.get('l')
        open_price = data.get('o')
        raw_timestamp = data.get('t')
        provider_time = None
        if (
            isinstance(raw_timestamp, (int, float))
            and not isinstance(raw_timestamp, bool)
            and 0 < raw_timestamp <= datetime.now(timezone.utc).timestamp()
        ):
            provider_time = datetime.fromtimestamp(raw_timestamp, tz=timezone.utc)

        amplitude = None
        if high and low and prev_close and prev_close > 0:
            amplitude = round((high - low) / prev_close * 100, 2)

        return UnifiedRealtimeQuote(
            code=symbol,
            source=RealtimeSource.FINNHUB,
            provider_timestamp=provider_time.isoformat() if provider_time is not None else None,
            quote_date=(
                provider_time.astimezone(ZoneInfo("America/New_York")).date().isoformat()
                if provider_time is not None else None
            ),
            price=price,
            change_pct=round(change_pct, 2) if change_pct is not None else None,
            change_amount=round(change_amount, 4) if change_amount is not None else None,
            volume=data.get('v'),
            amount=None,
            volume_ratio=None,
            turnover_rate=None,
            amplitude=amplitude,
            open_price=open_price,
            high=high,
            low=low,
            pre_close=prev_close,
        )

    def get_stock_name(self, stock_code: str) -> Optional[str]:
        if not self._api_key or not self._is_us_stock(stock_code):
            return None

        symbol = stock_code.strip().upper()
        try:
            data = self._request("search", {"q": symbol}, timeout=10)
        except Exception as e:
            logger.debug("[Finnhub] Symbol search failed for %s (%s)", symbol, _request_failure(e))
            return None

        for item in data.get('result', []):
            if item.get('symbol') == symbol and item.get('description'):
                return item['description']
        return None
