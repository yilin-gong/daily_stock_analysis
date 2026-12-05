"""Check the dated Volume SuperTrend calculation and the distinct events."""

from datetime import date, timedelta

import pytest

from src.services.volume_supertrend import calculate_volume_supertrend


def _candles(closes, *, dates=None, volumes=None):
    if dates is None:
        dates = [date(2026, 1, 1) + timedelta(days=index) for index in range(len(closes))]
    if volumes is None:
        volumes = [100.0] * len(closes)
    return [
        {"date": day.isoformat(), "open": close, "high": close + 1, "low": close - 1,
         "close": close, "volume": volume}
        for day, close, volume in zip(dates, closes, volumes, strict=True)
    ]


def test_default_uses_weighted_price_volume_and_factor_two_and_a_half():
    rows = _candles([*range(100, 110), 120], volumes=range(1, 12))
    points = calculate_volume_supertrend(rows)

    assert all(point["supertrend"] is None for point in points[:9])
    first = points[9]
    # WMA(close*volume) / WMA(volume) uses weights 1...10 on volumes 1...10.
    # Sum of squares is 385. Their volume/time-weighted price is 100 + 2640/385.
    # Each true range is 2, so the initial upper band adds 2.5 * 2.
    assert first["supertrend"] == pytest.approx(100 + 2640 / 385 + 5)
    assert first["direction"] == "bearish"
    assert first["direction_change"] is None
    assert points[10]["direction_change"] == "bullish"
    assert points[10]["ai_label"] is None


def test_default_bands_and_ai_warm_up_at_different_times():
    rows = _candles([100] * 130)
    points = calculate_volume_supertrend(rows)

    assert points[9]["supertrend"] == 105
    assert points[9]["direction"] == "bearish"
    assert all(point["ai_label"] is None and point["ai_score"] is None for point in points[:117])
    assert points[117]["ai_label"] == "bearish"
    assert points[117]["ai_score"] == 0
    assert points[117]["ai_trend_start"] is None
    assert points[117]["ai_signal"] is None


def test_mixed_knn_votes_and_three_signal_types_are_distinct():
    rows = _candles([10, 10, 11, 12, 13, 9, 8, 7, 13, 16, 16, 15, 22, 12, 6, 12, 16, 11, 19])
    points = calculate_volume_supertrend(rows, length=2, factor=0.5, neighbors=2,
                                        data_points=3, price_length=2, prediction_length=2)

    # The 5th bar includes its positive self-vote and a negative vote whose
    # SuperTrend level is 2/3 away. Near 1 is still the neutral class.
    assert points[4]["ai_score"] == pytest.approx(1e6 / (1e6 + 1 / (2 / 3 + 1e-6)))
    assert points[4]["ai_label"] == "neutral"
    assert points[5]["direction_change"] == "bearish"
    assert points[5]["ai_signal"] is None
    assert points[7]["ai_label"] == "bearish"
    assert points[7]["ai_trend_start"] == "bearish"
    assert points[7]["direction_change"] is None
    assert points[18]["direction_change"] == points[18]["ai_trend_start"] == points[18]["ai_signal"] == "bullish"


@pytest.mark.parametrize(("method", "center"), [
    ("SMA", 17.5), ("EMA", 130 / 7), ("WMA", 130 / 7), ("RMA", 17.5), ("VWMA", 19),
])
def test_selectable_volume_weighted_center_follows_the_source(method, center):
    rows = _candles([10, 20], volumes=[1, 3])
    points = calculate_volume_supertrend(rows, length=2, factor=0, moving_average=method)

    # The attachment's VWMA choice calculates a ratio of two VWMAs, giving
    # volumes squared in the center. EMA uses the first value as its seed.
    assert points[-1]["supertrend"] == pytest.approx(center)


def test_omitted_exchange_session_resets_warmup_and_weekends_do_not():
    dates = [date(2026, 1, 1) + timedelta(days=index) for index in range(220)]
    sessions = [day for day in dates if day.weekday() < 5]
    bars = _candles([100] * len(sessions), dates=sessions)
    full = calculate_volume_supertrend(bars, expected_dates=sessions)
    assert full[119]["ai_label"] == "bearish"

    points = calculate_volume_supertrend([*bars[:120], *bars[121:]], expected_dates=sessions)
    assert points[119] == full[119]
    assert len(points) == len(bars) - 1
    assert all(point["supertrend"] is None for point in points[120:129])
    assert points[129]["supertrend"] == 105
    assert points[129]["direction_change"] is None
    assert points[129]["ai_label"] is None


def test_invalid_and_zero_volume_bars_do_not_fabricate_indicators():
    rows = _candles([100] * 143)
    rows[120]["volume"] = float("nan")
    points = calculate_volume_supertrend(rows)
    assert points[119]["ai_label"] == "bearish"
    assert all(point["supertrend"] is None for point in points[120:130])
    assert points[130]["supertrend"] == 105
    assert points[130]["ai_label"] is None
    assert all(point["supertrend"] is None for point in calculate_volume_supertrend(_candles([100] * 130, volumes=[0] * 130)))


def test_output_prefix_is_unchanged_when_future_price_and_volume_arrive():
    rows = _candles([100] * 130 + [130, 70, 110], volumes=[100] * 130 + [10000, 10000, 1])
    assert calculate_volume_supertrend(rows)[:130] == calculate_volume_supertrend(rows[:130])


def test_rejects_duplicate_dates_and_invalid_parameters():
    rows = _candles([100] * 12)
    with pytest.raises(ValueError, match="unique and ascending"):
        calculate_volume_supertrend([rows[0], rows[0]])
    with pytest.raises(ValueError, match="Invalid Volume SuperTrend neighbors"):
        calculate_volume_supertrend(rows, neighbors=0)
