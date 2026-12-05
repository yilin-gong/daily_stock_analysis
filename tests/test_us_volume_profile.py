"""U.S. volume-by-price provider, session, and estimation regressions."""

from datetime import datetime, timezone
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from api.v1.schemas.history import ReportDetails
from src.services import us_volume_profile as profile


def _minute_rows(rows: list[tuple[str, float, float]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["时间", "收盘", "成交量"])


def _catalog_row(code: str, prefix: str, exchange: str, group: str = "UsStock") -> dict:
    return {"Code": code, "QuoteID": f"{prefix}.{code}", "JYS": exchange, "Classify": group}


def _catalog_response(rows: list[dict] | None) -> Mock:
    return Mock(json=Mock(return_value={
        "QuotationCodeTable": {"Status": 0, "TotalCount": len(rows or []), "Data": rows},
    }))


@pytest.mark.parametrize(("symbol", "provider_id", "exchange"), [
    ("IBM", "106.IBM", "NYSE"),
    ("SPY", "107.SPY", "AMEX"),
    ("BRK.B", "106.BRK_B", "NYSE"),
    ("MSFT", "105.MSFT", "NASDAQ"),
])
def test_symbol_catalog_validates_exact_us_exchange_matches(symbol, provider_id, exchange):
    prefix, query = provider_id.split(".", 1)
    with patch.object(profile.requests, "get", return_value=_catalog_response([
        _catalog_row(query, "155", "LSE", "LSE"),
        _catalog_row(query + "X", "105", "NASDAQ"),
        _catalog_row(query, "105", "NYSE"),
        _catalog_row(query, prefix, exchange),
    ])) as request:
        assert profile._resolve_eastmoney_symbol(symbol) == provider_id
    assert request.call_args.kwargs["params"]["input"] == query


def test_symbol_catalog_rejects_ambiguous_or_missing_us_symbol():
    rows = [_catalog_row("IBM", "106", "NYSE"), _catalog_row("IBM", "105", "NASDAQ")]
    with patch.object(profile.requests, "get", return_value=_catalog_response(rows)):
        assert profile._resolve_eastmoney_symbol("IBM") is None
    with patch.object(profile.requests, "get", return_value=_catalog_response(None)):
        assert profile._resolve_eastmoney_symbol("IBM") is None


def test_volume_profile_uses_eastern_regular_sessions_and_early_close():
    bars = _minute_rows([
        ("2026-11-26 22:30:00", 20.0, 500),  # Thanksgiving, no NYSE session.
        ("2026-11-27 22:29:00", 20.0, 500),  # Premarket.
        ("2026-11-27 22:30:00", 10.0, 100),
        ("2026-11-27 22:31:00", 11.0, 75),
        ("2026-11-27 22:31:00", 11.0, 50),  # Last version is retained.
        ("2026-11-27 22:32:00", float("nan"), 5),
        ("2026-11-27 22:33:00", 15.0, float("inf")),
        ("2026-11-28 02:00:00", 12.0, 150),  # 13:00 ET Black Friday close.
        ("2026-11-28 02:01:00", 13.0, 500),
    ])
    as_of = datetime(2026, 11, 27, 18, 1, tzinfo=timezone.utc)
    with patch.object(profile, "_cached_sample", return_value=profile._MinuteSample("106.IBM", bars)):
        data = profile.get_us_volume_profile("IBM", as_of=as_of)

    assert data["status"] == "available"
    assert data["window_start"] == "2026-11-27T09:30:00-05:00"
    assert data["window_end"] == "2026-11-27T13:00:00-05:00"
    assert data["total_volume"] == 300
    assert data["bar_count"] == 3
    assert data["session_count"] == 1
    assert not data["includes_current_partial_session"]
    assert [item["volume"] for item in data["bins"]] == [100, 50, 150]
    assert sum(item["volume_percent"] for item in data["bins"]) == pytest.approx(100)


def test_as_of_excludes_ongoing_minute_and_later_prices():
    bars = _minute_rows([
        ("2026-11-27 22:30:00", 10.0, 25),
        ("2026-11-27 22:31:00", 10.0, 75),
        ("2026-11-27 22:32:00", 30.0, 700),
        ("2026-11-28 02:00:00", 50.0, 850),
    ])
    as_of = datetime(2026, 11, 27, 9, 32, 15, tzinfo=ZoneInfo("America/New_York"))
    with patch.object(profile, "_cached_sample", return_value=profile._MinuteSample("106.IBM", bars)):
        data = profile.get_us_volume_profile("IBM.US", as_of=as_of)

    assert data["stock_code"] == "IBM"
    assert data["bar_count"] == 2
    assert data["includes_current_partial_session"]
    assert data["window_end"] == "2026-11-27T09:31:00-05:00"
    assert data["bins"] == [{"price_low": 10, "price_high": 10, "volume": 100, "volume_percent": 100}]


def test_profile_failure_does_not_use_prices_from_another_session_or_ticker():
    assert profile.get_us_volume_profile("^GSPC")["reason"] == "unsupported_symbol"
    bars = _minute_rows([("2026-11-27 22:30:00", 10.0, 25)])
    as_of = datetime(2026, 11, 27, 14, 29, tzinfo=timezone.utc)
    with patch.object(profile, "_cached_sample", return_value=profile._MinuteSample("106.IBM", bars)):
        data = profile.get_us_volume_profile("IBM", as_of=as_of)
    assert data["status"] == "unavailable"
    assert data["reason"] == "no_regular_session_data"
    assert data["provider_symbol"] == "106.IBM"
    assert data["bins"] == []


def test_successive_profile_requests_reuse_provider_data():
    bars = _minute_rows([("2026-11-27 22:30:00", 10.0, 25)])
    as_of = datetime(2026, 11, 27, 14, 32, tzinfo=timezone.utc)
    with (
        patch.object(profile, "_CACHE", {}),
        patch.object(profile, "alpaca_volume_configured", return_value=False),
        patch.object(profile, "_resolve_eastmoney_symbol", return_value="106.IBM") as resolver,
        patch.object(profile, "_fetch_minutes", return_value=bars) as request,
    ):
        first = profile.get_us_volume_profile("IBM", as_of=as_of)
        second = profile.get_us_volume_profile("IBM", as_of=as_of)
    assert first == second
    assert first["status"] == "available"
    assert datetime.fromisoformat(first["retrieved_at"]).tzinfo == timezone.utc
    resolver.assert_called_once_with("IBM")
    request.assert_called_once_with("106.IBM")


def test_alpaca_profile_uses_only_its_regular_session_bars_and_respects_report_cutoff():
    ny = ZoneInfo("America/New_York")
    as_of = datetime(2026, 11, 27, 9, 32, 15, tzinfo=ny)
    minutes = [
        (datetime(2026, 11, 25, 15, 59, tzinfo=ny), 9.0, 20.0),
        (datetime(2026, 11, 27, 9, 31, tzinfo=ny), 10.0, 25.0),
        (datetime(2026, 11, 27, 9, 32, tzinfo=ny), 30.0, 700.0),
    ]
    with (
        patch.object(profile, "_CACHE", {}),
        patch.object(profile, "alpaca_volume_configured", return_value=True),
        patch.object(profile, "fetch_alpaca_minutes", return_value=minutes) as fetch,
        patch.object(profile, "_resolve_eastmoney_symbol") as eastmoney,
    ):
        result = profile.get_us_volume_profile("IBM", as_of=as_of)
        assert result == profile.get_us_volume_profile("IBM", as_of=as_of)

    fetch.assert_called_once()
    eastmoney.assert_not_called()
    assert result["source"] == "alpaca_sip"
    assert result["provider_symbol"] == "IBM"
    assert result["includes_current_partial_session"]
    assert result["window_end"] == "2026-11-27T09:31:00-05:00"
    assert result["bar_count"] == 2
    assert result["total_volume"] == 45.0
    details = ReportDetails(context_snapshot={"us_volume_profile": result})
    assert details.us_volume_profile is not None
    assert details.us_volume_profile.source == "alpaca_sip"


def test_alpaca_empty_sample_falls_back_to_eastmoney_without_mixing_sources():
    bars = _minute_rows([("2026-11-27 22:30:00", 10.0, 25)])
    as_of = datetime(2026, 11, 27, 14, 32, tzinfo=timezone.utc)
    with (
        patch.object(profile, "_CACHE", {}),
        patch.object(profile, "alpaca_volume_configured", return_value=True),
        patch.object(profile, "fetch_alpaca_minutes", return_value=[]) as fetch,
        patch.object(profile, "_resolve_eastmoney_symbol", return_value="106.IBM"),
        patch.object(profile, "_fetch_minutes", return_value=bars) as eastmoney,
    ):
        result = profile.get_us_volume_profile("IBM", as_of=as_of)

    fetch.assert_called_once()
    eastmoney.assert_called_once_with("106.IBM")
    assert result["source"] == "akshare_eastmoney"
    assert result["provider_symbol"] == "106.IBM"
    assert result["total_volume"] == 25
