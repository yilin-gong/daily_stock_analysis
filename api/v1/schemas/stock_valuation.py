"""Public inputs and scenario results for latest US stock valuations."""

from datetime import date, datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, FiniteFloat


class ValuationAssumptions(BaseModel):
    """Growth, discount, tax, and operating ratios are fractions."""

    revenue_growth: FiniteFloat | None = Field(None, ge=-0.95, le=2)
    long_run_revenue_growth: FiniteFloat | None = Field(None, ge=-0.95, le=2)
    ebitda_growth: FiniteFloat | None = Field(None, ge=-0.95, le=2)
    long_run_ebitda_growth: FiniteFloat | None = Field(None, ge=-0.95, le=2)
    target_ebitda_margin: FiniteFloat | None = Field(None, ge=-1, le=1)
    depreciation_pct: FiniteFloat | None = Field(None, ge=0, le=2)
    capex_pct: FiniteFloat | None = Field(None, ge=0, le=2)
    nwc_pct: FiniteFloat | None = Field(None, ge=-1, le=1)
    tax_rate: FiniteFloat | None = Field(None, ge=0, le=0.6)
    wacc: FiniteFloat | None = Field(None, gt=0, le=0.5)
    terminal_growth: FiniteFloat | None = Field(None, ge=-0.1, le=0.25)
    exit_ebitda_multiple: FiniteFloat | None = Field(None, gt=0, le=200)
    exit_revenue_multiple: FiniteFloat | None = Field(None, gt=0, le=100)
    exit_net_debt: FiniteFloat | None = Field(None, ge=-1e15, le=1e15)


class ValuationMetric(BaseModel):
    value: FiniteFloat
    source: str
    url: str | None = None
    source_urls: list[str] = Field(default_factory=list, max_length=12)
    period_end: date | None = None
    known_by: datetime | date | None = None
    basis: str | None = None


class ValuationMultiples(BaseModel):
    price_to_sales: FiniteFloat | None = None
    price_to_earnings: FiniteFloat | None = None
    price_to_book: FiniteFloat | None = None
    ev_to_ebit: FiniteFloat | None = None
    ev_to_ebitda: FiniteFloat | None = None
    ev_to_revenue: FiniteFloat | None = None
    enterprise_value: FiniteFloat | None = None


class ValuationProjection(BaseModel):
    year: int
    revenue: FiniteFloat
    ebitda: FiniteFloat
    depreciation: FiniteFloat
    ebit: FiniteFloat
    taxes: FiniteFloat
    capex: FiniteFloat
    change_in_nwc: FiniteFloat
    fcff: FiniteFloat
    pv_fcff: FiniteFloat


class ValuationScenario(BaseModel):
    years: Literal[5, 10]
    driver: Literal["revenue", "ebitda"]
    terminal_method: Literal["ev_ebitda", "ev_revenue", "perpetual_growth"]
    status: Literal["available", "unavailable"]
    reason: str | None = None
    fair_value: FiniteFloat | None = None
    exit_price: FiniteFloat | None = None
    implied_upside_pct: FiniteFloat | None = None
    enterprise_value: FiniteFloat | None = None
    terminal_enterprise_value: FiniteFloat | None = None
    sensitivity_low: FiniteFloat | None = None
    sensitivity_high: FiniteFloat | None = None
    net_debt: FiniteFloat | None = None
    exit_net_debt: FiniteFloat | None = None
    projections: list[ValuationProjection] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class StockValuationResponse(BaseModel):
    symbol: str
    company_name: str | None = None
    status: Literal["available", "partial", "unavailable", "unsupported", "pending"]
    reason: str | None = None
    currency: str | None = None
    as_of: AwareDatetime
    price_date: date | None = None
    warnings: list[str] = Field(default_factory=list)
    metrics: dict[str, ValuationMetric] = Field(default_factory=dict)
    multiples: ValuationMultiples = Field(default_factory=ValuationMultiples)
    assumptions: ValuationAssumptions = Field(default_factory=ValuationAssumptions)
    default_assumptions: ValuationAssumptions = Field(default_factory=ValuationAssumptions)
    assumption_sources: dict[str, Literal["user", "model_default", "ttm_ratio", "ttm_growth"]] = Field(default_factory=dict)
    models: list[ValuationScenario] = Field(default_factory=list)
