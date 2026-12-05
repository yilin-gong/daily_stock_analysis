"""Wire types for the US homepage attention and holdings calendar."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field


HomeSource = Literal["holdings", "watchlist", "signals", "daily_prices", "indicators", "earnings"]
CoverageCount = Annotated[int, Field(strict=True, ge=0)]


class HomeAttentionCoverage(BaseModel):
    source: HomeSource
    status: Literal["checked", "partial", "unavailable"]
    checked_count: int | None = None
    requested_count: int | None = None
    reason: str | None = None
    reason_counts: dict[str, CoverageCount] = Field(default_factory=dict)
    as_of_session: date | None = None
    latest_close_checked_count: CoverageCount | None = None
    close_checked_count: CoverageCount | None = None
    volume_checked_count: CoverageCount | None = None
    refresh_pending: bool = False


class HomeEventNavigation(BaseModel):
    kind: Literal["report", "stock"]
    report_id: int | None = None


class HomeEventDetails(BaseModel):
    previous_action: str | None = None
    action: str | None = None
    decision_profile: str | None = None
    ratio: float | None = None
    baseline_sessions: int | None = None
    direction: Literal["up", "down"] | None = None
    moving_average_period: int | None = None
    current_close: float | None = None
    moving_average: float | None = None
    date_certainty: Literal["confirmed", "estimated"] | None = None
    source_url: str | None = None
    stale: bool | None = None


class HomeAttentionEvent(BaseModel):
    id: str
    kind: Literal["signal_changed", "volume_spike", "ma_cross", "earnings"]
    stock_code: str
    stock_name: str | None = None
    date: date
    date_end: date | None = None
    occurred_at: datetime | None = None
    time_of_day: Literal["before_open", "during_session", "after_close", "unknown"] = "unknown"
    source: str
    scope: Literal["holding", "watchlist"]
    navigation: HomeEventNavigation
    details: HomeEventDetails = Field(default_factory=HomeEventDetails)


class HomeAttentionSection(BaseModel):
    status: Literal["ready", "partial", "empty", "unavailable"]
    items: list[HomeAttentionEvent] = Field(default_factory=list)
    unavailable_sources: list[HomeSource] = Field(default_factory=list)
    coverage: list[HomeAttentionCoverage] = Field(default_factory=list)


class HomeHighlights(HomeAttentionSection):
    weekly_overlap_count: int = 0


class HomeWeeklyEvents(HomeAttentionSection):
    week_start: date
    week_end: date


class HomeAttentionResponse(BaseModel):
    attention: HomeHighlights
    weekly_events: HomeWeeklyEvents
    checked_at: datetime
    market_state: Literal["open", "closed", "unknown"]
    next_refresh_at: datetime | None = None
