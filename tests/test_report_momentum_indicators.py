"""Independent numeric checks for historical report-only indicators."""

from datetime import date, timedelta
from itertools import accumulate
from math import sqrt

import pytest

from src.services.report_momentum_indicators import build_momentum_indicators


def _daily_bars(closes, *, half_range=1):
    start = date(2026, 9, 1)
    sessions = (start + timedelta(days=offset) for offset in range(len(closes) * 2))
    weekdays = [day for day in sessions if day.weekday() < 5]
    return [{"date": day.isoformat(), "high": close + half_range, "low": close - half_range, "close": close}
            for day, close in zip(weekdays, closes)]


def test_warmups_are_independent_and_flat_prices_have_defined_neutral_values():
    result = build_momentum_indicators(_daily_bars([100.0] * 50, half_range=0))
    points = result["points"]
    parameters = result["parameters"]

    assert parameters["tsi"] == {"long_period": 25, "short_period": 5, "signal_period": 14, "average": "ema_sma_seed"}
    assert parameters["rsi"]["period"] == 14
    assert points[13]["rsi"] is None and points[14]["rsi"] == 50
    assert points[18]["squeeze_state"] is None and points[18]["squeeze_released"] is None
    assert points[19]["squeeze_state"] == "neutral" and points[19]["squeeze_released"] is False
    assert points[28]["tsi"] is None and points[29]["tsi"] == 0
    assert points[37]["momentum"] is None and points[38]["momentum"] == 0
    assert points[38]["momentum_histogram"] == "neutral"
    assert points[41]["tsi_signal"] is None and points[42]["tsi_signal"] == 0


@pytest.mark.parametrize(("step", "momentum", "strength", "relative_strength"), [(1, 9.5, 100, 100), (-1, -9.5, -100, 0)])
def test_regression_endpoint_and_oscillator_sign_on_linear_price_paths(step, momentum, strength, relative_strength):
    points = build_momentum_indicators(_daily_bars([150 + step * index for index in range(45)]))["points"]

    # The Donchian and SMA centers of each 20-day linear window coincide.
    # The requested value is the fitted endpoint 9.5, not the slope (zero).
    assert points[38]["momentum"] == pytest.approx(momentum)
    assert points[38]["momentum_histogram"] is None
    assert points[39]["momentum_histogram"] == "neutral"
    assert points[-1]["squeeze_state"] == "off"
    assert points[-1]["tsi"] == pytest.approx(strength)
    assert points[-1]["tsi_signal"] == pytest.approx(strength)
    assert points[-1]["rsi"] == pytest.approx(relative_strength)


def test_squeeze_true_range_includes_overnight_gaps_and_release_is_one_bar():
    # Same high and low on every bar. True range is still four after the
    # first bar, so the Keltner envelope contains the Bollinger Bands.
    gaps = build_momentum_indicators(_daily_bars([100, 104] * 10, half_range=0))["points"]
    assert gaps[-1]["squeeze_state"] == "on"

    closes = [50] * 20 + [300, 301]
    points = build_momentum_indicators(_daily_bars(closes, half_range=10))["points"]
    assert [point["squeeze_state"] for point in points[-3:]] == ["on", "off", "off"]
    assert [point["squeeze_released"] for point in points[-3:]] == [False, True, False]


def test_wilder_rsi_mean_seed_and_true_strength_ema_seed_on_mixed_changes():
    rsi_changes = [1, -1] * 7 + [2]
    rsi_points = build_momentum_indicators(_daily_bars(list(accumulate(rsi_changes, initial=100))))["points"]
    assert rsi_points[14]["rsi"] == pytest.approx(50)
    assert rsi_points[15]["rsi"] == pytest.approx(100 * (13 * 0.5 + 2) / (13 * 1 + 2))

    tsi_changes = [2, -1] * 12 + [2, -1, 2, -1, 2] + [1] * 14
    tsi_points = build_momentum_indicators(_daily_bars(list(accumulate(tsi_changes, initial=100))))["points"]
    seed_net = 14 / 25
    seed_magnitude = 38 / 25
    expected_signed = [seed_net]
    expected_unsigned = [seed_magnitude]
    for change in (-1, 2, -1, 2):
        expected_signed.append((12 * expected_signed[-1] + change) / 13)
        expected_unsigned.append((12 * expected_unsigned[-1] + abs(change)) / 13)
    assert tsi_points[29]["tsi"] == pytest.approx(100 * sum(expected_signed) / sum(expected_unsigned))
    assert tsi_points[42]["tsi_signal"] == pytest.approx(sum(row["tsi"] for row in tsi_points[29:43]) / 14)


def test_expected_holidays_preserve_windows_and_missing_sessions_reset_them():
    bars = _daily_bars(list(range(100, 187)))
    expected = [date.fromisoformat(bar["date"]) for bar in bars]
    missing = 44
    observed = bars[:missing] + bars[missing + 1:]
    points = build_momentum_indicators(observed, expected_dates=expected)["points"]

    assert date.fromisoformat(bars[3]["date"]) - date.fromisoformat(bars[4]["date"]) == timedelta(days=-3)
    assert points[43]["tsi_signal"] == pytest.approx(100)
    gap_point = points[44]
    assert gap_point["date"] == bars[45]["date"]
    assert all(value is None for key, value in gap_point.items() if key != "date")
    assert points[57]["rsi"] is None and points[58]["rsi"] == pytest.approx(100)
    assert points[62]["squeeze_state"] is None and points[63]["squeeze_state"] == "off"
    assert points[82]["momentum"] == pytest.approx(9.5)
    assert points[85]["tsi_signal"] is None


