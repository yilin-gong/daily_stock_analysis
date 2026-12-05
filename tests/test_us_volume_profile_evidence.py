"""The observed providers' actual bin builder can feed pre-analysis evidence."""

from datetime import datetime, timedelta

import pandas as pd
import pytest

from src.services import us_volume_profile as volume_provider
from src.services.us_volume_profile_evidence import format_us_volume_profile_evidence, is_valid_us_volume_profile


@pytest.mark.parametrize("source", ["alpaca_sip", "akshare_eastmoney"])
def test_accepts_observed_provider_bins_with_shared_boundaries_and_fractional_volume(monkeypatch, source):
    start = datetime.fromisoformat("2026-03-27T09:30:00-04:00")
    minute_rows = [
        (start + timedelta(minutes=i), 410.01 + 0.29 * i, 100.0 + i / 7)
        for i in range(20)
    ]
    if source == "alpaca_sip":
        sample = volume_provider._MinuteSample(provider_symbol="MSFT", alpaca_bars=minute_rows)
    else:
        bars = pd.DataFrame(minute_rows, columns=["时间", "收盘", "成交量"])
        sample = volume_provider._MinuteSample(provider_symbol="105.MSFT", bars=bars)
    monkeypatch.setattr(volume_provider, "_cached_sample", lambda _: sample)
    as_of = start + timedelta(minutes=20)

    profile = volume_provider.get_us_volume_profile("MSFT", as_of=as_of)
    assert profile["source"] == source
    assert profile["bar_count"] == 20
    assert len(profile["bins"]) == 16
    assert profile["bins"][0]["price_high"] == profile["bins"][1]["price_low"]
    assert is_valid_us_volume_profile(profile, "MSFT.US", as_of=as_of)
    assert not is_valid_us_volume_profile(profile, "AAPL", as_of=as_of)
    assert not is_valid_us_volume_profile(profile, "MSFT", as_of=start)
    evidence = format_us_volume_profile_evidence(profile, stock_code="MSFT", report_language="en")
    assert "20 regular-session minute bars" in evidence
    assert "cannot establish current holders' cost" in evidence
    assert len([line for line in evidence.splitlines() if line.startswith("- USD ")]) == 16
    assert not is_valid_us_volume_profile({**profile, "total_volume": profile["total_volume"] + 1000})
