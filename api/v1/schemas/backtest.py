# -*- coding: utf-8 -*-
"""Backtest API schemas."""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Literal, Optional

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from typing_extensions import TypedDict

from api.v1.schemas.market_phase import MarketPhaseSummary
from src.schemas.decision_action import DecisionAction


class BacktestRunRequest(BaseModel):
    code: Optional[str] = Field(None, description="仅回测指定股票")
    force: bool = Field(False, description="强制重新计算")
    eval_window_days: Optional[int] = Field(None, ge=1, le=120, description="评估窗口（交易日数）")
    min_age_days: Optional[int] = Field(
        None, ge=0, le=365,
        description="分析记录最小天龄（0=不限）。省略时，美股按评估窗口收盘情况判断，其他市场使用配置值。",
    )
    analysis_date_from: Optional[date] = Field(None, description="分析日期起始（含）")
    analysis_date_to: Optional[date] = Field(None, description="分析日期结束（含）")
    limit: int = Field(200, ge=1, le=2000, description="最多评估的分析记录数，等待收盘或无法确定起始交易日的记录不占此额度")


class BacktestRunResponse(BaseModel):
    processed: int = Field(..., description="已检查的候选记录数，包含暂缓评估的记录")
    saved: int = Field(..., description="写入回测结果数")
    completed: int = Field(..., description="完成回测数")
    insufficient: int = Field(..., description="日线不足数")
    waiting_for_trading_days: int = Field(0, description="评估窗口尚未收盘的美股记录数")
    unusable_anchor_or_calendar: int = Field(0, description="起始交易日或交易日历不可验证的美股记录数")
    errors: int = Field(..., description="错误数")
    applied_eval_window_days: Optional[int] = Field(
        ...,
        description="实际生效的评估窗口（交易日数）",
    )
    message: Optional[str] = Field(None, description="空结果或降级时的诊断说明")
    diagnostics: Dict[str, Any] = Field(default_factory=dict, description="回测筛选与诊断信息")


class BacktestResultItem(BaseModel):
    analysis_history_id: int
    code: str
    stock_name: Optional[str] = None
    analysis_date: Optional[str] = None
    eval_window_days: int
    engine_version: str
    eval_status: str
    evaluated_at: Optional[str] = None
    operation_advice: Optional[str] = None
    action: Optional[DecisionAction] = None
    action_label: Optional[str] = None
    trend_prediction: Optional[str] = None
    market_phase: Optional[str] = None
    market_phase_summary: Optional[MarketPhaseSummary] = None
    position_recommendation: Optional[str] = None
    start_price: Optional[float] = None
    end_close: Optional[float] = None
    max_high: Optional[float] = None
    min_low: Optional[float] = None
    stock_return_pct: Optional[float] = None
    actual_return_pct: Optional[float] = None
    actual_movement: Optional[str] = None
    direction_expected: Optional[str] = None
    direction_correct: Optional[bool] = None
    outcome: Optional[str] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    hit_stop_loss: Optional[bool] = None
    hit_take_profit: Optional[bool] = None
    first_hit: Optional[str] = None
    first_hit_date: Optional[str] = None
    first_hit_trading_days: Optional[int] = None
    simulated_entry_price: Optional[float] = None
    simulated_exit_price: Optional[float] = None
    simulated_exit_reason: Optional[str] = None
    simulated_return_pct: Optional[float] = None


class BacktestResultsResponse(BaseModel):
    total: int
    page: int
    limit: int
    items: List[BacktestResultItem] = Field(default_factory=list)


class ForecastBacktestSession(BaseModel):
    entry_date: date
    samples: int
    correct: int


class ForecastBacktestPerformance(BaseModel):
    horizon_days: int
    lookback_days: int
    neutral_band_pct: float
    as_of: AwareDatetime
    sample_count: int
    correct_count: int
    accuracy_pct: Optional[float]
    stock_count: int
    session_count: int
    sample_truncated: bool
    coverage: Dict[str, int]
    baseline_accuracy_pct: Dict[str, Optional[float]]
    sessions: List[ForecastBacktestSession]


class ActiveLongCohortPoint(BaseModel):
    analysis_date: date
    member_count: int
    strategy_return_pct: float
    hold_return_pct: float
    strategy_index: Optional[float]
    hold_index: Optional[float]


class ActiveLongCohortComparison(BaseModel):
    status: Literal["available", "empty"]
    cohort_count: int
    member_count: int
    skipped_cohort_count: int
    strategy_return_pct: Optional[float]
    hold_return_pct: Optional[float]
    max_drawdown_pct: Optional[float]
    sharpe_per_cohort: Optional[float]
    points: List[ActiveLongCohortPoint]


class ActiveLongCohortUnavailable(BaseModel):
    status: Literal["unavailable"]
    reason: Literal["narrower_range_required"]


class PerformanceDiagnostics(TypedDict, total=False):
    __pydantic_config__ = ConfigDict(extra="allow")

    active_long_cohort: ActiveLongCohortComparison | ActiveLongCohortUnavailable


class PerformanceMetrics(BaseModel):
    scope: str
    code: Optional[str] = None
    eval_window_days: int
    engine_version: str
    computed_at: Optional[str] = None

    total_evaluations: int
    completed_count: int
    insufficient_count: int
    long_count: int
    cash_count: int
    win_count: int
    loss_count: int
    neutral_count: int

    direction_accuracy_pct: Optional[float] = None
    win_rate_pct: Optional[float] = None
    neutral_rate_pct: Optional[float] = None
    avg_stock_return_pct: Optional[float] = None
    avg_simulated_return_pct: Optional[float] = None

    stop_loss_trigger_rate: Optional[float] = None
    take_profit_trigger_rate: Optional[float] = None
    ambiguous_rate: Optional[float] = None
    avg_days_to_first_hit: Optional[float] = None

    advice_breakdown: Dict[str, Any] = Field(default_factory=dict)
    diagnostics: PerformanceDiagnostics = Field(default_factory=dict)
