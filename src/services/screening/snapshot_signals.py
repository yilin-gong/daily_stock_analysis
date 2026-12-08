"""Metrics precomputed from completed U.S. sessions in the snapshot."""

import hashlib
import math
from collections.abc import Iterator

import pandas as pd

from src.services.screening.models import HardFilterConfig


US_COMPLETED_SESSION_STRATEGIES = frozenset({
    "us_momentum_liquidity",
    "us_momentum_6_1",
    "us_near_52w_high",
    "us_volume_breakout_20d",
    "us_low_volatility_63d",
})

_SIGNAL_FILTERS = (
    ("momentum_6_1_pct_min", "momentum_6_1_pct"),
    ("distance_52w_high_pct_min", "distance_52w_high_pct"),
    ("breakout_prior_20d_pct_min", "breakout_prior_20d_pct"),
    ("prior_20d_volume_ratio_min", "prior_20d_volume_ratio"),
    ("volatility_63d_pct_max", "volatility_63d_pct"),
)
SIGNAL_RANK_COLUMNS = {
    "momentum_6_1_pct": False,
    "distance_52w_high_pct": False,
    "breakout_prior_20d_pct": False,
    "volatility_63d_pct": True,
}
_SIGNAL_LABELS = {
    "momentum_6_1_pct": ("6–1 月复权涨跌幅", "%"),
    "distance_52w_high_pct": ("收盘价距 52 周高点", "%"),
    "breakout_prior_20d_pct": ("收盘价超出前 20 日高点", "%"),
    "prior_20d_volume_ratio": ("成交量相对前 20 日均值", " 倍"),
    "volatility_63d_pct": ("63 日年化波动率", "%"),
}


def active_signal_filters(filters: HardFilterConfig) -> Iterator[tuple[str, str, float]]:
    for name, column in _SIGNAL_FILTERS:
        threshold = getattr(filters, name)
        if threshold is not None:
            yield name, column, threshold


def signal_numbers(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").replace([math.inf, -math.inf], math.nan)


def signal_coverage(frame: pd.DataFrame, filters: HardFilterConfig) -> tuple[int, str] | None:
    columns = [column for _, column, _ in active_signal_filters(filters)]
    if not columns or any(column not in frame for column in columns):
        return None
    usable = pd.DataFrame({column: signal_numbers(frame[column]).notna() for column in columns}).all(axis=1)
    symbols = sorted({str(code).upper().replace("-", ".") for code in frame.loc[usable, "code"]})
    return int(usable.sum()), hashlib.sha256("\n".join(symbols).encode("ascii")).hexdigest()


def describe_signal_observations(signals: object, weights: dict[str, float]) -> Iterator[tuple[str, str, float]]:
    if not isinstance(signals, dict):
        return
    for field, (label, unit) in _SIGNAL_LABELS.items():
        if field == "prior_20d_volume_ratio":
            allowed = weights.get("breakout_prior_20d_pct", 0) > 0
        else:
            allowed = weights.get(field, 0) > 0
        value = signals.get(field)
        if allowed and type(value) in (int, float) and math.isfinite(value):
            yield field, f"{label} {value:.2f}{unit}", value
