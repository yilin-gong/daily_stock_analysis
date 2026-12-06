"""Period, metric and source contracts for a stock's historical financial results."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, FiniteFloat


class StockFiling(BaseModel):
    accession: str
    form: str
    filed: date | None = None
    accepted_at: AwareDatetime
    url: str


class EarningsComparison(BaseModel):
    previous: FiniteFloat
    current: FiniteFloat
    delta: FiniteFloat
    change_pct: FiniteFloat | None = None
    turn: Literal["profit_to_loss", "loss_to_profit"] | None = None
    previous_period_end: date


class EarningsComparisons(BaseModel):
    yoy: dict[str, EarningsComparison] = Field(default_factory=dict)
    qoq: dict[str, EarningsComparison] = Field(default_factory=dict)


class FiscalQuarter(BaseModel):
    period_start: date
    period_end: date
    fiscal_year: int
    fiscal_quarter: int = Field(ge=1, le=4)
    currency: str | None = None
    filing: StockFiling
    metrics: dict[str, FiniteFloat | None]
    metric_methods: dict[str, Literal["reported", "annual_less_ytd", "ytd_difference", "derived_ratio"]]
    metric_filings: dict[str, list[StockFiling]]
    comparisons: EarningsComparisons


class EarningsView(BaseModel):
    symbol: str
    report_id: int | None = None
    as_of: AwareDatetime | None = None
    status: Literal["available", "partial", "unavailable", "pending"]
    reason: str | None = None


class EarningsHistoryResponse(EarningsView):
    source: str = "sec_edgar"
    cik: str | None = None
    quarters: list[FiscalQuarter] = Field(default_factory=list)
    coverage_reason: str | None = None
    source_quality: str | None = None
    source_fetched_at: AwareDatetime | None = None
    recent_announcements: list[StockFiling] = Field(default_factory=list)


class CallSummaryPoint(BaseModel):
    category: Literal["management", "guidance", "qa"]
    text: str
    speaker: str | None = None
    text_zh: str | None = None
    format: Literal["fact", "excerpt"] = "excerpt"


class EarningsCallResponse(EarningsView):
    period_end: date
    fiscal_year: int | None = None
    fiscal_quarter: int | None = None
    call_date: date | None = None
    call_at: AwareDatetime | None = None
    published_at: AwareDatetime | None = None
    source_kind: Literal["full_transcript", "prepared_remarks"] | None = None
    source_label: str | None = None
    source_quality: Literal["seed_snapshot", "live"] | None = None
    source_observed_at: AwareDatetime | None = None
    source_url: str | None = None
    call_date_source_url: str | None = None
    summary: list[CallSummaryPoint] = Field(default_factory=list)
