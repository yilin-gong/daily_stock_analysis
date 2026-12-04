# -*- coding: utf-8 -*-
"""Resolve one coherent local daily-bar window across equivalent stock codes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import List, Optional, Sequence, Tuple

from src.repositories.stock_repo import StockRepository
from src.storage import StockDaily


@dataclass(frozen=True)
class StockDailyWindow:
    """A start bar and its forward bars from one stored stock-code shape."""

    code: str
    start_bar: StockDaily
    forward_bars: List[StockDaily]


def resolve_stock_daily_window(
    *,
    stock_repo: StockRepository,
    code_candidates: Sequence[str],
    expected_start_date: date,
    eval_window_days: int,
    expected_forward_dates: Optional[Sequence[date]] = None,
) -> Optional[StockDailyWindow]:
    """Choose one coherent window anchored to the expected trading session.

    Only candidates with a bar on the authoritative expected date are eligible.
    Complete windows outrank partial ones; remaining ties prefer more forward
    bars and then candidate order. Start and forward bars are never combined
    across code shapes. When calendar sessions are supplied, each forward bar
    must be from the corresponding session.
    """
    best_window: Optional[StockDailyWindow] = None
    best_key: Optional[Tuple[bool, int, int]] = None
    if isinstance(eval_window_days, bool) or not isinstance(eval_window_days, int):
        raise ValueError("eval_window_days must be a positive integer")
    required_bars = eval_window_days
    if required_bars <= 0:
        raise ValueError("eval_window_days must be a positive integer")

    for rank, code in enumerate(dict.fromkeys(code_candidates)):
        if not code:
            continue
        if expected_forward_dates is not None:
            dates = (expected_start_date, *expected_forward_dates)
            bars = stock_repo.get_daily_on_dates(code=code, dates=dates)
            start_bar = bars.get(expected_start_date)
            if start_bar is None or not _valid_close(start_bar):
                continue
            forward_bars = [bars[day] for day in expected_forward_dates if day in bars and _valid_close(bars[day])]
        else:
            start_bar = stock_repo.get_daily_on_date(code=code, target_date=expected_start_date)
            if start_bar is None or start_bar.close is None:
                continue
            forward_bars = stock_repo.get_forward_bars(
                code=code, analysis_date=start_bar.date, eval_window_days=required_bars,
            )
        key = (
            len(forward_bars) >= required_bars,
            len(forward_bars),
            -rank,
        )
        if best_key is None or key > best_key:
            best_key = key
            best_window = StockDailyWindow(
                code=code,
                start_bar=start_bar,
                forward_bars=forward_bars,
            )

    return best_window


def _valid_close(bar: StockDaily) -> bool:
    return bar.close is not None and isfinite(bar.close) and bar.close > 0
