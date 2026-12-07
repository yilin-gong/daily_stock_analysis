"""On-demand issuer filings and earnings-call evidence for live and saved stock views."""

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query

from api.deps import get_config_dep, get_database_manager
from api.v1.schemas.stock_earnings import EarningsCallResponse, EarningsHistoryResponse
from src.config import Config
from src.market_phase_summary import extract_market_phase_summary
from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.services.report_technical_chart import SNAPSHOT_KEY, _aware_time, _mapping
from src.services.us_earnings_calls import get_us_earnings_call
from src.services.stock_earnings_guidance import attach_issuer_guidance
from src.services.stock_earnings_history import load_stock_earnings_history
from src.services.stock_earnings_expectations import add_earnings_expectations
from src.storage import DatabaseManager

router = APIRouter()


def _view_scope(code: str, report_id: int | None, db: DatabaseManager) -> tuple[dict, str | None]:
    symbol = alpaca_volume_symbol(code)
    now = datetime.now(timezone.utc)
    scope = {"symbol": symbol or code.upper(), "report_id": report_id, "as_of": now}
    if report_id is None:
        return scope, None if symbol else "unsupported_symbol"

    record = db.get_analysis_history_by_id(report_id)
    if record is None or not symbol or alpaca_volume_symbol(record.code) != symbol:
        raise HTTPException(status_code=404, detail={"error": "report_not_found", "message": "未找到该标的的分析报告"})
    context = _mapping(record.context_snapshot)
    phase = extract_market_phase_summary(context) or {}
    snapshot = _mapping(context.get(SNAPSHOT_KEY))
    if snapshot.get("stock_code") != record.code:
        snapshot = {}
    scope["as_of"] = None
    if record.report_type == "market_review" or context.get("report_kind") == "market_review" or (phase.get("market") or snapshot.get("market")) not in (None, "us"):
        return scope, "unsupported_symbol"
    if _mapping(record.raw_result).get("success") is False:
        return scope, "report_failed"
    observed = _aware_time(phase.get("market_local_time")) or _aware_time(snapshot.get("report_at"))
    known = [stamp for stamp in (observed, _aware_time(record.created_at)) if stamp is not None]
    if not known or min(known) > now:
        return scope, "missing_report_time"
    scope["as_of"] = min(known).astimezone(timezone.utc)
    return scope, None


@router.get("/{stock_code}/earnings-history", response_model=EarningsHistoryResponse, summary="查看美股已披露的季度财报和变化")
def stock_earnings_history(
    stock_code: str,
    report_id: int | None = Query(None, gt=0),
    include_forward: bool = Query(False, description="获取实时视图中的未来财季分析师预估"),
    db: DatabaseManager = Depends(get_database_manager),
    config: Config = Depends(get_config_dep),
) -> dict:
    scope, reason = _view_scope(stock_code, report_id, db)
    if reason:
        return {**scope, "status": "unavailable", "reason": reason, "quarters": []}
    history = load_stock_earnings_history(scope["symbol"], as_of=scope["as_of"], db_manager=db)
    history = attach_issuer_guidance(history, as_of=scope["as_of"])
    options = {"include_forward": True, "config": config} if include_forward and report_id is None else {}
    history = add_earnings_expectations(history, symbol=scope["symbol"], as_of=scope["as_of"],
                                        db_manager=db, live=report_id is None, **options)
    if report_id is None:
        scope["as_of"] = datetime.now(timezone.utc)
    return {**history, **scope}


@router.get("/{stock_code}/earnings-call", response_model=EarningsCallResponse, summary="查看指定财季的业绩电话会议摘要和来源")
def stock_earnings_call(
    stock_code: str,
    period_end: date,
    report_id: int | None = Query(None, gt=0),
    db: DatabaseManager = Depends(get_database_manager),
    config: Config = Depends(get_config_dep),
) -> dict:
    scope, reason = _view_scope(stock_code, report_id, db)
    scope["period_end"] = period_end
    if reason:
        return {**scope, "status": "unavailable", "reason": reason}

    # Bind the issuer's fiscal year and quarter to an actual disclosed period,
    # including non-calendar fiscal years and the report's historical cutoff.
    history = load_stock_earnings_history(scope["symbol"], as_of=scope["as_of"], db_manager=db)
    quarter = next((item for item in history.get("quarters", []) if str(item["period_end"]) == period_end.isoformat()), None)
    if quarter is None:
        reason = history.get("reason") if not history.get("quarters") or history.get("reason") == "source_pending" else None
        return {**scope, "status": "pending" if reason == "source_pending" else "unavailable", "reason": reason or "quarter_unavailable"}
    call = get_us_earnings_call(
        scope["symbol"], fiscal_year=quarter["fiscal_year"], fiscal_quarter=quarter["fiscal_quarter"],
        period_end=period_end, cutoff=scope["as_of"] if report_id is not None else None, config=config,
    )
    return {**call, **scope}
