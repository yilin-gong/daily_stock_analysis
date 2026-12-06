"""Normalized completed-session Tradytics observations for a US security."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

TradyticsMarketStructureSection = Literal["options", "gamma", "darkpool"]
TradyticsStructureStatus = Literal["ready", "partial", "empty", "pending", "stale", "unavailable", "unconfigured", "quota"]


class TradyticsStructureSource(BaseModel):
    status: TradyticsStructureStatus
    reason: str | None = None
    source: Literal["tradytics"] = "tradytics"
    source_url: str
    session_date: date | None = None
    observed_at: AwareDatetime | None = None
    data_as_of: AwareDatetime | None = None
    refresh_pending: bool = False
    provider_symbol: str | None = None


class TradyticsOptionsFlow(TradyticsStructureSource):
    call_premium_usd: float | None = None
    put_premium_usd: float | None = None
    net_premium_usd: float | None = None
    net_delta_usd: float | None = None
    put_call_ratio: float | None = Field(None, ge=0)
    prints: int | None = Field(None, ge=0)


class TradyticsDealerGamma(TradyticsStructureSource):
    spot: float | None = Field(None, gt=0)
    net_gamma_usd_per_1pct: float | None = None
    call_wall: float | None = Field(None, gt=0)
    put_wall: float | None = Field(None, gt=0)
    gamma_flip: float | None = Field(None, gt=0)
    max_pain: float | None = Field(None, gt=0)


class TradyticsDarkPoolLevel(BaseModel):
    price: float = Field(..., gt=0)
    notional_usd: float = Field(..., gt=0)
    low: float | None = Field(None, gt=0)
    high: float | None = Field(None, gt=0)
    prints: int | None = Field(None, gt=0)
    share: float | None = Field(None, ge=0, le=1)
    distance_pct: float | None = None


class TradyticsDarkPool(TradyticsStructureSource):
    window_sessions: Literal[10] = 10
    from_date: date | None = None
    to_date: date | None = None
    levels: list[TradyticsDarkPoolLevel] = Field(default_factory=list, max_length=6)


class TradyticsMarketStructureResponse(BaseModel):
    symbol: str
    market: Literal["us"] = "us"
    status: TradyticsStructureStatus
    reason: str | None = None
    report_id: int | None = None
    checked_at: AwareDatetime
    as_of: AwareDatetime | None = None
    session_date: date | None = None
    options_flow: TradyticsOptionsFlow | None = None
    dealer_gamma: TradyticsDealerGamma | None = None
    dark_pool: TradyticsDarkPool | None = None
