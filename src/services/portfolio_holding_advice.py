"""Read the holder's own guidance from the exact report behind a portfolio signal."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from src.core.trading_calendar import get_market_for_stock
from src.services.decision_signal_service import DecisionSignalService
from src.storage import AnalysisHistory, DatabaseManager, to_utc_naive_datetime


logger = logging.getLogger(__name__)


def _holder_text(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    try:
        report = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(report, dict) or report.get("success") is False:
        return None
    if report.get("decision_action_source") == "failed":
        return None
    if "decision_position_advice_sources" in report:
        branches = report["decision_position_advice_sources"]
        if not isinstance(branches, dict) or branches.get("has_position") not in ("model", "guardrail"):
            return None
    elif report.get("decision_action_source") == "missing":
        return None
    value = report
    for field in ("dashboard", "core_conclusion", "position_advice", "has_position"):
        if not isinstance(value, dict):
            return None
        value = value.get(field)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.casefold() in {"-", "--", "—", "n/a", "none", "null", "暂无", "暂无建议"}:
        return None
    return text


def load_portfolio_report_advice(signals: list[dict[str, Any]], db_manager: DatabaseManager) -> dict[int, str | None]:
    """Map each verified signal/report link to its optional holder advice."""
    from src.services.portfolio_signal_service import portfolio_signal_identity

    linked = [
        s for s in signals
        if s.get("source_type") in {"analysis", "agent"}
        and type(s.get("source_report_id")) is int and type(s.get("id")) is int
    ]
    if not linked:
        return {}
    report_ids = sorted({s["source_report_id"] for s in linked})
    reports = {}
    try:
        with db_manager.get_session() as session:
            for offset in range(0, len(report_ids), 400):
                rows = session.execute(select(
                    AnalysisHistory.id, AnalysisHistory.code, AnalysisHistory.report_type,
                    AnalysisHistory.raw_result, AnalysisHistory.created_at,
                ).where(AnalysisHistory.id.in_(report_ids[offset:offset + 400])))
                for report_id, code, kind, raw, created_at in rows:
                    if kind in {"market_review", "index"} or not code:
                        continue
                    reports[report_id] = (code, _holder_text(raw), created_at)
    except SQLAlchemyError:
        logger.warning("Could not load source reports for portfolio holding advice")
        return {}
    advice = {}
    for signal in linked:
        source = reports.get(signal["source_report_id"])
        if not source:
            continue
        report_code, holder_text, report_time = source
        stamp = signal.get("created_at")
        if stamp and report_time:
            try:
                signal_time = to_utc_naive_datetime(datetime.fromisoformat(stamp))
            except (TypeError, ValueError):
                continue
            if DecisionSignalService._coerce_history_created_at_to_utc_naive(report_time) > signal_time:
                continue
        market = signal.get("market")
        identity = portfolio_signal_identity(market, signal.get("stock_code"))
        if not identity or identity != portfolio_signal_identity(market, report_code):
            continue
        if get_market_for_stock(identity[1]) != market:
            continue
        advice[signal["id"]] = holder_text
    return advice
