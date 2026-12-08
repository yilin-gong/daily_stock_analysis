"""Inputs, comparable observations, and results for cash-adjusted stock valuation."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, FiniteFloat

from api.v1.schemas.stock_valuation import ValuationMetric


class OperatingBookAssumptions(BaseModel):
    reserve_months: FiniteFloat = Field(1, ge=0, le=12, description="Months of trailing monthly revenue reserved as operating cash")
    cash_realization: FiniteFloat = Field(1, ge=0, le=1, description="Fraction of excess cash credited to common equity")
    percentile: int = Field(50, description="Historical adjusted P/B percentile, 25, 50, or 75")
    manual_multiple: FiniteFloat | None = Field(None, gt=0, le=100)


class OperatingBookSample(BaseModel):
    fiscal_end: date
    filed_at: AwareDatetime
    quote_date: date
    market_cap: FiniteFloat
    book_value: FiniteFloat
    cash: FiniteFloat
    revenue_ttm: FiniteFloat
    shares_outstanding: FiniteFloat
    sec_url: str
    price_url: str
    adjusted_pb: FiniteFloat
    excess_cash: FiniteFloat | None = None
    recognized_cash: FiniteFloat | None = None
    operating_book: FiniteFloat | None = None


class OperatingBookPercentiles(BaseModel):
    p25: FiniteFloat | None = None
    p50: FiniteFloat | None = None
    p75: FiniteFloat | None = None


class OperatingBookHistory(BaseModel):
    count: int = 0
    minimum: int = 8
    reason: str | None = None
    percentiles: OperatingBookPercentiles = Field(default_factory=OperatingBookPercentiles)
    samples: list[OperatingBookSample] = Field(default_factory=list, max_length=20)


class OperatingBookResult(BaseModel):
    operating_cash_reserve: FiniteFloat | None = None
    excess_cash: FiniteFloat | None = None
    recognized_cash: FiniteFloat | None = None
    operating_book: FiniteFloat | None = None
    operating_value: FiniteFloat | None = None
    selected_multiple: FiniteFloat | None = None
    multiple_source: Literal["historical", "manual"] | None = None
    equity_value: FiniteFloat | None = None
    fair_value: FiniteFloat | None = None
    upside_pct: FiniteFloat | None = None
    low: FiniteFloat | None = None
    high: FiniteFloat | None = None


class OperatingBookValuationResponse(BaseModel):
    symbol: str
    company_name: str | None = None
    currency: str | None = None
    as_of: AwareDatetime
    price_date: date | None = None
    status: Literal["available", "partial", "unavailable", "unsupported", "pending"]
    reason: str | None = None
    warnings: list[str] = Field(default_factory=list)
    metrics: dict[str, ValuationMetric] = Field(default_factory=dict)
    assumptions: OperatingBookAssumptions = Field(default_factory=OperatingBookAssumptions)
    history: OperatingBookHistory = Field(default_factory=OperatingBookHistory)
    valuation: OperatingBookResult = Field(default_factory=OperatingBookResult)
