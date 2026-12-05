# SPDX-License-Identifier: CC-BY-NC-SA-4.0
# Adapted from Volume SuperTrend AI (Expo) by Zeiierman.
# https://www.tradingview.com/script/eTgP2ymK-Volume-SuperTrend-AI-Expo/
# https://creativecommons.org/licenses/by-nc-sa/4.0/
"""Volume SuperTrend and the original distance-weighted KNN classification."""

from __future__ import annotations

from collections import deque
from datetime import date, datetime
from math import isfinite
from typing import Literal, Mapping, Sequence, TypedDict

Direction = Literal["bullish", "bearish"]
AiLabel = Literal["bullish", "bearish", "neutral"]
MovingAverage = Literal["SMA", "EMA", "WMA", "RMA", "VWMA"]

_AVERAGES = {"SMA", "EMA", "WMA", "RMA", "VWMA"}
_DISTANCE_EPSILON = 1e-6


class VolumeSuperTrendPoint(TypedDict):
    date: str
    supertrend: float | None
    direction: Direction | None
    direction_change: Direction | None
    ai_score: float | None
    ai_label: AiLabel | None
    ai_trend_start: Direction | None
    ai_signal: Direction | None


class _Average:
    def __init__(self, method: str, length: int):
        self.method = method
        self.length = length
        self.samples: deque[float] = deque(maxlen=length)
        self.average: float | None = None

    def push(self, value: float) -> float | None:
        if self.method == "EMA":
            alpha = 2 / (self.length + 1)
            self.average = value if self.average is None else alpha * value + (1 - alpha) * self.average
            return self.average
        if self.method == "RMA" and self.average is not None:
            alpha = 1 / self.length
            self.average = alpha * value + (1 - alpha) * self.average
            return self.average

        self.samples.append(value)
        if len(self.samples) < self.length:
            return None
        if self.method == "WMA":
            total = sum(weight * sample for weight, sample in enumerate(self.samples, start=1))
            return total / (self.length * (self.length + 1) / 2)
        self.average = sum(self.samples) / self.length
        return self.average


def _empty_point(day: date) -> VolumeSuperTrendPoint:
    return {
        "date": day.isoformat(), "supertrend": None, "direction": None, "direction_change": None,
        "ai_score": None, "ai_label": None, "ai_trend_start": None, "ai_signal": None,
    }


def _as_date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("Volume SuperTrend requires a valid daily candle date")


def _number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def _read_candle(row: Mapping[str, object]) -> tuple[float, float, float, float] | None:
    opened, high, low, close, volume = (_number(row.get(field)) for field in ("open", "high", "low", "close", "volume"))
    if opened is None or high is None or low is None or close is None or volume is None:
        return None
    if not (0 < low <= min(opened, close) <= max(opened, close) <= high and volume >= 0):
        return None
    return high, low, close, volume


def _weighted_knn(samples: deque[tuple[float, int]], current: float, neighbors: int) -> float:
    # The Pine inputs list the current candle first. Stable sorting preserves
    # its newest-first tie ordering when two SuperTrend levels are equidistant.
    nearest = sorted(reversed(samples), key=lambda sample: abs(current - sample[0]))[:neighbors]
    weighted_sum = total_weight = 0.0
    for level, label in nearest:
        weight = 1 / (abs(current - level) + _DISTANCE_EPSILON)
        weighted_sum += weight * label
        total_weight += weight
    return weighted_sum / total_weight


