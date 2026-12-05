# -*- coding: utf-8 -*-
"""Schemas for LLM usage tracking API."""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class AttemptCounts(BaseModel):
    missing_receipt_calls: int = 0
    unknown_receipt_calls: int = 0
    integrity_retry_calls: int = 0


class CallTypeBreakdown(AttemptCounts):
    call_type: str = Field(..., description="'analysis' | 'agent' | 'market_review' | 'report_news' | 'backend_smoke'")
    calls: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int


class ModelBreakdown(AttemptCounts):
    model: str
    calls: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int
    max_total_tokens: int = 0


class UsageCallRecord(BaseModel):
    id: int
    called_at: str = Field(..., description="ISO datetime string")
    call_type: str
    model: str
    stock_code: Optional[str] = None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    receipt_status: Optional[Literal["recorded", "missing", "unknown"]] = None
    attempt_kind: Optional[str] = None
    backend: Optional[str] = None


class UsageSummaryResponse(AttemptCounts):
    period: str = Field(..., description="'today' | 'month' | 'all'")
    from_date: str = Field(..., description="ISO date string")
    to_date: str = Field(..., description="ISO date string")
    time_zone: Optional[str] = Field(None, description="Time zone of the reporting period")
    total_calls: int
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_tokens: int
    by_call_type: List[CallTypeBreakdown]
    by_model: List[ModelBreakdown]


class UsageDashboardResponse(UsageSummaryResponse):
    recent_calls: List[UsageCallRecord]
