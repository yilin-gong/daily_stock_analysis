# -*- coding: utf-8 -*-
"""Backtest orchestration service."""

from __future__ import annotations

import logging
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
from math import isclose
from typing import Any, Dict, Iterator, List, Optional, Tuple

from sqlalchemy import and_, case, or_, select
from sqlalchemy.orm import Session

from data_provider.base import canonical_stock_code, normalize_stock_code
from src.config import get_config
from src.core.backtest_engine import DEFAULT_BACKTEST_ENGINE_VERSION, OVERALL_SENTINEL_CODE, BacktestEngine, EvaluationConfig
from src.core.backtest_sample_risk import summarize_sample_risk
from src.core.trading_calendar import get_market_now, get_trading_session_close
from src.market_phase_summary import (
    extract_market_phase_summary,
    normalize_analysis_phase_bucket,
)
from src.repositories.backtest_repo import MARKET_REVIEW_REPORT_TYPE, BacktestRepository
from src.repositories.stock_repo import StockRepository
from src.schemas.decision_action import build_action_fields
from src.services.backtest_outcome_scope import BacktestOutcomeScope, ClosedOutcomeWindows
from src.services.decision_signal_us_prices import UsSignalOutcomePrices
from src.services.stock_code_utils import (
    normalize_code as normalize_backtest_code,
    resolve_daily_stock_identity,
    _build_market_code_variants,
    _normalize_code_and_exchange,
)
from src.services.stock_list_parser import AnalysisTarget
from src.services.stock_daily_start_resolver import resolve_stock_daily_start
from src.services.stock_daily_window_resolver import resolve_stock_daily_window
from src.storage import AnalysisHistory, BacktestResult, BacktestSummary, DatabaseManager
from src.utils.data_processing import normalize_non_finite_json_values, parse_json_field

logger = logging.getLogger(__name__)

_PHASE_SUMMARY_LIMIT_MESSAGE = (
    "Phase-filtered summary candidate set matches too many rows; "
    "narrow the analysis date range, stock code, or evaluation window."
)
_PHASE_RESULTS_LIMIT_MESSAGE = (
    "Phase-filtered results match too many rows; "
    "narrow the analysis date range, stock code, or evaluation window."
)
_BACKTEST_OUTCOME_LIMIT = 100


def _selected_version(config, requested: Optional[str] = None) -> str:
    if requested is not None:
        return requested
    configured = getattr(config, "backtest_engine_version", None)
    return DEFAULT_BACKTEST_ENGINE_VERSION if configured in {None, "", "v1", "v2"} else configured


