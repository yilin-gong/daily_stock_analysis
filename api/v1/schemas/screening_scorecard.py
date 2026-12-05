"""Historical stock screening scorecard response models."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class ScreeningFactorChange(BaseModel):
    key: str
    value: float | None = None
    previous_value: float | None = None
    change: float | None = None


class ScreeningMemberChange(BaseModel):
    code: str
    name: str | None = None
    status: Literal["entered", "exited", "retained"]
    rank: int | None = None
    previous_rank: int | None = None
    rank_change: int | None = None
    factor_changes: list[ScreeningFactorChange] = Field(default_factory=list)


class ScreeningScorecardComparison(BaseModel):
    status: Literal["ready", "partial", "unavailable"]
    reason: str | None = None
    previous_run_id: str | None = None
    previous_run_created_at: datetime | None = None
    current_count: int | None = None
    previous_count: int | None = None
    selection_variant_enabled: bool | None = None
    changes: list[ScreeningMemberChange] = Field(default_factory=list)


class ScreeningScorecardWindow(BaseModel):
    horizon_days: Literal[1, 5, 10]
    target_date: date | None = None
    status: Literal["completed", "partial", "waiting_for_trading_days", "missing_prices", "unavailable"]
    reason: str | None = None
    total_count: int = 0
    due_count: int = 0
    priced_count: int = 0
    missing_price_count: int = 0
    coverage_pct: float | None = None
    equal_weight_return_pct: float | None = None
    benchmark_return_pct: float | None = None
    excess_return_pct: float | None = None


class ScreeningScorecardPerformance(BaseModel):
    baseline_date: date | None = None
    baseline: Literal["next_session_open"]
    price_basis: Literal["split_dividend_adjusted"]
    benchmark: Literal["SPY"]
    reason: str | None = None
    refresh_pending: bool = False
    can_retry: bool = False
    windows: list[ScreeningScorecardWindow] = Field(default_factory=list)


class ScreeningRunScorecardResponse(BaseModel):
    run_id: str
    market: str
    strategy: str
    run_created_at: datetime | None = None
    status: Literal["ready", "unavailable"]
    reason: str | None = None
    candidate_count: int | None = None
    comparison: ScreeningScorecardComparison
    performance: ScreeningScorecardPerformance