class _Trend:
    def __init__(
        self,
        length: int,
        factor: float,
        neighbors: int,
        data_points: int,
        price_length: int,
        prediction_length: int,
        moving_average: MovingAverage,
    ):
        self.factor = factor
        self.neighbors = neighbors
        self.volume_squared = moving_average == "VWMA"
        center_method = "SMA" if self.volume_squared else moving_average
        self.center_price = _Average(center_method, length)
        self.center_weight = _Average(center_method, length)
        self.atr = _Average("RMA", length)
        self.price_trend = _Average("WMA", price_length)
        self.prediction_trend = _Average("WMA", prediction_length)
        self.samples: deque[tuple[float, int]] = deque(maxlen=max(data_points, neighbors))
        self.previous_close: float | None = None
        self.previous_upper = self.previous_lower = 0.0
        self.previous_supertrend: float | None = None
        self.previous_direction: Direction | None = None
        self.previous_label: AiLabel | None = None

    def push(self, point: VolumeSuperTrendPoint, high: float, low: float, close: float, volume: float) -> None:
        previous_close = self.previous_close
        self.previous_close = close
        true_range = high - low if previous_close is None else max(high - low, abs(high - previous_close), abs(low - previous_close))
        atr = self.atr.push(true_range)
        price_trend = self.price_trend.push(close)
        weight = volume * volume if self.volume_squared else volume
        center_price = self.center_price.push(close * weight)
        center_weight = self.center_weight.push(weight)

        if atr is None or center_price is None or not center_weight:
            self.previous_upper = self.previous_lower = 0.0
            self.previous_supertrend = self.previous_direction = self.previous_label = None
            self.prediction_trend.samples.clear()
            self.samples.clear()
            return

        center = center_price / center_weight
        upper, lower = center + self.factor * atr, center - self.factor * atr
        if not (isfinite(upper) and isfinite(lower)):
            return
        if upper >= self.previous_upper and (previous_close is None or previous_close <= self.previous_upper):
            upper = self.previous_upper
        if lower <= self.previous_lower and (previous_close is None or previous_close >= self.previous_lower):
            lower = self.previous_lower

        if self.previous_supertrend is None:
            direction: Direction = "bearish"
        elif self.previous_supertrend == self.previous_upper:
            direction = "bullish" if close > upper else "bearish"
        else:
            direction = "bearish" if close < lower else "bullish"
        supertrend = lower if direction == "bullish" else upper
        direction_change = direction if self.previous_direction is not None and direction != self.previous_direction else None
        self.previous_direction, self.previous_supertrend = direction, supertrend
        self.previous_upper, self.previous_lower = upper, lower
        point.update(supertrend=supertrend, direction=direction, direction_change=direction_change)

        prediction = self.prediction_trend.push(supertrend)
        if prediction is None or price_trend is None:
            return
        self.samples.append((supertrend, int(price_trend > prediction)))
        if len(self.samples) < self.samples.maxlen:
            return

        score = _weighted_knn(self.samples, supertrend, self.neighbors)
        if score == 1.0:
            label: AiLabel = "bullish"
        elif score == 0.0:
            label = "bearish"
        else:
            label = "neutral"
        point.update(ai_score=score, ai_label=label)
        if label != "neutral":
            if self.previous_label is not None and self.previous_label != label:
                point["ai_trend_start"] = label
            if direction_change == label:
                point["ai_signal"] = label
        self.previous_label = label


def calculate_volume_supertrend(
    rows: Sequence[Mapping[str, object]],
    *,
    expected_dates: Sequence[date | str] | None = None,
    bar_slots: Sequence[int] | None = None,
    length: int = 10,
    factor: float = 2.5,
    neighbors: int = 3,
    data_points: int = 10,
    price_length: int = 20,
    prediction_length: int = 100,
    moving_average: MovingAverage = "WMA",
) -> list[VolumeSuperTrendPoint]:
    """Return one point per OHLCV candle, in the same order.

    Ordered exchange dates or hourly slot positions identify missing intervals.
    Invalid candles and missing intervals start a new warmup. A direction is
    exposed once the band is computable, and a KNN classification only after
    every training label in the lookback has actually been computed.
    """
    for value, name, minimum, maximum in (
        (length, "length", 1, None), (neighbors, "neighbors", 1, 100), (data_points, "data_points", 1, 100),
        (price_length, "price_length", 2, 500), (prediction_length, "prediction_length", 2, 500),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum or (maximum is not None and value > maximum):
            raise ValueError(f"Invalid Volume SuperTrend {name}")
    multiplier = _number(factor)
    if multiplier is None or moving_average not in _AVERAGES:
        raise ValueError("Invalid Volume SuperTrend factor or moving average")
    if bar_slots is not None and (expected_dates is not None or len(bar_slots) != len(rows)):
        raise ValueError("Hourly Volume SuperTrend requires one exchange-slot position per candle")
    calendar: dict[date, int] | None = None
    if expected_dates is not None:
        trading_days = [_as_date(day) for day in expected_dates]
        if any(previous >= current for previous, current in zip(trading_days, trading_days[1:])):
            raise ValueError("Volume SuperTrend trading dates must be unique and ascending")
        calendar = {day: index for index, day in enumerate(trading_days)}

    points: list[VolumeSuperTrendPoint] = []
    trend: _Trend | None = None
    previous_key = None
    previous_slot = None
    for index, row in enumerate(rows):
        day = _as_date(row.get("date"))
        key = bar_slots[index] if bar_slots is not None else day
        if previous_key is not None and key <= previous_key:
            raise ValueError("Volume SuperTrend candles must be unique and ascending")
        previous_key = key
        slot = bar_slots[index] if bar_slots is not None else calendar.get(day) if calendar is not None else None
        candle = _read_candle(row)
        point = _empty_point(day)
        points.append(point)
        if candle is None or (calendar is not None and slot is None):
            trend = None
            previous_slot = None
            continue
        if trend is None or (previous_slot is not None and slot != previous_slot + 1):
            trend = _Trend(length, multiplier, neighbors, data_points, price_length, prediction_length, moving_average)
        trend.push(point, *candle)
        previous_slot = slot
    return points
