"""Market monitor response models."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

_PriceProvider = Literal["alpaca_sip", "yfinance"]


class SectorNewsEvidence(BaseModel):
    title: str
    url: str
    publisher: str | None = None
    published_at: datetime | None = None
    relationship: Literal["context", "reported_explanation"]
    summary: str | None = None


class MarketSectorItem(BaseModel):
    sector_id: str
    name: str
    name_zh: str | None = None
    symbol: str
    status: Literal["available", "missing"]
    as_of_date: date | None = None
    change_pct: float | None = None
    previous_close: float | None = None
    close: float | None = None
    source_url: str
    price_source_url: str | None = None
    provider: _PriceProvider | None = None
    news_status: Literal["linked_context", "no_verified_news", "pending", "unavailable"] = "unavailable"
    news_evidence: list[SectorNewsEvidence] = Field(default_factory=list)


class MarketSectorSnapshot(BaseModel):
    market: Literal["us"]
    status: Literal["ready", "partial", "unavailable"]
    reason: str | None = None
    as_of_date: date | None = None
    previous_session_date: date | None = None
    as_of: datetime | None = None
    retrieved_at: datetime | None = None
    provider: _PriceProvider | Literal["mixed"] | None = None
    missing_symbols: list[str]
    sectors: list[MarketSectorItem]
