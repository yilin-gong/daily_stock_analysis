"""Wire types for the US homepage attention and holdings calendar."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field


HomeSource = Literal["holdings", "watchlist", "signals", "daily_prices", "indicators", "earnings"]
KeyDateSource = Literal["macro_fed", "macro_bls", "macro_bea", "issuer_hearings", "macro_results", "earnings_results"]
KeyDateResultStatus = Literal["scheduled", "awaiting_release", "published", "unavailable"]
KeyDateImpactTopic = Literal[
    "interest_rates", "inflation", "labor_market", "economic_growth", "issuer_regulatory", "issuer_earnings",
]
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


class HomeKeyDateMetric(BaseModel):
    key: str
    label: str | None = None
    actual: float | None = None
    consensus: float | None = None
    previous: float | None = None
    unit: str
    currency: str | None = None
    consensus_count: CoverageCount | None = None
    reference_period: str | None = None
    previous_reference_period: str | None = None
    source_url: str | None = None
    previous_source_url: str | None = None
    consensus_source_url: str | None = None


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
    fiscal_period_end: date | None = None
    result_status: KeyDateResultStatus | None = None
    metrics: list[HomeKeyDateMetric] = Field(default_factory=list)
    impact_topics: list[KeyDateImpactTopic] = Field(default_factory=list)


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


class HomeKeyDateDetails(BaseModel):
    reference_period: str | None = None
    fiscal_period_end: date | None = None
    committee: str | None = None
    witness: str | None = None
    event_topic: str | None = None
    event_topic_zh: str | None = None
    statement_url: str | None = None
    next_scheduled_at: datetime | None = None
    next_source_url: str | None = None
    closed: bool | None = None
    stale: bool = False


class HomeKeyDate(BaseModel):
    id: str
    kind: Literal["fomc", "cpi", "employment", "gdp", "pce", "issuer_hearing", "earnings"]
    date: date
    date_end: date | None = None
    occurred_at: datetime | None = None
    time_of_day: Literal["exact", "before_open", "during_session", "after_close", "unknown"] = "unknown"
    title: str
    source: str
    source_url: str
    stock_code: str | None = None
    stock_name: str | None = None
    scope: Literal["market", "holding", "watchlist"]
    status: Literal["scheduled", "tentative", "requested"]
    result_status: KeyDateResultStatus
    metrics: list[HomeKeyDateMetric] = Field(default_factory=list)
    impact_topics: list[KeyDateImpactTopic] = Field(default_factory=list)
    details: HomeKeyDateDetails = Field(default_factory=HomeKeyDateDetails)


class HomeKeyDateCoverage(BaseModel):
    source: KeyDateSource
    status: Literal["checked", "partial", "unavailable"]
    checked_count: CoverageCount | None = None
    requested_count: CoverageCount | None = None
    reason: str | None = None
    fetched_at: datetime | None = None
    refresh_pending: bool = False


class HomeKeyDates(BaseModel):
    status: Literal["ready", "partial", "empty", "unavailable"]
    recent_status: Literal["ready", "partial", "empty", "unavailable"]
    items: list[HomeKeyDate] = Field(default_factory=list)
    recent_items: list[HomeKeyDate] = Field(default_factory=list)
    unavailable_sources: list[KeyDateSource] = Field(default_factory=list)
    coverage: list[HomeKeyDateCoverage] = Field(default_factory=list)
    window_start: date
    window_end: date
    recent_window_start: date
    recent_window_end: date
    timezone: Literal["America/New_York"] = "America/New_York"


class HomeAttentionResponse(BaseModel):
    attention: HomeHighlights
    weekly_events: HomeWeeklyEvents
    key_dates: HomeKeyDates | None = None
    checked_at: datetime
    market_state: Literal["open", "closed", "unknown"]
    next_refresh_at: datetime | None = None
