"""Period, metric and source contracts for a stock's historical financial results."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, FiniteFloat


class StockFiling(BaseModel):
    accession: str | None = None
    form: str
    filed: date | None = None
    accepted_at: AwareDatetime | None = None
    url: str
    source_kind: Literal["sec_filing", "issuer_release"] = "sec_filing"
    source_label: str | None = None
    published_at: AwareDatetime | None = None
    known_by: AwareDatetime | None = None
    period_end: date | None = None


class EarningsComparison(BaseModel):
    previous: FiniteFloat
    current: FiniteFloat
    delta: FiniteFloat
    change_pct: FiniteFloat | None = None
    turn: Literal["profit_to_loss", "loss_to_profit"] | None = None
    previous_period_end: date
    original_previous: FiniteFloat | None = None
    comparison_source_url: str | None = None


class EarningsComparisons(BaseModel):
    yoy: dict[str, EarningsComparison] = Field(default_factory=dict)
    qoq: dict[str, EarningsComparison] = Field(default_factory=dict)


class AnalystEstimate(BaseModel):
    estimate: FiniteFloat
    basis: Literal["reported", "adjusted", "provider_comparable"]
    currency: str
    source_label: str
    source_url: str
    known_by: AwareDatetime
    analyst_count: int | None = Field(default=None, ge=0)


class EarningsExpectation(AnalystEstimate):
    actual: FiniteFloat
    delta: FiniteFloat
    surprise_pct: FiniteFloat | None = None
    outcome: Literal["beat", "miss", "met"]
    comparison_method: Literal["provider_pair", "company_vs_estimate"] = "provider_pair"
    actual_source_url: str | None = None


class EarningsEstimateRevisions(BaseModel):
    up: int | None = Field(default=None, ge=0)
    down: int | None = Field(default=None, ge=0)


class ForwardAnalystEstimate(AnalystEstimate):
    estimate_low: FiniteFloat | None = None
    estimate_high: FiniteFloat | None = None
    revision_counts: dict[Literal["7", "30"], EarningsEstimateRevisions] = Field(default_factory=dict)


class ForwardEarningsQuarter(BaseModel):
    period_end: date
    period_end_basis: Literal["verified", "provider"]
    fiscal_year: int | None = None
    fiscal_quarter: int | None = Field(default=None, ge=1, le=4)
    expected_report_date: date | None = None
    estimates: dict[Literal["revenue", "eps"], ForwardAnalystEstimate]


class IssuerGuidance(BaseModel):
    low: FiniteFloat
    high: FiniteFloat
    basis: Literal["reported", "adjusted"]
    currency: str
    source_label: str
    source_url: str
    known_by: AwareDatetime
    actual: FiniteFloat | None = None
    actual_source_url: str | None = None
    actual_known_by: AwareDatetime | None = None
    outcome: Literal["above", "within", "below"] | None = None
    adjustment_basis: str | None = None


class IssuerGuidanceNote(BaseModel):
    metric: Literal["year_end_arr", "fiscal_year_revenue"]
    target_year: int
    low: FiniteFloat
    high: FiniteFloat
    currency: str
    source_label: str
    source_url: str
    known_by: AwareDatetime


class FiscalQuarter(BaseModel):
    period_start: date
    period_end: date
    fiscal_year: int
    fiscal_quarter: int = Field(ge=1, le=4)
    currency: str | None = None
    accounting_basis: Literal["us_gaap", "ifrs"] | None = None
    filing: StockFiling
    metrics: dict[str, FiniteFloat | None]
    metric_methods: dict[str, Literal["reported", "annual_less_ytd", "ytd_difference", "derived_ratio", "revenue_less_cost"]]
    metric_scopes: dict[Literal["net_income"], Literal["issuer_attributable"]] = Field(default_factory=dict)
    metric_filings: dict[str, list[StockFiling]]
    comparisons: EarningsComparisons
    issuer_guidance_notes: list[IssuerGuidanceNote] = Field(default_factory=list)
    issuer_guidance: dict[Literal["revenue", "eps"], IssuerGuidance] = Field(default_factory=dict)
    analyst_estimates: dict[Literal["revenue", "eps"], AnalystEstimate] = Field(default_factory=dict)
    expectations: dict[Literal["revenue", "eps"], EarningsExpectation] = Field(default_factory=dict)


class EarningsView(BaseModel):
    symbol: str
    report_id: int | None = None
    as_of: AwareDatetime | None = None
    status: Literal["available", "partial", "unavailable", "pending"]
    reason: str | None = None


class EarningsHistoryResponse(EarningsView):
    source: str = "sec_edgar"
    issuer_url: str | None = None
    cik: str | None = None
    quarters: list[FiscalQuarter] = Field(default_factory=list)
    coverage_reason: str | None = None
    source_quality: str | None = None
    source_fetched_at: AwareDatetime | None = None
    expectations_pending: bool = False
    forward_estimates: list[ForwardEarningsQuarter] = Field(default_factory=list)
    forward_estimates_pending: bool = False
    recent_announcements: list[StockFiling] = Field(default_factory=list)
    newer_periodic_filing: StockFiling | None = None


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