def test_missing_or_invalid_prices_do_not_turn_into_observations_or_repaint_history():
    closes = [100 + index / 3 + ((index * 5) % 13) for index in range(65)]
    bars = _daily_bars(closes)
    raw_before = build_momentum_indicators(bars[:52])["points"]
    assert raw_before == build_momentum_indicators(bars)["points"][:52]

    bars[52]["high"] = float("nan")
    bars[53]["low"] = -5
    points = build_momentum_indicators(bars)["points"]
    assert points[:52] == raw_before
    assert all(value is None for point in points[52:] for key, value in point.items() if key != "date")


def test_price_overlays_use_independent_ema_seeds_and_population_bollinger_bands():
    result = build_momentum_indicators(_daily_bars(list(range(100, 160))))
    points = result["points"]
    assert result["parameters"]["ema"] == {"periods": [20, 50], "average": "ema_sma_seed"}
    assert result["parameters"]["bollinger"] == {
        "period": 20, "stddev_multiplier": 2, "middle_average": "sma", "stddev": "population",
    }
    assert points[18]["ema20"] is None and points[18]["bb_upper"] is None
    assert points[19]["ema20"] == points[19]["bb_middle"] == 109.5
    # Population variance for twenty consecutive unit-spaced values is (20² - 1) / 12.
    radius = 2 * sqrt(33.25)
    assert points[19]["bb_upper"] == pytest.approx(109.5 + radius)
    assert points[19]["bb_lower"] == pytest.approx(109.5 - radius)
    assert points[20]["ema20"] == pytest.approx(110.5)
    assert points[48]["ema50"] is None
    assert points[49]["ema50"] == 124.5
    assert points[50]["ema50"] == pytest.approx(125.5)


def test_macd_difference_signal_seed_and_histogram_have_their_own_warmups():
    result = build_momentum_indicators(_daily_bars([*range(100, 133), 143]))
    points = result["points"]
    assert result["parameters"]["macd"] == {
        "fast_period": 12, "slow_period": 26, "signal_period": 9, "average": "ema_sma_seed",
        "histogram": "dif_minus_dea",
    }
    assert points[24]["macd"] is None
    assert points[25]["macd"] == pytest.approx(7)
    assert points[32]["macd_signal"] is None and points[32]["macd_histogram"] is None

    # The line stays seven during the unit-spaced run. The ninth line value
    # receives the extra ten-dollar jump at the fast and slow EMA rates.
    extra = 10 * (2 / 13 - 2 / 27)
    assert points[33]["macd"] == pytest.approx(7 + extra)
    assert points[33]["macd_signal"] == pytest.approx(7 + extra / 9)
    assert points[33]["macd_histogram"] == pytest.approx(extra * 8 / 9)


def test_missing_volume_restarts_only_its_average_and_zero_is_valid():
    bars = _daily_bars(list(range(100, 155)))
    for index, bar in enumerate(bars):
        bar["volume"] = index + 1
    reference = build_momentum_indicators(bars)["points"]
    bars[25].pop("volume")
    bars[45]["volume"] = 0
    bars[46]["volume"] = float("inf")
    result = build_momentum_indicators(bars)
    points = result["points"]

    assert result["parameters"]["volume_sma"] == {"period": 20, "average": "sma"}
    assert points[18]["volume_sma20"] is None and points[19]["volume_sma20"] == 10.5
    assert all(point["volume_sma20"] is None for point in points[25:45])
    assert points[45]["volume_sma20"] == pytest.approx(sum(range(27, 46)) / 20)
    assert points[46]["volume_sma20"] is None
    for actual, original in zip(points, reference):
        assert {key: value for key, value in actual.items() if key != "volume_sma20"} == {
            key: value for key, value in original.items() if key != "volume_sma20"
        }


def test_price_and_volume_additions_rewarm_on_missing_session_without_future_values():
    bars = _daily_bars(list(range(100, 212)))
    for bar in bars:
        bar["volume"] = 100
    expected = [bar["date"] for bar in bars]
    observed = bars[:54] + bars[55:]
    points = build_momentum_indicators(observed, expected_dates=expected)["points"]
    assert points[:54] == build_momentum_indicators(bars[:54], expected_dates=expected)["points"]
    assert points[53]["ema50"] is not None and points[53]["volume_sma20"] == 100

    after_gap = points[54:]
    assert after_gap[18]["ema20"] is None and after_gap[18]["volume_sma20"] is None
    assert after_gap[19]["ema20"] == after_gap[19]["bb_middle"] == 164.5
    assert after_gap[19]["volume_sma20"] == 100
    assert after_gap[24]["macd"] is None and after_gap[25]["macd"] == pytest.approx(7)
    assert after_gap[32]["macd_signal"] is None and after_gap[33]["macd_histogram"] == pytest.approx(0)
    assert after_gap[48]["ema50"] is None and after_gap[49]["ema50"] == 179.5


def test_rejects_unsorted_and_duplicate_session_labels():
    bars = _daily_bars([100, 101])
    with pytest.raises(ValueError, match="ascending ISO"):
        build_momentum_indicators(list(reversed(bars)))
    with pytest.raises(ValueError, match="ascending ISO"):
        build_momentum_indicators([bars[0], bars[0]])