class BacktestService:
    """Service layer to run and query backtests."""

    MAX_DYNAMIC_SUMMARY_ROWS = 2000

    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()
        self.repo = BacktestRepository(self.db)
        self.stock_repo = StockRepository(self.db)

    def run_backtest(
        self,
        *,
        code: Optional[str] = None,
        force: bool = False,
        eval_window_days: Optional[int] = None,
        min_age_days: Optional[int] = None,
        analysis_date_from: Optional[date] = None,
        analysis_date_to: Optional[date] = None,
        limit: int = 200,
    ) -> Dict[str, Any]:
        config = get_config()

        if analysis_date_from and analysis_date_to and analysis_date_from > analysis_date_to:
            raise ValueError("analysis_date_from cannot be after analysis_date_to")

        query_code = self._normalize_code(code)
        diagnostic_code = self._normalize_code_for_display(code)

        if eval_window_days is None:
            eval_window_days = getattr(config, "backtest_eval_window_days", 10)
        if (
            isinstance(eval_window_days, bool)
            or not isinstance(eval_window_days, int)
            or eval_window_days <= 0
        ):
            raise ValueError("eval_window_days must be a positive integer")
        default_age = min_age_days is None
        if default_age:
            min_age_days = getattr(config, "backtest_min_age_days", 14)
        min_age_days = int(min_age_days)
        request_time = datetime.now()

        engine_version = _selected_version(config)
        neutral_band_pct = float(getattr(config, "backtest_neutral_band_pct", 2.0))

        eval_config = EvaluationConfig(
            eval_window_days=int(eval_window_days),
            neutral_band_pct=neutral_band_pct,
            engine_version=str(engine_version),
        )

        limit_int = int(limit)
        candidates = self._iter_run_candidates(
            code=query_code,
            min_age_days=min_age_days,
            include_recent_us=default_age,
            as_of=request_time,
            limit=limit_int,
            eval_window_days=int(eval_window_days),
            engine_version=str(engine_version),
            force=force,
            analysis_date_from=analysis_date_from,
            analysis_date_to=analysis_date_to,
        )

        processed = 0
        completed = 0
        insufficient = 0
        waiting_for_trading_days = 0
        unusable_anchor_or_calendar = 0
        errors = 0
        reason_counts: Counter[str] = Counter()
        us_sessions: Optional[UsSignalOutcomePrices] = None
        refill_attempts: set[tuple[str, date]] = set()

        results_to_save: List[BacktestResult] = []

        for analysis in candidates:
            if len(results_to_save) >= limit_int:
                break
            processed += 1

            try:
                analysis_date = self._resolve_analysis_date(analysis)
                if analysis_date is None:
                    errors += 1
                    results_to_save.append(
                        BacktestResult(
                            analysis_history_id=analysis.id,
                            code=analysis.code,
                            eval_window_days=int(eval_window_days),
                            engine_version=str(engine_version),
                            eval_status="error",
                            evaluated_at=datetime.now(),
                            operation_advice=analysis.operation_advice,
                        )
                    )
                    continue
                start_resolution = resolve_stock_daily_start(
                    stock_code=analysis.code,
                    context_snapshot=analysis.context_snapshot,
                    analysis_date=analysis_date,
                )
                daily_identity = start_resolution.identity
                daily_code_candidates = (
                    list(daily_identity.code_candidates)
                    if daily_identity is not None
                    else []
                )
                expected_start_date = start_resolution.expected_start_date
                local_start_date = start_resolution.backtest_start_date
                expected_forward_dates = None
                if daily_identity is not None and daily_identity.market == "us":
                    local_start_date = expected_start_date
                    if us_sessions is None:
                        us_sessions = UsSignalOutcomePrices(allow_refill=False)
                    if expected_start_date is None:
                        reason = start_resolution.failure_reason or "unresolvable_expected_start_date"
                        if not us_sessions.calendar_available:
                            reason = "trading_calendar_unavailable"
                        reason_counts[reason] += 1
                        unusable_anchor_or_calendar += 1
                        continue
                    sessions, reason = us_sessions.expected_dates(expected_start_date, eval_window_days)
                    if reason == "window_not_due":
                        reason_counts[reason] += 1
                        waiting_for_trading_days += 1
                        continue
                    if reason:
                        reason_counts[reason] += 1
                        unusable_anchor_or_calendar += 1
                        continue
                    expected_forward_dates = sessions[1:]
                daily_window = None
                if local_start_date is not None:
                    daily_window = resolve_stock_daily_window(
                        stock_repo=self.stock_repo,
                        code_candidates=daily_code_candidates,
                        expected_start_date=local_start_date,
                        eval_window_days=int(eval_window_days),
                        expected_forward_dates=expected_forward_dates,
                        require_completed_us_basis=expected_forward_dates is not None,
                    )

                if (
                    daily_identity is not None
                    and expected_start_date is not None
                    and (
                        daily_window is None
                        or len(daily_window.forward_bars) < int(eval_window_days)
                    )
                ):
                    refill_key = (daily_identity.refill_code, expected_start_date)
                    if refill_key not in refill_attempts:
                        refill_attempts.add(refill_key)
                        self._try_fill_daily_data(
                            code=daily_identity.refill_code,
                            analysis_date=expected_start_date,
                            eval_window_days=eval_window_days,
                        )
                        daily_window = resolve_stock_daily_window(
                            stock_repo=self.stock_repo,
                            code_candidates=daily_code_candidates,
                            expected_start_date=expected_start_date,
                            eval_window_days=int(eval_window_days),
                            expected_forward_dates=expected_forward_dates,
                            require_completed_us_basis=expected_forward_dates is not None,
                        )

                if daily_window is None:
                    insufficient += 1
                    reason_counts["missing_daily_bars"] += 1
                    results_to_save.append(
                        BacktestResult(
                            analysis_history_id=analysis.id,
                            code=analysis.code,
                            analysis_date=analysis_date,
                            eval_window_days=int(eval_window_days),
                            engine_version=str(engine_version),
                            eval_status="insufficient_data",
                            evaluated_at=datetime.now(),
                            operation_advice=analysis.operation_advice,
                        )
                    )
                    continue

                withheld_targets = bool(
                    expected_forward_dates is not None
                    and (analysis.stop_loss is not None or analysis.take_profit is not None)
                    and not self._us_target_basis_verified(analysis, daily_window.start_bar)
                )
                evaluation = BacktestEngine.evaluate_single(
                    operation_advice=analysis.operation_advice,
                    analysis_date=daily_window.start_bar.date,
                    start_price=float(daily_window.start_bar.close),
                    forward_bars=daily_window.forward_bars,
                    stop_loss=None if withheld_targets else analysis.stop_loss,
                    take_profit=None if withheld_targets else analysis.take_profit,
                    config=eval_config,
                )

                status = evaluation.get("eval_status")
                if withheld_targets and status == "completed" and evaluation["position_recommendation"] == "long":
                    evaluation.update(
                        first_hit=None, simulated_entry_price=None, simulated_exit_price=None,
                        simulated_return_pct=None, simulated_exit_reason="unverified_target_price_basis",
                    )
                if status == "insufficient_data":
                    insufficient += 1
                    reason_counts["missing_daily_bars"] += 1
                elif status == "completed":
                    completed += 1
                else:
                    errors += 1

                results_to_save.append(
                    BacktestResult(
                        analysis_history_id=analysis.id,
                        code=analysis.code,
                        analysis_date=analysis_date,
                        eval_window_days=int(evaluation.get("eval_window_days") or eval_window_days),
                        engine_version=str(evaluation.get("engine_version") or engine_version),
                        eval_status=str(evaluation.get("eval_status") or "error"),
                        evaluated_at=datetime.now(),
                        operation_advice=evaluation.get("operation_advice"),
                        position_recommendation=evaluation.get("position_recommendation"),
                        start_price=evaluation.get("start_price"),
                        end_close=evaluation.get("end_close"),
                        max_high=evaluation.get("max_high"),
                        min_low=evaluation.get("min_low"),
                        stock_return_pct=evaluation.get("stock_return_pct"),
                        direction_expected=evaluation.get("direction_expected"),
                        direction_correct=evaluation.get("direction_correct"),
                        outcome=evaluation.get("outcome"),
                        stop_loss=evaluation.get("stop_loss"),
                        take_profit=evaluation.get("take_profit"),
                        hit_stop_loss=evaluation.get("hit_stop_loss"),
                        hit_take_profit=evaluation.get("hit_take_profit"),
                        first_hit=evaluation.get("first_hit"),
                        first_hit_date=evaluation.get("first_hit_date"),
                        first_hit_trading_days=evaluation.get("first_hit_trading_days"),
                        simulated_entry_price=evaluation.get("simulated_entry_price"),
                        simulated_exit_price=evaluation.get("simulated_exit_price"),
                        simulated_exit_reason=evaluation.get("simulated_exit_reason"),
                        simulated_return_pct=evaluation.get("simulated_return_pct"),
                    )
                )

            except Exception as exc:
                errors += 1
                logger.error(f"回测失败: {analysis.code}#{analysis.id}: {exc}")
                results_to_save.append(
                    BacktestResult(
                        analysis_history_id=analysis.id,
                        code=analysis.code,
                        analysis_date=self._resolve_analysis_date(analysis),
                        eval_window_days=int(eval_window_days),
                        engine_version=str(engine_version),
                        eval_status="error",
                        evaluated_at=datetime.now(),
                        operation_advice=analysis.operation_advice,
                    )
                )

        def update_summaries(session: Session) -> None:
            touched_codes = {self._normalize_summary_code(result.code) for result in results_to_save}
            self._recompute_summaries(
                session=session,
                touched_codes=sorted(code for code in touched_codes if code),
                eval_window_days=int(eval_window_days),
                engine_version=str(engine_version),
            )

        newly_completed = tuple(
            row.analysis_history_id for row in results_to_save if row.eval_status == "completed"
        )[:_BACKTEST_OUTCOME_LIMIT]
        saved = self.repo.save_results_batch(results_to_save, replace_existing=force, after_save=update_summaries)

        has_matching_analysis = False
        aligned_existing_result_dates = 0
        has_analysis_date_filter = analysis_date_from is not None or analysis_date_to is not None
        if not force and has_analysis_date_filter:
            aligned_existing_result_dates = self.repo.align_existing_result_dates(
                code=query_code,
                min_age_days=min_age_days,
                eval_window_days=int(eval_window_days),
                engine_version=str(engine_version),
                analysis_date_from=analysis_date_from,
                analysis_date_to=analysis_date_to,
                include_recent_us=default_age,
                as_of=request_time,
            )
        if not force and processed == 0:
            has_matching_analysis = self._has_matching_analysis_for_run(
                code=query_code,
                min_age_days=min_age_days,
                include_recent_us=default_age,
                as_of=request_time,
                eval_window_days=int(eval_window_days),
                engine_version=str(engine_version),
                analysis_date_from=analysis_date_from,
                analysis_date_to=analysis_date_to,
            )

        diagnostics = self._build_run_diagnostics(
            code=diagnostic_code,
            eval_window_days=int(eval_window_days),
            min_age_days=min_age_days,
            include_recent_us=default_age,
            limit=limit_int,
            analysis_date_from=analysis_date_from,
            analysis_date_to=analysis_date_to,
            processed=processed,
            saved=saved,
            completed=completed,
            insufficient=insufficient,
            waiting_for_trading_days=waiting_for_trading_days,
            unusable_anchor_or_calendar=unusable_anchor_or_calendar,
            errors=errors,
            reason_counts=dict(reason_counts),
            has_matching_analysis=has_matching_analysis,
            aligned_existing_result_dates=aligned_existing_result_dates,
        )

        self._advance_completed_outcomes(
            code=query_code, as_of=request_time, min_age_days=min_age_days, include_recent_us=default_age,
            engine_version=str(engine_version), eval_window_days=eval_window_days, limit=min(limit_int, _BACKTEST_OUTCOME_LIMIT),
            analysis_date_from=analysis_date_from, analysis_date_to=analysis_date_to,
            newly_completed=newly_completed,
        )

        return {
            "processed": processed,
            "saved": saved,
            "completed": completed,
            "insufficient": insufficient,
            "waiting_for_trading_days": waiting_for_trading_days,
            "unusable_anchor_or_calendar": unusable_anchor_or_calendar,
            "errors": errors,
            "applied_eval_window_days": int(eval_window_days),
            "message": diagnostics.get("message"),
            "diagnostics": diagnostics,
        }

    def _advance_completed_outcomes(
        self, *, code: Optional[str], as_of: datetime, min_age_days: int, include_recent_us: bool,
        engine_version: str, eval_window_days: int, limit: int,
        analysis_date_from: Optional[date], analysis_date_to: Optional[date],
        newly_completed: tuple[int, ...],
    ) -> None:
        if limit <= 0:
            return
        try:
            scopes = self._completed_outcome_scopes(
                code=code, as_of=as_of, min_age_days=min_age_days, include_recent_us=include_recent_us,
                engine_version=engine_version, eval_window_days=eval_window_days,
                analysis_date_from=analysis_date_from, analysis_date_to=analysis_date_to,
                newly_completed=newly_completed,
            )
        except Exception:
            logger.warning("Could not select completed backtest reports for outcome evaluation", exc_info=True)
            return
        if not scopes:
            return

        # The main replay may have filled verified local history before committing.
        # Freeze its post-commit visibility separately from the request's report cutoff.
        windows = ClosedOutcomeWindows(self.stock_repo, as_of=datetime.now().astimezone())
        try:
            from src.services.decision_signal_outcome_service import DecisionSignalOutcomeService

            completed, skipped = DecisionSignalOutcomeService(db_manager=self.db).run_backtest_outcomes(
                scopes, windows, limit=limit,
            )
            logger.info("Backtest decision outcomes: reports=%s completed=%s skipped=%s", len(scopes), completed, skipped)
        except Exception:
            logger.warning("Decision outcome evaluation deferred after backtest", exc_info=True)
        try:
            from src.services.skill_opinion_outcome_service import SkillOpinionOutcomeService

            stats = SkillOpinionOutcomeService(db_manager=self.db).run_outcomes(
                backtest_scopes=scopes, backtest_windows=windows, limit=limit,
            )
            logger.info("Backtest skill outcomes: reports=%s created=%s updated=%s skipped=%s failed=%s",
                        len(scopes), stats["created"], stats["updated"], stats["skipped"], stats["failed"])
        except Exception:
            logger.warning("Skill outcome evaluation deferred after backtest", exc_info=True)

    def _completed_outcome_scopes(
        self, *, code: Optional[str], as_of: datetime, min_age_days: int, include_recent_us: bool,
        engine_version: str, eval_window_days: int, analysis_date_from: Optional[date], analysis_date_to: Optional[date],
        newly_completed: tuple[int, ...] = (),
    ) -> dict[int, BacktestOutcomeScope]:
        from src.services.decision_signal_outcome_service import has_pending_backtest_signal_outcomes
        from src.services.skill_opinion_outcome_service import has_pending_backtest_skill_outcomes

        cutoff = as_of - timedelta(days=min_age_days)
        requested = resolve_daily_stock_identity(code) if code else None
        if code and requested is None:
            return {}
        accept_recent_us = include_recent_us and (requested is None or requested.market == "us")
        conditions = [
            AnalysisHistory.created_at <= (as_of if accept_recent_us else cutoff),
            or_(AnalysisHistory.report_type.is_(None), AnalysisHistory.report_type != MARKET_REVIEW_REPORT_TYPE),
            BacktestResult.eval_status == "completed",
            BacktestResult.engine_version == engine_version,
            BacktestResult.eval_window_days == eval_window_days,
            or_(has_pending_backtest_signal_outcomes(), has_pending_backtest_skill_outcomes()),
        ]
        if requested is not None:
            conditions.extend(self.repo._build_code_conditions(AnalysisHistory.code, requested.normalized_code))
        if analysis_date_from is not None:
            conditions.append(BacktestResult.analysis_date >= analysis_date_from)
        if analysis_date_to is not None:
            conditions.append(BacktestResult.analysis_date <= analysis_date_to)
        priority = case((AnalysisHistory.id.in_(newly_completed), 0), else_=1)
        query = select(AnalysisHistory.id, AnalysisHistory.code, AnalysisHistory.created_at, AnalysisHistory.context_snapshot).join(
            BacktestResult, BacktestResult.analysis_history_id == AnalysisHistory.id,
        ).where(*conditions).order_by(priority, BacktestResult.analysis_date, AnalysisHistory.id).limit(_BACKTEST_OUTCOME_LIMIT)
        with self.db.get_session() as session:
            rows = session.execute(query).all()

        result = {}
        for row in rows:
            day = self._resolve_analysis_date(row)
            if (day is None or (analysis_date_from is not None and day < analysis_date_from)
                    or (analysis_date_to is not None and day > analysis_date_to)):
                continue
            scope = resolve_stock_daily_start(stock_code=row.code, context_snapshot=row.context_snapshot, analysis_date=day)
            identity, anchor = scope.identity, scope.expected_start_date
            if identity is None or anchor is None or (row.created_at > cutoff and identity.market != "us"):
                continue
            if requested is not None and (identity.market, identity.normalized_code) != (
                requested.market, requested.normalized_code,
            ):
                continue
            result[row.id] = BacktestOutcomeScope(identity, day, anchor)
        return result

    def _iter_run_candidates(
        self,
        *,
        code: Optional[str],
        min_age_days: int,
        include_recent_us: bool,
        as_of: datetime,
        limit: int,
        eval_window_days: int,
        engine_version: str,
        force: bool,
        analysis_date_from: Optional[date],
        analysis_date_to: Optional[date],
    ) -> Iterator[AnalysisHistory]:
        if limit <= 0:
            return

        requested_identity = resolve_daily_stock_identity(code) if code else None
        include_recent_us = include_recent_us and (not code or (
            requested_identity is not None and requested_identity.market == "us"
        ))
        cutoff = as_of - timedelta(days=min_age_days)
        offset = 0
        page_size = min(max(limit, 100), 500)

        while True:
            batch = self.repo.get_candidates(
                code=code,
                min_age_days=0 if include_recent_us else min_age_days,
                as_of=as_of,
                limit=page_size,
                offset=offset,
                eval_window_days=eval_window_days,
                engine_version=engine_version,
                force=force,
            )
            for analysis in batch:
                if include_recent_us and analysis.created_at > cutoff and not self.repo.is_us_report(analysis):
                    continue
                if analysis_date_from is not None or analysis_date_to is not None:
                    date_value = self._resolve_analysis_date(analysis)
                    if date_value is None:
                        continue
                    if analysis_date_from is not None and date_value < analysis_date_from:
                        continue
                    if analysis_date_to is not None and date_value > analysis_date_to:
                        continue
                yield analysis
            offset += len(batch)
            if len(batch) < page_size:
                break

    def _has_matching_analysis_for_run(
        self,
        *,
        code: Optional[str],
        min_age_days: int,
        include_recent_us: bool,
        as_of: datetime,
        eval_window_days: int,
        engine_version: str,
        analysis_date_from: Optional[date],
        analysis_date_to: Optional[date],
    ) -> bool:
        """Check if historical analysis rows match the same run filters, ignoring backtest history."""
        candidates = self._iter_run_candidates(
            code=code,
            min_age_days=min_age_days,
            include_recent_us=include_recent_us,
            as_of=as_of,
            limit=1,
            eval_window_days=eval_window_days,
            engine_version=engine_version,
            force=True,
            analysis_date_from=analysis_date_from,
            analysis_date_to=analysis_date_to,
        )
        return next(candidates, None) is not None

    @staticmethod
    def _normalize_code(code: Optional[str]) -> Optional[str]:
        if not code:
            return None

        identity = resolve_daily_stock_identity(str(code).strip())
        if identity is None:
            raise ValueError(f"非法股票代码格式: {code}")
        return identity.normalized_code

    @staticmethod
    def _normalize_summary_code(code: Optional[str]) -> Optional[str]:
        if not code:
            return None
        raw_code = str(code).strip()
        normalized = normalize_stock_code(raw_code)
        backtest_normalized = normalize_backtest_code(raw_code)
        if raw_code.upper().startswith("SS") and backtest_normalized and backtest_normalized != normalized:
            normalized = backtest_normalized
        return canonical_stock_code(normalized or raw_code)

    @staticmethod
    def _normalize_code_for_display(code: Optional[str]) -> Optional[str]:
        return BacktestService._normalize_code(code)

    @staticmethod
    def _validated_read_candidates(code: Optional[str], target: AnalysisTarget) -> tuple[str, ...]:
        """Format a frozen stock target, without index-based market discovery.

        CN's normal writer stores numeric summaries and may store numeric
        details. Admit only that target's writer key; repository checks its
        linked analysis ownership. Offshore suffixes are never stripped.
        """
        if (not isinstance(target, AnalysisTarget) or target.asset_type != "stock"
                or target.raw_input != code or not target.normalized_code):
            raise ValueError("Backtest read lost its validated stock target")
        base, exchange = target.normalized_code, target.exchange
        if exchange in {"SH", "SZ", "BJ", "HK"}:
            expected = f"{exchange.lower()}{base}"
        elif exchange in {"T", "KS", "KQ", "TW", "TWO"}:
            expected = base
        elif exchange == "US":
            expected = base.upper().removesuffix(".US")
        else:
            raise ValueError("Unsupported validated backtest exchange")
        canonical = target.canonical_id
        normalized, parsed_exchange = _normalize_code_and_exchange(canonical)
        if canonical != expected or normalized is None or (exchange != "US" and parsed_exchange != exchange):
            raise ValueError("Inconsistent validated backtest identity")
        candidates = [canonical, canonical.upper()]
        candidates.extend(_build_market_code_variants(canonical, normalized, exchange))
        writer_code = BacktestService._normalize_summary_code(canonical)
        if exchange in {"SH", "SZ", "BJ"} and writer_code == normalized:
            candidates.append(writer_code)
        return tuple(dict.fromkeys(value for value in candidates
                                   if not value.isdigit() or value == writer_code and exchange in {"SH", "SZ", "BJ"}))

    @staticmethod
    def _read_identity(code, analysis_target, *, analysis_date_from, analysis_date_to, analysis_phase):
        if analysis_target is None:
            return BacktestService._normalize_code(code), {}
        # This internal seam is for the tool's cached summary and paginated read,
        # not dynamic date/phase aggregation. Never silently drop its constraint.
        if analysis_date_from is not None or analysis_date_to is not None or analysis_phase is not None:
            raise ValueError("Validated backtest tool reads do not support dynamic filters")
        candidates = BacktestService._validated_read_candidates(code, analysis_target)
        return code, {"code_candidates": candidates}

    @staticmethod
    def _build_run_diagnostics(
        *,
        code: Optional[str],
        eval_window_days: int,
        min_age_days: int,
        include_recent_us: bool,
        limit: int,
        analysis_date_from: Optional[date],
        analysis_date_to: Optional[date],
        processed: int,
        saved: int,
        completed: int,
        insufficient: int,
        waiting_for_trading_days: int,
        unusable_anchor_or_calendar: int,
        errors: int,
        reason_counts: Dict[str, int],
        has_matching_analysis: bool = False,
        aligned_existing_result_dates: int = 0,
    ) -> Dict[str, Any]:
        diagnostics: Dict[str, Any] = {
            "code": code,
            "eval_window_days": eval_window_days,
            "min_age_days": min_age_days,
            "min_age_days_applies_to": "non_us" if include_recent_us else "all_markets",
            "limit": limit,
            "analysis_date_from": analysis_date_from.isoformat() if analysis_date_from else None,
            "analysis_date_to": analysis_date_to.isoformat() if analysis_date_to else None,
            "reason_counts": reason_counts,
        }
        if aligned_existing_result_dates:
            diagnostics["aligned_existing_result_dates"] = aligned_existing_result_dates

        message: Optional[str] = None
        if processed == 0:
            if has_matching_analysis:
                diagnostics["empty_reason"] = "no_new_results"
                message = "历史分析记录已存在，当前筛选条件下没有新的回测任务可执行。"
            else:
                diagnostics["empty_reason"] = "no_matching_analysis"
                message = "未找到符合条件的历史分析记录，请检查股票代码、分析日期范围、最小天龄或是否已生成历史分析。"
        elif completed == 0 and errors > 0:
            diagnostics["empty_reason"] = "evaluation_error"
            message = "已找到历史分析记录，但回测计算失败，请查看后端日志或放宽筛选条件。"
        elif completed == 0 and insufficient > 0:
            diagnostics["empty_reason"] = "insufficient_daily_data"
            message = "已找到历史分析记录，但可用日线行情不足，无法完成回测。"
        elif completed == 0 and unusable_anchor_or_calendar > 0:
            diagnostics["empty_reason"] = "unusable_anchor_or_calendar"
            message = "已找到历史分析记录，但无法确认部分报告的起始交易日或交易日历。"
        elif completed == 0 and waiting_for_trading_days > 0:
            diagnostics["empty_reason"] = "waiting_for_trading_days"
            message = "评估窗口尚未收盘。等到所需交易日结束后，再运行回测。"
        elif saved == 0 and completed == 0:
            diagnostics["empty_reason"] = "no_new_results"
            message = "没有写入新的回测结果；如需覆盖已有结果，请启用强制重跑。"

        if message:
            diagnostics["message"] = message
        return diagnostics

    def get_recent_evaluations(
        self,
        *,
        code: Optional[str],
        eval_window_days: Optional[int] = None,
        limit: int = 50,
        page: int = 1,
        analysis_date_from: Optional[date] = None,
        analysis_date_to: Optional[date] = None,
        analysis_phase: Optional[str] = None,
        analysis_target: Optional[AnalysisTarget] = None,
        engine_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        config = get_config()
        engine_version = _selected_version(config, engine_version)
        code, identity_kwargs = self._read_identity(
            code, analysis_target, analysis_date_from=analysis_date_from,
            analysis_date_to=analysis_date_to, analysis_phase=analysis_phase,
        )

        phase_bucket = self._normalize_phase_filter(analysis_phase)
        if eval_window_days is None and (analysis_date_from is not None or analysis_date_to is not None or phase_bucket is not None):
            eval_window_days = self._infer_eval_window_for_query(
                code=code,
                engine_version=engine_version,
                analysis_date_from=analysis_date_from,
                analysis_date_to=analysis_date_to,
                phase_bucket=phase_bucket,
                phase_limit_message=_PHASE_RESULTS_LIMIT_MESSAGE,
            )
            if phase_bucket is not None and eval_window_days is None:
                return {"total": 0, "page": page, "limit": limit, "items": []}
        if phase_bucket is not None:
            return self._get_recent_evaluations_by_phase(
                code=code,
                eval_window_days=eval_window_days,
                engine_version=engine_version,
                limit=limit,
                page=page,
                analysis_date_from=analysis_date_from,
                analysis_date_to=analysis_date_to,
                phase_bucket=phase_bucket,
            )

        offset = max(page - 1, 0) * limit
        rows, total = self.repo.get_results_paginated(
            code=code,
            eval_window_days=eval_window_days,
            engine_version=engine_version,
            analysis_date_from=analysis_date_from,
            analysis_date_to=analysis_date_to,
            days=None,
            offset=offset,
            limit=limit,
            **identity_kwargs,
        )
        items = []
        for result, stock_name, trend_prediction, _created_at, context_snapshot, raw_result, report_type, analysis_sentiment_score in rows:
            summary = extract_market_phase_summary(context_snapshot)
            items.append(
                self._result_to_dict(
                    result,
                    stock_name,
                    trend_prediction,
                    market_phase_summary=summary,
                    market_phase=self._phase_bucket_from_summary(summary),
                    raw_result=raw_result,
                    report_type=report_type,
                    analysis_sentiment_score=analysis_sentiment_score,
                )
            )
        return {"total": total, "page": page, "limit": limit, "items": items}

    def get_summary(
        self,
        *,
        scope: str,
        code: Optional[str],
        eval_window_days: Optional[int] = None,
        analysis_date_from: Optional[date] = None,
        analysis_date_to: Optional[date] = None,
        analysis_phase: Optional[str] = None,
        analysis_target: Optional[AnalysisTarget] = None,
        engine_version: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        config = get_config()
        engine_version = _selected_version(config, engine_version)
        if analysis_target is not None and scope != "stock":
            raise ValueError("Validated backtest identity requires stock scope")
        code, identity_kwargs = self._read_identity(
            code, analysis_target, analysis_date_from=analysis_date_from,
            analysis_date_to=analysis_date_to, analysis_phase=analysis_phase,
        )
        lookup_code = OVERALL_SENTINEL_CODE if scope == "overall" else code

        phase_bucket = self._normalize_phase_filter(analysis_phase)
        if analysis_date_from is not None or analysis_date_to is not None or phase_bucket is not None:
            if eval_window_days is None:
                eval_window_days = self._infer_eval_window_for_query(
                    code=code,
                    engine_version=engine_version,
                    analysis_date_from=analysis_date_from,
                    analysis_date_to=analysis_date_to,
                    phase_bucket=phase_bucket,
                    phase_limit_message=_PHASE_SUMMARY_LIMIT_MESSAGE,
                )
                if phase_bucket is not None and eval_window_days is None:
                    return self._build_dynamic_summary(
                        rows=[], scope=scope, code=lookup_code, eval_window_days=None,
                        engine_version=engine_version, **self._phase_counts_from_contexts([]),
                    )
            ew = int(eval_window_days) if eval_window_days is not None else None
            count = self.repo.count_results(
                code=code,
                eval_window_days=ew,
                engine_version=engine_version,
                analysis_date_from=analysis_date_from,
                analysis_date_to=analysis_date_to,
            )
            if count > self.MAX_DYNAMIC_SUMMARY_ROWS:
                if phase_bucket is not None:
                    raise ValueError(_PHASE_SUMMARY_LIMIT_MESSAGE)
                raise ValueError("Date-filtered summary matches too many rows; narrow the analysis date range or stock code.")
            if phase_bucket is not None:
                rows_with_context = self.repo.list_results_with_context(
                    code=code,
                    eval_window_days=ew,
                    engine_version=engine_version,
                    analysis_date_from=analysis_date_from,
                    analysis_date_to=analysis_date_to,
                    limit=self.MAX_DYNAMIC_SUMMARY_ROWS + 1,
                )
                if len(rows_with_context) > self.MAX_DYNAMIC_SUMMARY_ROWS:
                    raise ValueError(_PHASE_SUMMARY_LIMIT_MESSAGE)
                filtered_pairs = [
                    (row, snapshot)
                    for row, snapshot in rows_with_context
                    if self._phase_bucket_from_snapshot(snapshot) == phase_bucket
                ]
                phase_counts = self._phase_counts_from_contexts([snapshot for _, snapshot in filtered_pairs])
                filtered_rows = [row for row, _ in filtered_pairs]
                return self._build_dynamic_summary(
                    rows=filtered_rows,
                    scope=scope,
                    code=lookup_code,
                    eval_window_days=int(eval_window_days) if eval_window_days is not None else None,
                    engine_version=engine_version,
                    max_rows=self.MAX_DYNAMIC_SUMMARY_ROWS,
                    phase_breakdown=phase_counts["phase_breakdown"],
                    raw_phase_counts=phase_counts["raw_phase_counts"],
                )
            rows = self.repo.list_results(
                code=code,
                eval_window_days=ew,
                engine_version=engine_version,
                analysis_date_from=analysis_date_from,
                analysis_date_to=analysis_date_to,
            )
            return self._build_dynamic_summary(
                rows=rows,
                scope=scope,
                code=lookup_code,
                eval_window_days=int(eval_window_days) if eval_window_days is not None else None,
                engine_version=engine_version,
                max_rows=self.MAX_DYNAMIC_SUMMARY_ROWS,
            )

        summary = self.repo.get_summary(
            scope=scope,
            code=lookup_code,
            eval_window_days=eval_window_days,
            engine_version=engine_version,
            **identity_kwargs,
        )
        if summary is None:
            return None
        result = self._summary_to_dict(summary)
        diagnostics = result["diagnostics"]
        if "sample_risk" not in diagnostics:
            rows = self.repo.list_results(
                code=code if scope == "stock" else None, eval_window_days=summary.eval_window_days,
                engine_version=summary.engine_version, **identity_kwargs,
            )
            if rows:
                return self._build_dynamic_summary(
                    rows=rows, scope=scope, code=lookup_code,
                    eval_window_days=summary.eval_window_days, engine_version=summary.engine_version,
                )
            diagnostics["sample_risk"] = summarize_sample_risk([])
            diagnostics["active_long_cohort"] = BacktestEngine.compute_active_long_cohort([])
        elif "active_long_cohort" not in diagnostics:
            # Older cached summaries already contain per-report risk. Keep their metrics
            # intact while deriving the new comparison from the same saved engine/window.
            rows = self.repo.list_results(
                code=code if scope == "stock" else None, eval_window_days=summary.eval_window_days,
                engine_version=summary.engine_version, limit=self.MAX_DYNAMIC_SUMMARY_ROWS + 1, **identity_kwargs,
            )
            diagnostics["active_long_cohort"] = (
                BacktestEngine.compute_active_long_cohort(rows)
                if len(rows) <= self.MAX_DYNAMIC_SUMMARY_ROWS
                else {"status": "unavailable", "reason": "narrower_range_required"}
            )
        return result

    def get_global_summary(self, *, eval_window_days: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Return overall backtest metrics normalized for Agent memory consumers."""
        return self._normalize_learning_summary(
            self.get_summary(scope="overall", code=None, eval_window_days=eval_window_days)
        )

    def get_stock_summary(self, code: str, *, eval_window_days: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Return per-stock backtest metrics normalized for Agent memory consumers."""
        return self._normalize_learning_summary(
            self.get_summary(scope="stock", code=code, eval_window_days=eval_window_days)
        )

    def get_skill_summary(self, skill_id: str, *, eval_window_days: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Return skill-like summary metrics for Agent memory consumers.

        The current backtest storage layer only persists overall / per-stock rollups.
        Re-using the overall rollup here would fabricate skill-specific performance
        and mislead auto-weighting. Until real skill-tagged summaries exist, return
        ``None`` so downstream callers fall back to neutral weighting.
        """
        return None

    def get_strategy_summary(self, strategy_id: str, *, eval_window_days: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Compatibility wrapper for legacy strategy-based callers."""
        summary = self.get_skill_summary(strategy_id, eval_window_days=eval_window_days)
        if summary is None:
            return None
        normalized = dict(summary)
        normalized["strategy_id"] = strategy_id
        return normalized

    def _infer_eval_window_for_query(
        self,
        *,
        code: Optional[str],
        engine_version: str,
        analysis_date_from: Optional[date],
        analysis_date_to: Optional[date],
        phase_bucket: Optional[str] = None,
        phase_limit_message: str = _PHASE_SUMMARY_LIMIT_MESSAGE,
    ) -> Optional[int]:
        if phase_bucket is not None:
            candidates = self.repo.iter_eval_window_contexts(
                code=code,
                engine_version=engine_version,
                analysis_date_from=analysis_date_from,
                analysis_date_to=analysis_date_to,
                limit=self.MAX_DYNAMIC_SUMMARY_ROWS + 1,
            )
            with closing(candidates):
                for index, (window, snapshot) in enumerate(candidates, start=1):
                    if index > self.MAX_DYNAMIC_SUMMARY_ROWS:
                        raise ValueError(phase_limit_message)
                    if self._phase_bucket_from_snapshot(snapshot) == phase_bucket:
                        return window
            return None

        windows = self.repo.get_distinct_eval_windows(
            code=code,
            engine_version=engine_version,
            analysis_date_from=analysis_date_from,
            analysis_date_to=analysis_date_to,
        )
        return windows[0] if windows else None

    def _get_recent_evaluations_by_phase(
        self,
        *,
        code: Optional[str],
        eval_window_days: Optional[int],
        engine_version: str,
        limit: int,
        page: int,
        analysis_date_from: Optional[date],
        analysis_date_to: Optional[date],
        phase_bucket: str,
    ) -> Dict[str, Any]:
        page_offset = max(page - 1, 0) * limit
        batch_size = max(100, min(500, limit * 4))
        sql_offset = 0
        scanned = 0
        matched_total = 0
        page_rows: List[
            Tuple[
                BacktestResult,
                Optional[str],
                Optional[str],
                Optional[Dict[str, Any]],
                str,
                Optional[str],
                Optional[str],
                Optional[int],
            ]
        ] = []

        while True:
            remaining_probe_rows = self.MAX_DYNAMIC_SUMMARY_ROWS + 1 - scanned
            if remaining_probe_rows <= 0:
                raise ValueError(_PHASE_RESULTS_LIMIT_MESSAGE)
            batch_limit = min(batch_size, remaining_probe_rows)
            batch = self.repo.get_results_with_context_batch(
                code=code,
                eval_window_days=eval_window_days,
                engine_version=engine_version,
                analysis_date_from=analysis_date_from,
                analysis_date_to=analysis_date_to,
                days=None,
                offset=sql_offset,
                limit=batch_limit,
            )
            if not batch:
                break
            scanned += len(batch)
            if scanned > self.MAX_DYNAMIC_SUMMARY_ROWS:
                raise ValueError(_PHASE_RESULTS_LIMIT_MESSAGE)
            sql_offset += len(batch)
            for (
                result,
                stock_name,
                trend_prediction,
                _created_at,
                context_snapshot,
                raw_result,
                report_type,
                analysis_sentiment_score,
            ) in batch:
                summary = extract_market_phase_summary(context_snapshot)
                bucket = self._phase_bucket_from_summary(summary)
                if bucket != phase_bucket:
                    continue
                if matched_total >= page_offset and len(page_rows) < limit:
                    page_rows.append((result, stock_name, trend_prediction, summary, bucket, raw_result, report_type, analysis_sentiment_score))
                matched_total += 1
            if len(batch) < batch_limit:
                break

        items = [
            self._result_to_dict(
                result,
                stock_name,
                trend_prediction,
                market_phase_summary=summary,
                market_phase=bucket,
                raw_result=raw_result,
                report_type=report_type,
                analysis_sentiment_score=analysis_sentiment_score,
            )
            for result, stock_name, trend_prediction, summary, bucket, raw_result, report_type, analysis_sentiment_score in page_rows
        ]
        return {"total": matched_total, "page": page, "limit": limit, "items": items}

    @staticmethod
    def _normalize_phase_filter(value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        text = str(value or "").strip().lower()
        if not text or text == "all":
            return None
        allowed = {"premarket", "intraday", "postmarket", "unknown"}
        if text not in allowed:
            raise ValueError("analysis_phase must be one of premarket, intraday, postmarket, unknown")
        return text

    @staticmethod
    def _phase_bucket_from_summary(summary: Optional[Dict[str, Any]]) -> str:
        if not isinstance(summary, dict):
            return "unknown"
        return normalize_analysis_phase_bucket(summary.get("phase"))

    @classmethod
    def _phase_bucket_from_snapshot(cls, context_snapshot: Optional[str]) -> str:
        return cls._phase_bucket_from_summary(extract_market_phase_summary(context_snapshot))

    @classmethod
    def _phase_counts_from_contexts(cls, snapshots: List[Optional[str]]) -> Dict[str, Dict[str, int]]:
        phase_breakdown = {"premarket": 0, "intraday": 0, "postmarket": 0, "unknown": 0}
        raw_phase_counts: Dict[str, int] = {}
        for snapshot in snapshots:
            summary = extract_market_phase_summary(snapshot)
            raw_phase = str(summary.get("phase")) if isinstance(summary, dict) and summary.get("phase") else "unknown"
            raw_phase_counts[raw_phase] = raw_phase_counts.get(raw_phase, 0) + 1
            bucket = cls._phase_bucket_from_summary(summary)
            phase_breakdown[bucket] = phase_breakdown.get(bucket, 0) + 1
        return {"phase_breakdown": phase_breakdown, "raw_phase_counts": raw_phase_counts}

    def _resolve_analysis_date(self, analysis) -> Optional[date]:
        parsed = self.repo.parse_analysis_date_from_snapshot(analysis.context_snapshot)
        if parsed:
            return parsed
        if getattr(analysis, "created_at", None):
            return analysis.created_at.date()
        logger.warning(f"无法确定分析日期，跳过记录: {analysis.code}#{getattr(analysis, 'id', '?')}")
        return None

    @staticmethod
    def _us_target_basis_verified(analysis, start_bar) -> bool:
        """Apply nominal plan prices only when their saved closing anchor still matches."""
        context = parse_json_field(analysis.context_snapshot)
        if not isinstance(context, dict):
            return False
        phase = extract_market_phase_summary(context) or {}
        day = start_bar.date.isoformat()
        if (
            phase.get("market") != "us" or phase.get("phase") != "postmarket"
            or phase.get("effective_daily_bar_date") != day
        ):
            return False
        try:
            observed = datetime.fromisoformat(phase["market_local_time"])
        except (TypeError, ValueError, KeyError):
            return False
        session_close = get_trading_session_close("us", start_bar.date)
        if (
            observed.utcoffset() is None or session_close is None or observed < session_close
            or get_market_now("us", current_time=observed).date() != start_bar.date
        ):
            return False

        enhanced = context.get("enhanced_context")
        today = enhanced.get("today") if isinstance(enhanced, dict) else None
        if isinstance(today, dict) and today:
            if (today.get("date"), today.get("data_source")) != (day, start_bar.data_source):
                return False
            original_close = today.get("close")
        else:
            frozen = context.get("technical_chart_snapshot")
            if not isinstance(frozen, dict) or (
                frozen.get("stock_code"), frozen.get("market"), frozen.get("as_of_session"),
                frozen.get("source"), frozen.get("price_basis"),
            ) != (analysis.code, "us", day, start_bar.data_source, "provider_adjusted"):
                return False
            raw_bars = frozen.get("bars")
            if not isinstance(raw_bars, list):
                return False
            closes = [bar[4] for bar in raw_bars if isinstance(bar, list) and len(bar) >= 5 and bar[0] == day]
            if len(closes) != 1:
                return False
            original_close = closes[0]
        if not isinstance(original_close, (float, int)) or isinstance(original_close, bool):
            return False
        try:
            return isclose(original_close, start_bar.close, rel_tol=1e-6)
        except (OverflowError, TypeError):
            return False

    def _try_fill_daily_data(self, *, code: str, analysis_date: date, eval_window_days: int) -> None:
        refill_code = str(code or "").strip()
        if not refill_code:
            return

        try:
            from data_provider.base import DataFetcherManager

            # fetch a window that covers start + forward bars
            end_date = analysis_date + timedelta(days=max(eval_window_days * 2, 30))
            manager = DataFetcherManager()
            df, source = manager.get_daily_data(
                stock_code=refill_code,
                start_date=analysis_date.strftime("%Y-%m-%d"),
                end_date=end_date.strftime("%Y-%m-%d"),
                days=eval_window_days * 2,
            )
            if df is None or df.empty:
                return
            self.db.save_daily_data(df, code=refill_code, data_source=source)
        except Exception as exc:
            logger.warning(f"补全日线数据失败({refill_code}): {exc}")

    def _recompute_summaries(
        self, *, session: Session, touched_codes: List[str], eval_window_days: int, engine_version: str,
    ) -> None:
        overall_rows = session.execute(
            select(BacktestResult).where(
                and_(
                    BacktestResult.eval_window_days == eval_window_days,
                    BacktestResult.engine_version == engine_version,
                )
            )
        ).scalars().all()
        overall_data = BacktestEngine.compute_summary(
            results=overall_rows,
            scope="overall",
            code=OVERALL_SENTINEL_CODE,
            eval_window_days=eval_window_days,
            engine_version=engine_version,
        )
        self.repo.upsert_summary(self._build_summary_model(overall_data), session=session)

        for code in touched_codes:
            code_conditions = BacktestRepository._build_code_conditions(BacktestResult.code, code)
            rows = session.execute(
                select(BacktestResult).where(
                    and_(
                        *code_conditions,
                        BacktestResult.eval_window_days == eval_window_days,
                        BacktestResult.engine_version == engine_version,
                    )
                )
            ).scalars().all()
            data = BacktestEngine.compute_summary(
                results=rows,
                scope="stock",
                code=code,
                eval_window_days=eval_window_days,
                engine_version=engine_version,
            )
            self.repo.upsert_summary(self._build_summary_model(data), session=session)

    @staticmethod
    def _build_summary_model(summary_data: Dict[str, Any]) -> BacktestSummary:
        return BacktestSummary(
            scope=summary_data.get("scope"),
            code=summary_data.get("code"),
            eval_window_days=summary_data.get("eval_window_days"),
            engine_version=summary_data.get("engine_version"),
            computed_at=datetime.now(),
            total_evaluations=summary_data.get("total_evaluations") or 0,
            completed_count=summary_data.get("completed_count") or 0,
            insufficient_count=summary_data.get("insufficient_count") or 0,
            long_count=summary_data.get("long_count") or 0,
            cash_count=summary_data.get("cash_count") or 0,
            win_count=summary_data.get("win_count") or 0,
            loss_count=summary_data.get("loss_count") or 0,
            neutral_count=summary_data.get("neutral_count") or 0,
            direction_accuracy_pct=summary_data.get("direction_accuracy_pct"),
            win_rate_pct=summary_data.get("win_rate_pct"),
            neutral_rate_pct=summary_data.get("neutral_rate_pct"),
            avg_stock_return_pct=summary_data.get("avg_stock_return_pct"),
            avg_simulated_return_pct=summary_data.get("avg_simulated_return_pct"),
            stop_loss_trigger_rate=summary_data.get("stop_loss_trigger_rate"),
            take_profit_trigger_rate=summary_data.get("take_profit_trigger_rate"),
            ambiguous_rate=summary_data.get("ambiguous_rate"),
            avg_days_to_first_hit=summary_data.get("avg_days_to_first_hit"),
            advice_breakdown_json=DatabaseManager._safe_json_dumps(summary_data.get("advice_breakdown") or {}),
            diagnostics_json=DatabaseManager._safe_json_dumps(summary_data.get("diagnostics") or {}),
        )

    @staticmethod
    def _result_to_dict(
        row: BacktestResult,
        stock_name: Optional[str] = None,
        trend_prediction: Optional[str] = None,
        market_phase_summary: Optional[Dict[str, Any]] = None,
        market_phase: Optional[str] = None,
        raw_result: Optional[Any] = None,
        report_type: Optional[str] = None,
        analysis_sentiment_score: Optional[int] = None,
    ) -> Dict[str, Any]:
        parsed_raw_result = parse_json_field(raw_result)
        raw = parsed_raw_result if isinstance(parsed_raw_result, dict) else {}
        action_fields = build_action_fields(
            operation_advice=raw.get("operation_advice") or row.operation_advice,
            explicit_action=raw.get("action"),
            report_type=report_type or ("market_review" if row.code == "market_review" else None),
            report_language=raw.get("report_language"),
            sentiment_score=(
                raw.get("sentiment_score")
                if raw.get("sentiment_score") is not None
                else analysis_sentiment_score
            ),
            guardrail_reason=raw.get("guardrail_reason") or raw.get("downgrade_reason"),
            align_with_score=True,
            decision_action_source=raw.get("decision_action_source"),
        )
        invalid_return = row.eval_status == "completed" and not BacktestEngine.has_completed_price_result(row)
        invalid_targets = BacktestEngine.has_invalid_saved_target_prices(row)
        unreliable_simulation = invalid_return or invalid_targets
        stock_return = BacktestEngine._finite_optional_float(row.stock_return_pct)
        price = BacktestEngine._positive_price
        return normalize_non_finite_json_values({
            "analysis_history_id": row.analysis_history_id,
            "code": row.code,
            "stock_name": stock_name,
            "analysis_date": row.analysis_date.isoformat() if row.analysis_date else None,
            "eval_window_days": row.eval_window_days,
            "engine_version": row.engine_version,
            "eval_status": "error" if invalid_return else row.eval_status,
            "evaluated_at": row.evaluated_at.isoformat() if row.evaluated_at else None,
            "operation_advice": row.operation_advice,
            "action": action_fields["action"],
            "action_label": action_fields["action_label"],
            "trend_prediction": trend_prediction,
            "market_phase": market_phase,
            "market_phase_summary": market_phase_summary,
            "position_recommendation": row.position_recommendation,
            "start_price": price(row.start_price),
            "end_close": price(row.end_close),
            "max_high": price(row.max_high),
            "min_low": price(row.min_low),
            "stock_return_pct": stock_return,
            "actual_return_pct": stock_return,
            "actual_movement": BacktestService._actual_movement_from_return(stock_return),
            "direction_expected": row.direction_expected,
            "direction_correct": None if invalid_return else row.direction_correct,
            "outcome": None if invalid_return else row.outcome,
            "stop_loss": price(row.stop_loss),
            "take_profit": price(row.take_profit),
            "hit_stop_loss": None if unreliable_simulation else row.hit_stop_loss,
            "hit_take_profit": None if unreliable_simulation else row.hit_take_profit,
            "first_hit": None if unreliable_simulation else row.first_hit,
            "first_hit_date": row.first_hit_date.isoformat() if row.first_hit_date and not unreliable_simulation else None,
            "first_hit_trading_days": None if unreliable_simulation else row.first_hit_trading_days,
            "simulated_entry_price": None if unreliable_simulation else price(row.simulated_entry_price),
            "simulated_exit_price": None if unreliable_simulation else price(row.simulated_exit_price),
            "simulated_exit_reason": "unverified_target_price_data" if unreliable_simulation else row.simulated_exit_reason,
            "simulated_return_pct": None if unreliable_simulation else BacktestEngine._finite_optional_float(row.simulated_return_pct),
        })

    @staticmethod
    def _summary_to_dict(row: BacktestSummary) -> Dict[str, Any]:
        advice = parse_json_field(row.advice_breakdown_json)
        diagnostics = parse_json_field(row.diagnostics_json)
        return normalize_non_finite_json_values({
            "scope": row.scope,
            "code": None if row.code == OVERALL_SENTINEL_CODE else row.code,
            "eval_window_days": row.eval_window_days,
            "engine_version": row.engine_version,
            "computed_at": row.computed_at.isoformat() if row.computed_at else None,
            "total_evaluations": row.total_evaluations,
            "completed_count": row.completed_count,
            "insufficient_count": row.insufficient_count,
            "long_count": row.long_count,
            "cash_count": row.cash_count,
            "win_count": row.win_count,
            "loss_count": row.loss_count,
            "neutral_count": row.neutral_count,
            "direction_accuracy_pct": row.direction_accuracy_pct,
            "win_rate_pct": row.win_rate_pct,
            "neutral_rate_pct": row.neutral_rate_pct,
            "avg_stock_return_pct": row.avg_stock_return_pct,
            "avg_simulated_return_pct": row.avg_simulated_return_pct,
            "stop_loss_trigger_rate": row.stop_loss_trigger_rate,
            "take_profit_trigger_rate": row.take_profit_trigger_rate,
            "ambiguous_rate": row.ambiguous_rate,
            "avg_days_to_first_hit": row.avg_days_to_first_hit,
            "advice_breakdown": advice if isinstance(advice, dict) else {},
            "diagnostics": diagnostics if isinstance(diagnostics, dict) else {},
        })

    @staticmethod
    def _normalize_learning_summary(summary: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Normalize summary metrics to the ratio-based shape expected by Agent memory."""
        if summary is None:
            return None

        normalized = dict(summary)
        normalized["win_rate"] = BacktestService._pct_to_ratio(summary.get("win_rate_pct"), default=0.5)
        normalized["direction_accuracy"] = BacktestService._pct_to_ratio(
            summary.get("direction_accuracy_pct"),
            default=0.5,
        )

        avg_return_pct = summary.get("avg_simulated_return_pct")
        if avg_return_pct is None:
            avg_return_pct = summary.get("avg_stock_return_pct")
        normalized["avg_return"] = BacktestService._pct_to_ratio(avg_return_pct, default=0.0)
        return normalized

    @staticmethod
    def _pct_to_ratio(value: Optional[float], default: float = 0.0) -> float:
        number = BacktestEngine._finite_optional_float(value)
        return number / 100.0 if number is not None else default

    @staticmethod
    def _actual_movement_from_return(value: Optional[float]) -> Optional[str]:
        actual_return = BacktestEngine._finite_optional_float(value)
        if actual_return is None:
            return None
        if actual_return > 0:
            return "up"
        if actual_return < 0:
            return "down"
        return "flat"

    @staticmethod
    def _build_dynamic_summary(
        *,
        rows: List[BacktestResult],
        scope: str,
        code: Optional[str],
        eval_window_days: Optional[int],
        engine_version: str,
        max_rows: Optional[int] = None,
        phase_breakdown: Optional[Dict[str, int]] = None,
        raw_phase_counts: Optional[Dict[str, int]] = None,
    ) -> Dict[str, Any]:
        filtered_rows = [row for row in rows if getattr(row, "engine_version", None) == engine_version]
        if eval_window_days is not None:
            summary_window_days = int(eval_window_days)
        else:
            window_values = sorted({
                int(row.eval_window_days)
                for row in filtered_rows
                if getattr(row, "eval_window_days", None) is not None
            })
            if len(window_values) > 1:
                logger.warning(
                    "Multiple eval_window_days values found for dynamic summary; using %s for engine_version=%s, scope=%s, code=%s",
                    window_values[0],
                    engine_version,
                    scope,
                    code,
                )
            if window_values:
                summary_window_days = window_values[0]
            else:
                summary_window_days = int(getattr(get_config(), "backtest_eval_window_days", 10))

        filtered_rows = [
            row for row in filtered_rows if getattr(row, "eval_window_days", None) == summary_window_days
        ]

        if max_rows is not None and len(filtered_rows) > max_rows:
            raise ValueError(
                "Date-filtered summary matches too many rows; narrow the analysis date range or stock code."
            )

        summary = BacktestEngine.compute_summary(
            results=filtered_rows,
            scope=scope,
            code=code,
            eval_window_days=summary_window_days,
            engine_version=engine_version,
        )
        diagnostics = summary.get("diagnostics")
        if not isinstance(diagnostics, dict):
            diagnostics = {}
        if phase_breakdown is not None:
            diagnostics["phase_breakdown"] = phase_breakdown
        if raw_phase_counts is not None:
            diagnostics["raw_phase_counts"] = raw_phase_counts
        summary["diagnostics"] = diagnostics
        summary["code"] = None if summary.get("code") == OVERALL_SENTINEL_CODE else summary.get("code")
        summary["computed_at"] = datetime.now().isoformat()
        return summary
