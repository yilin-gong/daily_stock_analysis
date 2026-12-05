"""Causal price overlays, momentum, and volume context for report charts."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from math import fsum, isclose, isfinite
from numbers import Real
from statistics import fmean, pstdev
from typing import NamedTuple


_SQUEEZE_LENGTH = 20
_BB_MULTIPLIER = 2.0
_KC_MULTIPLIER = 1.5
_MOMENTUM_LENGTH = 20
_TSI_LONG = 25
_TSI_SHORT = 5
_TSI_SIGNAL = 14
_RSI_LENGTH = 14
_EMA_SHORT = 20
_EMA_LONG = 50
_MACD_FAST = 12
_MACD_SLOW = 26
_MACD_SIGNAL = 9
_VOLUME_SMA_LENGTH = 20


class _Prices(NamedTuple):
    high: float
    low: float
    close: float
    volume: float | None


def _date_key(value: object) -> str | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if not isinstance(value, str):
        return None
    try:
        iso = date.fromisoformat(value).isoformat()
    except ValueError:
        return None
    return iso if iso == value else None


def _valid_prices(bar: Mapping[str, object]) -> _Prices | None:
    values = [bar.get(field) for field in ("high", "low", "close")]
    if any(isinstance(value, bool) or not isinstance(value, Real) for value in values):
        return None
    try:
        high, low, close = (float(value) for value in values)
    except (OverflowError, ValueError):
        return None
    if not (all(isfinite(value) for value in (high, low, close)) and 0 < low <= close <= high):
        return None
    return _Prices(high, low, close, _valid_volume(bar.get("volume")))


def _valid_volume(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        volume = float(value)
    except (OverflowError, ValueError):
        return None
    return volume if isfinite(volume) and volume >= 0 else None


def _sma_seeded_average(values: Sequence[float | None], length: int, alpha: float) -> list[float | None]:
    average = None
    seed: list[float] = []
    result = []
    for value in values:
        if value is None:
            average = None
            seed.clear()
        elif average is not None:
            average += alpha * (value - average)
        else:
            seed.append(value)
            if len(seed) == length:
                average = fmean(seed)
                seed.clear()
        result.append(average)
    return result


def _ema(values: Sequence[float | None], length: int) -> list[float | None]:
    return _sma_seeded_average(values, length, 2.0 / (length + 1))


def _difference(left: Sequence[float | None], right: Sequence[float | None]) -> list[float | None]:
    return [None if a is None or b is None else a - b for a, b in zip(left, right)]


def _macd(closes: Sequence[float]) -> tuple[list[float | None], list[float | None], list[float | None]]:
    line = _difference(_ema(closes, _MACD_FAST), _ema(closes, _MACD_SLOW))
    signal = _ema(line, _MACD_SIGNAL)
    return line, signal, _difference(line, signal)


def _tsi(deltas: Sequence[float | None]) -> tuple[list[float | None], list[float | None]]:
    magnitude = [abs(value) if value is not None else None for value in deltas]
    signed = _ema(_ema(deltas, _TSI_LONG), _TSI_SHORT)
    unsigned = _ema(_ema(magnitude, _TSI_LONG), _TSI_SHORT)
    strength = [
        None if net is None or total is None else (100.0 * (net / total) if total else 0.0)
        for net, total in zip(signed, unsigned)
    ]
    return strength, _ema(strength, _TSI_SIGNAL)


def _rsi(deltas: Sequence[float | None]) -> list[float | None]:
    gains = [max(value, 0.0) if value is not None else None for value in deltas]
    losses = [max(-value, 0.0) if value is not None else None for value in deltas]
    gain_average = _sma_seeded_average(gains, _RSI_LENGTH, 1.0 / _RSI_LENGTH)
    loss_average = _sma_seeded_average(losses, _RSI_LENGTH, 1.0 / _RSI_LENGTH)
    return [
        None if gain is None or loss is None else (100.0 * (gain / (gain + loss)) if gain or loss else 50.0)
        for gain, loss in zip(gain_average, loss_average)
    ]


def _true_ranges(bars: Sequence[_Prices]) -> list[float]:
    first = bars[0]
    ranges = [first.high - first.low]
    for previous, current in zip(bars, bars[1:]):
        ranges.append(max(current.high - current.low, abs(current.high - previous.close), abs(current.low - previous.close)))
    return ranges


def _squeeze_state(bb_width: float, true_ranges: Sequence[float]) -> str:
    # Both envelopes use the same SMA of closes. Comparing their half-widths
    # is equivalent to checking both bands against both channel boundaries.
    kc_width = _KC_MULTIPLIER * fmean(true_ranges)
    if isclose(bb_width, kc_width, rel_tol=1e-12, abs_tol=1e-12):
        return "neutral"
    return "on" if bb_width < kc_width else "off"


def _regression_endpoint(values: Sequence[float]) -> float:
    """The least-squares fitted value at the last sample, not the slope."""
    center = (len(values) - 1) / 2.0
    mean_value = fmean(values)
    slope = fsum((index - center) * (value - mean_value) for index, value in enumerate(values)) / fsum(
        (index - center) ** 2 for index in range(len(values))
    )
    return mean_value + center * slope


def _histogram_state(value: float, previous: float | None) -> str | None:
    if isclose(value, 0.0, abs_tol=1e-12):
        return "neutral"
    if previous is None:
        return None
    if isclose(value, previous, rel_tol=1e-12, abs_tol=1e-12):
        return "neutral"
    slope = "rising" if value > previous else "falling"
    side = "above" if value > 0 else "below"
    return f"{slope}_{side}_zero"


def _apply_segment(bars: Sequence[_Prices], points: Sequence[dict]) -> None:
    if not bars:
        return
    closes = [bar.close for bar in bars]
    deltas = [None, *(current - previous for previous, current in zip(closes, closes[1:]))]
    tsi, tsi_signal = _tsi(deltas)
    rsi = _rsi(deltas)
    ema_short, ema_long = _ema(closes, _EMA_SHORT), _ema(closes, _EMA_LONG)
    macd, macd_signal, macd_histogram = _macd(closes)
    true_ranges = _true_ranges(bars)
    distances: list[float] = []
    volumes: deque[float] = deque(maxlen=_VOLUME_SMA_LENGTH)
    previous_squeeze = None
    previous_momentum = None

    for index, point in enumerate(points):
        point.update(
            tsi=tsi[index], tsi_signal=tsi_signal[index], rsi=rsi[index],
            ema20=ema_short[index], ema50=ema_long[index],
            macd=macd[index], macd_signal=macd_signal[index], macd_histogram=macd_histogram[index],
        )
        volume = bars[index].volume
        if volume is None:
            volumes.clear()
        else:
            volumes.append(volume)
            if len(volumes) == _VOLUME_SMA_LENGTH:
                point["volume_sma20"] = fmean(volumes)

        stop = index + 1
        if stop >= _SQUEEZE_LENGTH:
            start = stop - _SQUEEZE_LENGTH
            close_window = closes[start:stop]
            middle = fmean(close_window)
            width = _BB_MULTIPLIER * pstdev(close_window)
            point.update(bb_upper=middle + width, bb_middle=middle, bb_lower=middle - width)
            squeeze = _squeeze_state(width, true_ranges[start:stop])
            point.update(squeeze_state=squeeze, squeeze_released=previous_squeeze == "on" and squeeze == "off")
            previous_squeeze = squeeze

        if stop >= _MOMENTUM_LENGTH:
            start = stop - _MOMENTUM_LENGTH
            window = bars[start:stop]
            donchian = (max(bar.high for bar in window) + min(bar.low for bar in window)) / 2.0
            baseline = (donchian + fmean(closes[start:stop])) / 2.0
            distances.append(closes[index] - baseline)
            if len(distances) >= _MOMENTUM_LENGTH:
                momentum = _regression_endpoint(distances[-_MOMENTUM_LENGTH:])
                point.update(momentum=momentum, momentum_histogram=_histogram_state(momentum, previous_momentum))
                previous_momentum = momentum


def build_momentum_indicators(
    bars: Sequence[Mapping[str, object]], *,
    expected_dates: Sequence[date | str] | None = None,
    bar_slots: Sequence[int] | None = None,
) -> dict:
    """Reset warmups at gaps in the exchange dates or supplied exchange-slot positions."""
    if bar_slots is not None and (expected_dates is not None or len(bar_slots) != len(bars)):
        raise ValueError("Hourly indicators require one exchange-slot position per candle")
    expected = None
    if expected_dates is not None:
        sessions = sorted({day for value in expected_dates if (day := _date_key(value))})
        expected = {day: index for index, day in enumerate(sessions)}
    points: list[dict] = []
    segment_points: list[dict] = []
    segment_bars: list[_Prices] = []
    previous_key = None
    previous_slot = None

    for index, bar in enumerate(bars):
        day = _date_key(bar.get("date"))
        if day is None:
            raise ValueError("Indicator bars require unique, ascending ISO session dates")
        key = bar_slots[index] if bar_slots is not None else day
        if previous_key is not None and key <= previous_key:
            message = (
                "Indicator bars require unique, ascending ISO session dates" if bar_slots is None
                else "Hourly indicator bars require unique, ascending exchange slots"
            )
            raise ValueError(message)
        price = _valid_prices(bar)
        slot = bar_slots[index] if bar_slots is not None else expected.get(day) if expected is not None else None
        outside_calendar = expected is not None and slot is None
        has_gap = previous_slot is not None and slot != previous_slot + 1
        if outside_calendar or has_gap or price is None:
            _apply_segment(segment_bars, segment_points)
            segment_bars.clear()
            segment_points.clear()
        point = dict(
            date=day, squeeze_state=None, squeeze_released=None, momentum=None, momentum_histogram=None,
            tsi=None, tsi_signal=None, rsi=None, ema20=None, ema50=None,
            bb_upper=None, bb_middle=None, bb_lower=None, macd=None, macd_signal=None, macd_histogram=None,
            volume_sma20=None,
        )
        points.append(point)
        if price is not None and not outside_calendar:
            segment_bars.append(price)
            segment_points.append(point)
        previous_key, previous_slot = key, slot

    _apply_segment(segment_bars, segment_points)
    return {
        "parameters": {
            "squeeze": {"bb_length": _SQUEEZE_LENGTH, "bb_stddev_multiplier": _BB_MULTIPLIER,
                        "kc_length": _SQUEEZE_LENGTH, "kc_true_range_multiplier": _KC_MULTIPLIER,
                        "kc_average": "sma_true_range"},
            "momentum": {"length": _MOMENTUM_LENGTH, "baseline": "donchian_midpoint_and_sma_average",
                         "regression": "least_squares_endpoint"},
            "tsi": {"long_period": _TSI_LONG, "short_period": _TSI_SHORT, "signal_period": _TSI_SIGNAL,
                    "average": "ema_sma_seed"},
            "rsi": {"period": _RSI_LENGTH, "average": "wilder_sma_seed"},
            "ema": {"periods": [_EMA_SHORT, _EMA_LONG], "average": "ema_sma_seed"},
            "bollinger": {"period": _SQUEEZE_LENGTH, "stddev_multiplier": _BB_MULTIPLIER,
                          "middle_average": "sma", "stddev": "population"},
            "macd": {"fast_period": _MACD_FAST, "slow_period": _MACD_SLOW, "signal_period": _MACD_SIGNAL,
                     "average": "ema_sma_seed", "histogram": "dif_minus_dea"},
            "volume_sma": {"period": _VOLUME_SMA_LENGTH, "average": "sma"},
        },
        "points": points,
    }
