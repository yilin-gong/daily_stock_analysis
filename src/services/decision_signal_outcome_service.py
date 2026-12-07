# -*- coding: utf-8 -*-
"""DecisionSignal feedback, forward outcome, and stats service."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import json
import logging
import math
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import case, func, or_, select

from src.core.backtest_engine import BacktestEngine, EvaluationConfig
from src.core.trading_calendar import get_trading_dates
from src.repositories.decision_signal_outcome_repo import (
    DecisionSignalOutcomeRepository,
    OutcomeStatsRow,
)
from src.repositories.decision_signal_repo import DecisionSignalRepository
from src.repositories.stock_repo import StockRepository
from src.schemas.decision_profile import VALID_DECISION_PROFILES
from src.services.backtest_outcome_scope import BacktestOutcomeScope, ClosedOutcomeWindows
from src.services.decision_signal_data_quality import normalize_decision_signal_data_quality
from src.services.decision_signal_service import (
    HORIZONS,
    SIGNAL_STATUSES,
    SOURCE_TYPES,
    DecisionSignalNotFoundError,
    DecisionSignalService,
)
from src.services.decision_signal_us_prices import UsSignalOutcomePrices
from src.services.stock_code_utils import normalize_code
from src.services.stock_daily_window_resolver import StockDailyWindow, us_daily_price_window_reason
from src.storage import (
    AnalysisHistory,
    DatabaseManager,
    DecisionSignalFeedbackRecord,
    DecisionSignalOutcomeRecord,
    DecisionSignalRecord,
)
from src.utils.sanitize import sanitize_decision_signal_text


logger = logging.getLogger(__name__)

DECISION_SIGNAL_OUTCOME_ENGINE_VERSION = "decision-signal-v3"
SUPPORTED_OUTCOME_HORIZONS = {
    "1d": 1,
    "3d": 3,
    "5d": 5,
    "10d": 10,
}
DEFAULT_STATS_STATUSES = ("active", "expired", "invalidated", "closed")
OUTCOME_VALUES = frozenset({"hit", "miss", "neutral"})
EVAL_STATUSES = frozenset({"completed", "unable"})
FEEDBACK_VALUES = frozenset({"useful", "not_useful"})
FEEDBACK_SOURCES = frozenset({"web", "api"})
HOLDING_STATES = frozenset({"holding", "empty", "unknown"})
RETRYABLE_UNABLE_REASONS = frozenset({
    "missing_anchor_price",
    "invalid_anchor_price",
    "insufficient_forward_bars",
    "missing_end_close",
    "invalid_end_close",
    "invalid_price_window",
    "inconsistent_price_basis",
    "incomplete_daily_bar",
    "trading_calendar_unavailable",
    "window_not_due",
})
BATCH_CANDIDATE_SCAN_PAGE_SIZE = 500
MIN_PROFILE_CALIBRATION_SAMPLE_SIZE = 30
MIN_REVIEW_SAMPLE_SIZE = 10
REVIEW_UPGRADE_HIT_RATE_PCT = 60.0
REVIEW_DOWNGRADE_HIT_RATE_PCT = 40.0
REVIEW_MAX_UNABLE_RATE_PCT = 50.0
REVIEW_WEAK_DATA_QUALITY_LEVELS = frozenset({"low", "poor"})
REVIEW_COMMON_MISS_REASONS_LIMIT = 3
REVIEW_REASON_LABEL_PATTERN = re.compile(r"[a-z0-9][a-z0-9_\-]{0,31}")
REVIEW_OTHER_REASON_LABEL = "other"
PROFILE_SOURCES = frozenset({
    "auto_default",
    "backfill_defaulted",
    "legacy_unknown",
    "user_selected",
})
PROFILE_CALIBRATION_BREAKDOWN_DIMENSIONS = (
    ("decision_profile", ("decision_profile",)),
    ("decision_profile_action", ("decision_profile", "action")),
    ("decision_profile_horizon", ("decision_profile", "horizon")),
    ("decision_profile_market_phase", ("decision_profile", "market_phase")),
    (
        "decision_profile_data_quality_level",
        ("decision_profile", "data_quality_level"),
    ),
    ("profile_source", ("profile_source",)),
)


def has_pending_backtest_signal_outcomes():
    """SQL predicate for completed reports that still have an eligible signal horizon."""
    signal, outcome = DecisionSignalRecord, DecisionSignalOutcomeRecord
    horizon = func.nullif(func.trim(signal.horizon), "")
    terminal = select(func.count(outcome.id)).where(
        outcome.signal_id == signal.id, outcome.engine_version == DECISION_SIGNAL_OUTCOME_ENGINE_VERSION,
        outcome.horizon.in_(tuple(SUPPORTED_OUTCOME_HORIZONS)), or_(horizon.is_(None), outcome.horizon == horizon),
        or_(outcome.eval_status == "completed", (
            (outcome.eval_status == "unable") & or_(outcome.unable_reason.is_(None),
                                                   outcome.unable_reason.not_in(RETRYABLE_UNABLE_REASONS))
        )),
    ).correlate(signal).scalar_subquery()
    return select(signal.id).where(
        signal.source_report_id == AnalysisHistory.id, signal.status.in_(DEFAULT_STATS_STATUSES),
        signal.action.in_(("buy", "add", "hold", "reduce", "sell", "avoid")),
        or_(horizon.is_(None), horizon.in_(tuple(SUPPORTED_OUTCOME_HORIZONS))),
        terminal < case((horizon.is_(None), len(SUPPORTED_OUTCOME_HORIZONS)), else_=1),
    ).correlate(AnalysisHistory).exists()


class DecisionSignalOutcomeService:
    """Business logic for signal outcomes, stats, and feedback."""

    def __init__(
        self,
        *,
        repo: Optional[DecisionSignalOutcomeRepository] = None,
        signal_repo: Optional[DecisionSignalRepository] = None,
        stock_repo: Optional[StockRepository] = None,
        db_manager: Optional[DatabaseManager] = None,
    ):
        self.repo = repo or DecisionSignalOutcomeRepository(db_manager)
        self.signal_repo = signal_repo or DecisionSignalRepository(db_manager)
        self.stock_repo = stock_repo or StockRepository(db_manager)

    def run_outcomes(
        self,
        *,
        signal_id: Optional[int] = None,
        horizons: Optional[List[str]] = None,
        force: bool = False,
        market: Optional[str] = None,
        stock_code: Optional[str] = None,
        action: Optional[str] = None,
        source_type: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> Dict[str, Any]:
        signal_id_norm = self._optional_positive_int(signal_id, "signal_id")
        market_norm = DecisionSignalService._normalize_optional_market(market)
        action_norm = DecisionSignalService._normalize_optional_action(action)
        source_type_norm = self._normalize_optional_enum(source_type, SOURCE_TYPES, "source_type")
        status_norm = self._normalize_optional_enum(status, SIGNAL_STATUSES, "status")
        stock_codes_norm = DecisionSignalService._stock_filter_codes(stock_code, market=market_norm)
        horizons_norm = self._normalize_horizons(horizons)
        safe_limit = max(1, min(int(limit), 500))

        statuses = [status_norm] if status_norm else None
        if signal_id_norm is None and statuses is None:
            statuses = list(DEFAULT_STATS_STATUSES)

        if signal_id_norm is None and not force:
            signals = self._list_actionable_candidate_signals(
                stock_codes=stock_codes_norm,
                market=market_norm,
                action=action_norm,
                source_type=source_type_norm,
                statuses=statuses,
                requested_horizons=horizons_norm,
                limit=safe_limit,
            )
        else:
            signals = self.repo.list_candidate_signals(
                signal_id=signal_id_norm,
                stock_codes=stock_codes_norm,
                market=market_norm,
                action=action_norm,
                source_type=source_type_norm,
                statuses=statuses,
                limit=safe_limit,
            )
        if signal_id_norm is not None and not signals:
            raise DecisionSignalNotFoundError(f"Decision signal not found: {signal_id_norm}")

        items: List[Dict[str, Any]] = []
        created_count = 0
        updated_count = 0
        skipped_count = 0
        us_prices = None
        if any(signal.market == "us" for signal in signals):
            allow_refill = os.getenv("DSA_US_SIGNAL_OUTCOME_REFILL_ENABLED", "").strip().lower() == "true"
            us_prices = UsSignalOutcomePrices(allow_refill=allow_refill)

        for signal in signals:
            for horizon in self._horizons_for_signal(signal, horizons_norm):
                existing = self.repo.get_outcome(
                    signal_id=signal.id,
                    horizon=horizon,
                    engine_version=DECISION_SIGNAL_OUTCOME_ENGINE_VERSION,
                )
                if existing is not None and not force and not self._should_recompute_outcome(existing):
                    skipped_count += 1
                    items.append(self._serialize_outcome(existing))
                    continue

                fields = self._evaluate_signal_horizon(signal, horizon, us_prices=us_prices)
                row, created = self.repo.upsert_outcome(fields, force=force)
                if created:
                    created_count += 1
                else:
                    updated_count += 1
                items.append(self._serialize_outcome(row))

        return {
            "items": items,
            "evaluated": created_count + updated_count,
            "created": created_count,
            "updated": updated_count,
            "skipped": skipped_count,
            "engine_version": DECISION_SIGNAL_OUTCOME_ENGINE_VERSION,
        }

    def run_backtest_outcomes(
        self, scopes: dict[int, BacktestOutcomeScope], windows: ClosedOutcomeWindows, *, limit: int,
    ) -> tuple[int, int]:
        """Complete due decision outcomes linked to the committed report cohort."""
        signals = self.repo.list_candidate_signals(
            source_report_ids=tuple(scopes), statuses=list(DEFAULT_STATS_STATUSES), limit=500,
        )
        existing = {
            (row.signal_id, row.horizon): row for row in self.repo.list_outcomes_for_signals(
                signal_ids=[signal.id for signal in signals], engine_version=DECISION_SIGNAL_OUTCOME_ENGINE_VERSION,
            )
        }
        completed = skipped = 0
        for signal in signals:
            scope = scopes.get(signal.source_report_id)
            anchor = self._anchor_date(signal)
            if (scope is None or not scope.matches(signal.stock_code, signal.market)
                    or anchor not in (scope.analysis_date, scope.anchor_date) or anchor is None
                    or self._direction_for_action(signal.action) is None):
                skipped += 1
                continue
            for horizon in self._horizons_for_signal(signal, None):
                if completed >= limit:
                    return completed, skipped
                row = existing.get((signal.id, horizon))
                days = SUPPORTED_OUTCOME_HORIZONS.get(horizon)
                if days is None or (row is not None and not self._should_recompute_outcome(row)):
                    skipped += 1
                    continue
                window = windows.get(scope.identity, anchor, days)
                if window is None:
                    skipped += 1
                    continue
                fields = self._evaluate_signal_horizon(signal, horizon, local_window=window)
                if fields["eval_status"] != "completed":
                    skipped += 1
                    continue
                self.repo.upsert_outcome(fields, force=False)
                completed += 1
        return completed, skipped

    def _list_actionable_candidate_signals(
        self,
        *,
        stock_codes: Optional[List[str]],
        market: Optional[str],
        action: Optional[str],
        source_type: Optional[str],
        statuses: Optional[List[str]],
        requested_horizons: Optional[List[str]],
        limit: int,
    ) -> List[DecisionSignalRecord]:
        selected: List[DecisionSignalRecord] = []
        selected_ids = set()
        retryable_reserve: List[Tuple[datetime, int, DecisionSignalRecord]] = []
        retryable_ids = set()
        offset = 0

        while len(selected) < limit:
            page = self.repo.list_candidate_signals(
                stock_codes=stock_codes,
                market=market,
                action=action,
                source_type=source_type,
                statuses=statuses,
                offset=offset,
                limit=BATCH_CANDIDATE_SCAN_PAGE_SIZE,
            )
            if not page:
                break

            outcomes = self.repo.list_outcomes_for_signals(
                signal_ids=[int(signal.id) for signal in page],
                engine_version=DECISION_SIGNAL_OUTCOME_ENGINE_VERSION,
            )
            outcomes_by_key: Dict[Tuple[int, str], DecisionSignalOutcomeRecord] = {
                (int(row.signal_id), row.horizon): row
                for row in outcomes
            }

            for signal in page:
                actionability, retryable_at = self._candidate_actionability(
                    signal,
                    requested_horizons=requested_horizons,
                    outcomes_by_key=outcomes_by_key,
                )
                signal_id = int(signal.id)
                if actionability == "missing":
                    if signal_id not in selected_ids:
                        selected.append(signal)
                        selected_ids.add(signal_id)
                    if len(selected) >= limit:
                        break
                elif actionability == "retryable" and signal_id not in retryable_ids:
                    retryable_reserve.append((retryable_at, signal_id, signal))
                    retryable_ids.add(signal_id)

            offset += len(page)
            if len(page) < BATCH_CANDIDATE_SCAN_PAGE_SIZE:
                break

        if len(selected) < limit:
            retryable_reserve.sort(key=lambda item: (item[0], item[1]))
            for _retryable_at, signal_id, signal in retryable_reserve:
                signal_id = int(signal.id)
                if signal_id in selected_ids:
                    continue
                selected.append(signal)
                selected_ids.add(signal_id)
                if len(selected) >= limit:
                    break

        return selected

    def _candidate_actionability(
        self,
        signal: DecisionSignalRecord,
        *,
        requested_horizons: Optional[List[str]],
        outcomes_by_key: Dict[Tuple[int, str], DecisionSignalOutcomeRecord],
    ) -> Tuple[Optional[str], Optional[datetime]]:
        retryable_times: List[datetime] = []
        signal_id = int(signal.id)
        for horizon in self._horizons_for_signal(signal, requested_horizons):
            existing = outcomes_by_key.get((signal_id, horizon))
            if existing is None:
                return "missing", None
            if self._should_recompute_outcome(existing):
                retryable_times.append(self._outcome_retryable_sort_time(existing))
        if retryable_times:
            return "retryable", min(retryable_times)
        return None, None

    @staticmethod
    def _outcome_retryable_sort_time(row: DecisionSignalOutcomeRecord) -> datetime:
        return row.updated_at or row.created_at or datetime.min

    @staticmethod
    def _should_recompute_outcome(row: DecisionSignalOutcomeRecord) -> bool:
        return row.eval_status == "unable" and row.unable_reason in RETRYABLE_UNABLE_REASONS

    def list_outcomes(
        self,
        *,
        signal_id: Optional[int] = None,
        horizon: Optional[str] = None,
        engine_version: Optional[str] = None,
        eval_status: Optional[str] = None,
        outcome: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        signal_id_norm = self._optional_positive_int(signal_id, "signal_id")
        horizon_norm = self._normalize_optional_enum(horizon, HORIZONS, "horizon")
        engine_version_norm = str(engine_version or DECISION_SIGNAL_OUTCOME_ENGINE_VERSION).strip()
        eval_status_norm = self._normalize_optional_enum(eval_status, EVAL_STATUSES, "eval_status")
        outcome_norm = self._normalize_optional_enum(outcome, OUTCOME_VALUES, "outcome")
        safe_page = max(1, int(page))
        safe_page_size = max(1, min(int(page_size), 100))
        rows, total = self.repo.list_outcomes(
            signal_id=signal_id_norm,
            horizon=horizon_norm,
            engine_version=engine_version_norm,
            eval_status=eval_status_norm,
            outcome=outcome_norm,
            page=safe_page,
            page_size=safe_page_size,
        )
        return {
            "items": [self._serialize_outcome(row) for row in rows],
            "total": total,
            "page": safe_page,
            "page_size": safe_page_size,
        }

    def list_signal_outcomes(self, signal_id: int) -> Dict[str, Any]:
        signal_id_norm = self._require_existing_signal(signal_id).id
        return self.list_outcomes(
            signal_id=signal_id_norm,
            engine_version=DECISION_SIGNAL_OUTCOME_ENGINE_VERSION,
            page=1,
            page_size=100,
        )

    def get_stats(
        self,
        *,
        horizons: Optional[List[str]] = None,
        engine_version: Optional[str] = None,
        statuses: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        engine_version_norm = str(engine_version or DECISION_SIGNAL_OUTCOME_ENGINE_VERSION).strip()
        horizons_norm = self._normalize_horizons(horizons)
        statuses_norm = (
            [self._normalize_enum(item, SIGNAL_STATUSES, "status") for item in statuses]
            if statuses
            else list(DEFAULT_STATS_STATUSES)
        )
        stats_rows = self.repo.list_stats_rows(
            engine_version=engine_version_norm,
            horizons=horizons_norm,
            statuses=statuses_norm,
        )
        rows = [stats_row.outcome for stats_row in stats_rows]
        dimensions = (
            "action",
            "market",
            "market_phase",
            "source_type",
            "source_agent",
            "plan_quality",
            "data_quality_level",
            "holding_state",
        )
        breakdowns = {
            dimension: self._breakdown(rows, dimension)
            for dimension in dimensions
        }
        return {
            **self._aggregate(rows),
            "engine_version": engine_version_norm,
            "horizons": horizons_norm,
            "statuses": statuses_norm,
            "breakdowns": breakdowns,
            "profile_calibration": self._profile_calibration(stats_rows),
        }

    def get_stock_review(
        self,
        stock_code: str,
        *,
        horizon: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Aggregate a read-only, low-sensitivity review of signal outcomes for one stock.

        The payload follows the ReviewMemory contract: objective aggregates are
        always returned as-is, while ``confidence_adjustment`` stays ``observe``
        (with an explanatory caution note) whenever the evidence base is weak —
        insufficient completed samples, a high unable rate, or dominantly weak
        data quality.  The review is observational context only and must not be
        used as a buy/sell strength signal.

        The stock filter reuses ``DecisionSignalService._stock_filter_codes`` so
        alias inputs (``00700`` / ``00700.HK`` / ``HK00700``, ``600519.SH``,
        lowercase US tickers) resolve to the same stored canonical identity as
        every other decision-signal entry point.
        """
        code = str(stock_code or "").strip()
        if not code:
            raise ValueError("stock_code must not be empty")
        filter_codes = DecisionSignalService._stock_filter_codes(code) or [code]
        canonical_code = filter_codes[0]
        horizon_norm = self._normalize_optional_enum(
            horizon, frozenset(SUPPORTED_OUTCOME_HORIZONS), "horizon"
        )
        horizons_norm = [horizon_norm] if horizon_norm else sorted(SUPPORTED_OUTCOME_HORIZONS)
        stats_rows = self.repo.list_stats_rows(
            engine_version=DECISION_SIGNAL_OUTCOME_ENGINE_VERSION,
            horizons=horizons_norm,
            statuses=list(DEFAULT_STATS_STATUSES),
            stock_codes=filter_codes,
        )
        rows = [stats_row.outcome for stats_row in stats_rows]
        aggregate = self._aggregate(rows)
        evidence_rows = self._distinct_evidence_rows(stats_rows, self._window_end_dates(stats_rows))
        evidence = self._aggregate(evidence_rows)
        directional_sample_size = evidence["hit"] + evidence["miss"]
        if stats_rows:
            # Echo the stored identity of the aggregated data, so alias inputs
            # (e.g. "00700") report the same canonical code as every other
            # decision-signal endpoint (e.g. "HK00700").
            canonical_code = next(
                (row.stock_code for row in stats_rows if row.stock_code),
                canonical_code,
            )

        sample_size = int(aggregate["total"])
        completed = int(aggregate["completed"])
        unable = int(aggregate["unable"])
        unable_rate_pct = round(unable / sample_size * 100, 2) if sample_size else 0.0
        dominant_quality = self._dominant_data_quality_level(
            [row for row in evidence_rows if row.eval_status == "completed"],
        )

        adjustment = "observe"
        if sample_size == 0:
            notes = "no decision-signal outcome data for this stock yet"
        elif directional_sample_size < MIN_REVIEW_SAMPLE_SIZE:
            notes = (
                f"insufficient sample: {directional_sample_size} distinct directional outcomes "
                f"(< {MIN_REVIEW_SAMPLE_SIZE}); observation only"
            )
        elif unable_rate_pct > REVIEW_MAX_UNABLE_RATE_PCT:
            notes = (
                f"high unable rate: {unable_rate_pct}% of outcomes could not be "
                "evaluated; observation only"
            )
        elif dominant_quality in REVIEW_WEAK_DATA_QUALITY_LEVELS:
            notes = f"weak data quality (dominant level: {dominant_quality}); observation only"
        else:
            hit_rate_pct = evidence["hit_rate_pct"]
            if hit_rate_pct is not None and hit_rate_pct >= REVIEW_UPGRADE_HIT_RATE_PCT:
                adjustment = "upgrade"
            elif hit_rate_pct is not None and hit_rate_pct <= REVIEW_DOWNGRADE_HIT_RATE_PCT:
                adjustment = "downgrade"
            else:
                adjustment = "neutral"
            notes = (
                f"{directional_sample_size} distinct directional outcomes, hit_rate={hit_rate_pct}%; "
                "observation only, not a trading signal"
            )

        return {
            "stock_code": canonical_code,
            "scope": "stock",
            "sample_size": sample_size,
            "completed": completed,
            "directional_sample_size": directional_sample_size,
            "hit_rate_pct": evidence["hit_rate_pct"],
            "avg_return_pct": evidence["avg_stock_return_pct"],
            "common_miss_reasons": self._common_miss_reasons(rows, aggregate),
            "confidence_adjustment": adjustment,
            "notes": notes,
        }

    @staticmethod
    def _dominant_data_quality_level(rows: List[DecisionSignalOutcomeRecord]) -> str:
        """Return the most frequent data-quality level across outcome rows."""
        if not rows:
            return "unknown"
        counts = Counter(str(getattr(row, "data_quality_level", None) or "unknown") for row in rows)
        return counts.most_common(1)[0][0]

    def _common_miss_reasons(
        self,
        rows: List[DecisionSignalOutcomeRecord],
        aggregate: Dict[str, Any],
    ) -> List[str]:
        """Surface common miss reasons under the low-sensitivity contract.

        Prefers feedback ``reason_code`` values recorded on missed signals;
        falls back to the top ``unable_reason`` labels when no feedback exists.
        Raw feedback notes are never included.
        """
        missed_signal_ids = [
            int(row.signal_id)
            for row in rows
            if row.eval_status == "completed" and row.outcome == "miss"
        ]
        reason_codes = self.repo.list_feedback_reason_codes(signal_ids=missed_signal_ids)
        if reason_codes:
            labels = [self._normalize_reason_label(code) for code in reason_codes]
            return [code for code, _ in Counter(labels).most_common(REVIEW_COMMON_MISS_REASONS_LIMIT)]
        unable_reasons = aggregate.get("unable_reasons") or {}
        return [
            self._normalize_reason_label(reason)
            for reason, _ in sorted(unable_reasons.items(), key=lambda item: (-int(item[1]), str(item[0])))
            [:REVIEW_COMMON_MISS_REASONS_LIMIT]
        ]

    @staticmethod
    def _normalize_reason_label(value: Any) -> str:
        """Constrain a free-text reason code to the low-sensitivity label set.

        Feedback ``reason_code`` is free text, and ReviewMemory payloads are
        consumed by agent prompts (``[Memory: decision-signal review]``), so
        anything that is not a simple slug-shaped label (``stale_news``,
        ``missing_end_close``…) is bucketed as ``other`` instead of being
        passed through verbatim into the prompt surface.
        """
        text = str(value or "").strip()
        if REVIEW_REASON_LABEL_PATTERN.fullmatch(text):
            return text
        return REVIEW_OTHER_REASON_LABEL

    def get_feedback(self, signal_id: int) -> Dict[str, Any]:
        signal = self._require_existing_signal(signal_id)
        row = self.repo.get_feedback(signal_id=signal.id)
        if row is None:
            return {
                "signal_id": signal.id,
                "feedback_value": None,
                "reason_code": None,
                "note": None,
                "source": None,
                "created_at": None,
                "updated_at": None,
            }
        return self._serialize_feedback(row)

    def put_feedback(
        self,
        signal_id: int,
        *,
        feedback_value: str,
        reason_code: Optional[str] = None,
        note: Optional[str] = None,
        source: str = "api",
    ) -> Dict[str, Any]:
        signal = self._require_existing_signal(signal_id)
        fields = {
            "signal_id": signal.id,
            "feedback_value": self._normalize_enum(feedback_value, FEEDBACK_VALUES, "feedback_value"),
            "reason_code": self._optional_public_text(reason_code, "reason_code", max_length=64),
            "note": self._optional_public_text(note, "note", max_length=1000),
            "source": self._normalize_enum(source or "api", FEEDBACK_SOURCES, "source"),
        }
        row = self.repo.upsert_feedback(fields)
        return self._serialize_feedback(row)

    def _evaluate_signal_horizon(
        self, signal: DecisionSignalRecord, horizon: str, *, us_prices: Optional[UsSignalOutcomePrices] = None,
        local_window: Optional[StockDailyWindow] = None,
    ) -> Dict[str, Any]:
        base = self._snapshot_fields(signal, horizon)
        direction = self._direction_for_action(signal.action)
        if direction is None:
            return self._unable_fields(base, reason="non_directional_action")

        eval_days = SUPPORTED_OUTCOME_HORIZONS.get(horizon)
        if eval_days is None:
            return self._unable_fields(base, reason="unsupported_horizon", direction_expected=direction)

        anchor_date = self._anchor_date(signal)
        if anchor_date is None:
            return self._unable_fields(base, reason="missing_anchor_date", direction_expected=direction)

        expected_dates: tuple[date, ...] = ()
        if us_prices is not None and signal.market == "us":
            expected_dates, calendar_reason = us_prices.expected_dates(anchor_date, eval_days)
            if calendar_reason:
                return self._unable_fields(
                    base,
                    reason=calendar_reason,
                    direction_expected=direction,
                    anchor_date=anchor_date,
                    eval_window_days=eval_days,
                )

        if local_window is not None:
            start_price = local_window.start_bar.close
            forward_bars = local_window.forward_bars
        elif us_prices is not None and expected_dates:
            local_bars = self.stock_repo.get_daily_on_dates(code=signal.stock_code, dates=expected_dates)
            start_bar = local_bars.get(anchor_date)
            start_price = getattr(start_bar, "close", None)
            forward_bars = [local_bars[session] for session in expected_dates[1:] if session in local_bars]
            price_reason = self._local_us_price_window_reason(start_bar, forward_bars, eval_days)
            if price_reason:
                downloaded = us_prices.missing_window(signal.stock_code, expected_dates)
                if downloaded:
                    start_price, forward_bars = downloaded[0].close, downloaded[1:]
                else:
                    return self._unable_fields(
                        base, reason=price_reason, direction_expected=direction,
                        anchor_date=anchor_date, eval_window_days=eval_days,
                    )
        else:
            start_bar = self.stock_repo.get_daily_on_date(code=signal.stock_code, target_date=anchor_date)
            start_price = getattr(start_bar, "close", None)
            forward_bars = (
                self.stock_repo.get_forward_bars(code=signal.stock_code, analysis_date=anchor_date, eval_window_days=eval_days)
                if self._is_positive_finite(start_price) else []
            )
        if start_price is None:
            return self._unable_fields(
                base,
                reason="missing_anchor_price",
                direction_expected=direction,
                anchor_date=anchor_date,
                eval_window_days=eval_days,
            )
        if not self._is_positive_finite(start_price):
            return self._unable_fields(
                base,
                reason="invalid_anchor_price",
                direction_expected=direction,
                anchor_date=anchor_date,
                eval_window_days=eval_days,
                start_price=start_price,
            )

        evaluation = BacktestEngine.evaluate_decision_signal(
            direction_expected=direction,
            anchor_date=anchor_date,
            start_price=float(start_price),
            forward_bars=forward_bars,
            config=EvaluationConfig(
                eval_window_days=eval_days,
                neutral_band_pct=2.0,
                engine_version=DECISION_SIGNAL_OUTCOME_ENGINE_VERSION,
            ),
        )
        return {
            **base,
            "eval_status": evaluation.get("eval_status"),
            "outcome": evaluation.get("outcome"),
            "direction_expected": direction,
            "direction_correct": evaluation.get("direction_correct"),
            "unable_reason": evaluation.get("unable_reason"),
            "anchor_date": anchor_date,
            "eval_window_days": eval_days,
            "start_price": evaluation.get("start_price", start_price),
            "end_close": evaluation.get("end_close"),
            "max_high": evaluation.get("max_high"),
            "min_low": evaluation.get("min_low"),
            "stock_return_pct": evaluation.get("stock_return_pct"),
        }

    @classmethod
    def _local_us_price_window_reason(cls, start_bar, forward_bars, eval_days: int) -> Optional[str]:
        if start_bar is None or start_bar.close is None:
            return "missing_anchor_price"
        if not cls._is_positive_finite(start_bar.close):
            return "invalid_anchor_price"
        if len(forward_bars) < eval_days:
            return "insufficient_forward_bars"
        if forward_bars[-1].close is None:
            return "missing_end_close"
        if not cls._is_positive_finite(forward_bars[-1].close):
            return "invalid_end_close"
        if any(not cls._is_positive_finite(bar.close) for bar in forward_bars[:-1]):
            return "invalid_price_window"

        return us_daily_price_window_reason((start_bar, *forward_bars), sources={"YfinanceFetcher"})

    @staticmethod
    def _direction_for_action(action: Optional[str]) -> Optional[str]:
        if action in {"buy", "add"}:
            return "up"
        if action == "hold":
            return "not_down"
        if action in {"reduce", "sell", "avoid"}:
            return "not_up"
        return None

    def _snapshot_fields(self, signal: DecisionSignalRecord, horizon: str) -> Dict[str, Any]:
        data_quality_level = self._data_quality_level(signal)
        holding_state = self._holding_state(signal)
        return {
            "signal_id": signal.id,
            "horizon": horizon,
            "engine_version": DECISION_SIGNAL_OUTCOME_ENGINE_VERSION,
            "action": signal.action,
            "market": signal.market,
            "market_phase": signal.market_phase,
            "source_type": signal.source_type,
            "source_agent": signal.source_agent,
            "plan_quality": signal.plan_quality,
            "data_quality_level": data_quality_level,
            "holding_state": holding_state,
        }

    @staticmethod
    def _unable_fields(
        base: Dict[str, Any],
        *,
        reason: str,
        direction_expected: Optional[str] = None,
        anchor_date: Optional[date] = None,
        eval_window_days: Optional[int] = None,
        start_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        return {
            **base,
            "eval_status": "unable",
            "outcome": None,
            "direction_expected": direction_expected,
            "direction_correct": None,
            "unable_reason": reason,
            "anchor_date": anchor_date,
            "eval_window_days": eval_window_days,
            "start_price": start_price,
            "end_close": None,
            "max_high": None,
            "min_low": None,
            "stock_return_pct": None,
        }

    def _anchor_date(self, signal: DecisionSignalRecord) -> Optional[date]:
        metadata = self._json_loads(signal.metadata_json)
        if isinstance(metadata, dict):
            summary = metadata.get("market_phase_summary")
            if isinstance(summary, dict):
                parsed = self._parse_date(summary.get("session_date"))
                if parsed is not None:
                    return parsed
        return self._parse_date(signal.created_at)

    def _data_quality_level(self, signal: DecisionSignalRecord) -> str:
        raw_summary = signal.data_quality_summary_json
        if raw_summary and raw_summary.strip():
            try:
                summary = json.loads(raw_summary)
            except json.JSONDecodeError as exc:
                logger.warning("Invalid decision signal sidecar source JSON: %s", exc)
                return "unknown"
            explicit_level = self._explicit_data_quality_level(summary)
            if explicit_level is not None:
                return self._short_label(explicit_level)
        metadata = self._json_loads(signal.metadata_json)
        if isinstance(metadata, dict):
            return normalize_decision_signal_data_quality(metadata.get("data_quality_level"))
        return "unknown"

    @staticmethod
    def _explicit_data_quality_level(value: Any) -> Optional[Any]:
        if isinstance(value, dict):
            for key in ("level", "quality_level"):
                level = value.get(key)
                if level not in (None, ""):
                    return level
            nested = value.get("data_quality")
            if isinstance(nested, dict) and nested.get("level") not in (None, ""):
                return nested.get("level")
            return None
        if isinstance(value, str) and value.strip():
            return value
        return None

    def _holding_state(self, signal: DecisionSignalRecord) -> str:
        metadata = self._json_loads(signal.metadata_json)
        if isinstance(metadata, dict):
            value = str(metadata.get("holding_state") or "").strip().lower()
            if value in HOLDING_STATES:
                return value
        return "unknown"

    @staticmethod
    def _short_label(value: Any) -> str:
        text = str(value or "").strip().lower()
        return text[:24] or "unknown"

    @staticmethod
    def _json_loads(value: Optional[str]) -> Any:
        if not value:
            return None
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            logger.warning("Invalid decision signal sidecar source JSON: %s", exc)
            return None

    @staticmethod
    def _parse_date(value: Any) -> Optional[date]:
        if value in (None, ""):
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                return date.fromisoformat(text[:10])
            except ValueError:
                return None
        return None

    @staticmethod
    def _is_positive_finite(value: Any) -> bool:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False
        return math.isfinite(number) and number > 0

    def _horizons_for_signal(self, signal: DecisionSignalRecord, requested: Optional[List[str]]) -> List[str]:
        if requested:
            return requested
        horizon = str(signal.horizon or "").strip()
        if horizon:
            return [horizon]
        return list(SUPPORTED_OUTCOME_HORIZONS.keys())

    def _require_existing_signal(self, signal_id: int) -> DecisionSignalRecord:
        signal_id_norm = self._optional_positive_int(signal_id, "signal_id")
        row = self.signal_repo.get(signal_id_norm)
        if row is None:
            raise DecisionSignalNotFoundError(f"Decision signal not found: {signal_id_norm}")
        return row

    @staticmethod
    def _optional_positive_int(value: Any, field_name: str) -> Optional[int]:
        if value in (None, ""):
            return None
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field_name} must be an integer") from exc
        if number <= 0:
            raise ValueError(f"{field_name} must be positive")
        return number

    @staticmethod
    def _normalize_enum(value: Any, allowed: Iterable[str], field_name: str) -> str:
        text = str(value or "").strip()
        allowed_set = set(allowed)
        if text not in allowed_set:
            allowed_text = ", ".join(sorted(allowed_set))
            raise ValueError(f"{field_name} must be one of {allowed_text}")
        return text

    @classmethod
    def _normalize_optional_enum(cls, value: Any, allowed: Iterable[str], field_name: str) -> Optional[str]:
        if value in (None, ""):
            return None
        return cls._normalize_enum(value, allowed, field_name)

    def _normalize_horizons(self, values: Optional[List[str]]) -> Optional[List[str]]:
        if not values:
            return None
        out: List[str] = []
        for value in values:
            horizon = self._normalize_enum(value, HORIZONS, "horizon")
            if horizon not in out:
                out.append(horizon)
        return out

    @staticmethod
    def _optional_public_text(value: Any, field_name: str, *, max_length: int) -> Optional[str]:
        if value in (None, ""):
            return None
        text = sanitize_decision_signal_text(value)
        if not text:
            return None
        if len(text) > max_length:
            raise ValueError(f"{field_name} must be at most {max_length} characters")
        return text

    @staticmethod
    def _serialize_outcome(row: DecisionSignalOutcomeRecord) -> Dict[str, Any]:
        return {
            "id": row.id,
            "signal_id": row.signal_id,
            "horizon": row.horizon,
            "engine_version": row.engine_version,
            "eval_status": row.eval_status,
            "outcome": row.outcome,
            "direction_expected": row.direction_expected,
            "direction_correct": row.direction_correct,
            "unable_reason": row.unable_reason,
            "anchor_date": row.anchor_date.isoformat() if row.anchor_date else None,
            "eval_window_days": row.eval_window_days,
            "start_price": row.start_price,
            "end_close": row.end_close,
            "max_high": row.max_high,
            "min_low": row.min_low,
            "stock_return_pct": row.stock_return_pct,
            "action": row.action,
            "market": row.market,
            "market_phase": row.market_phase,
            "source_type": row.source_type,
            "source_agent": row.source_agent,
            "plan_quality": row.plan_quality,
            "data_quality_level": row.data_quality_level,
            "holding_state": row.holding_state,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }

    @staticmethod
    def _serialize_feedback(row: DecisionSignalFeedbackRecord) -> Dict[str, Any]:
        return {
            "signal_id": row.signal_id,
            "feedback_value": row.feedback_value,
            "reason_code": row.reason_code,
            "note": row.note,
            "source": row.source,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }

    def _profile_calibration(self, stats_rows: List[OutcomeStatsRow]) -> Dict[str, Any]:
        window_end_dates = self._window_end_dates(stats_rows)
        samples: List[Dict[str, Any]] = []
        for stats_row in stats_rows:
            outcome = stats_row.outcome
            samples.append({
                "stats_row": stats_row,
                "decision_profile": self._profile_dimension(stats_row.decision_profile),
                "action": str(outcome.action or "unknown"),
                "horizon": str(outcome.horizon or "unknown"),
                "market_phase": str(outcome.market_phase or "unknown"),
                "data_quality_level": str(outcome.data_quality_level or "unknown"),
                "profile_source": self._profile_source(stats_row.metadata_json),
            })
        breakdowns = {
            name: self._profile_calibration_breakdown(samples, dimensions, window_end_dates)
            for name, dimensions in PROFILE_CALIBRATION_BREAKDOWN_DIMENSIONS
        }
        return {
            "minimum_completed_sample_size": MIN_PROFILE_CALIBRATION_SAMPLE_SIZE,
            "breakdowns": breakdowns,
        }

    def _profile_calibration_breakdown(
        self,
        samples: List[Dict[str, Any]],
        dimensions: Tuple[str, ...],
        window_end_dates: Dict[Tuple[str, date, int], date],
    ) -> List[Dict[str, Any]]:
        grouped: Dict[Tuple[str, ...], List[OutcomeStatsRow]] = defaultdict(list)
        for sample in samples:
            key = tuple(str(sample.get(dimension) or "unknown") for dimension in dimensions)
            grouped[key].append(sample["stats_row"])

        buckets = [
            {
                "dimensions": dict(zip(dimensions, values)),
                **self._profile_calibration_aggregate(rows, window_end_dates),
            }
            for values, rows in grouped.items()
        ]
        return sorted(
            buckets,
            key=lambda item: (
                -int(item["total"]),
                tuple(str(item["dimensions"][dimension]) for dimension in dimensions),
            ),
        )

    def _profile_calibration_aggregate(
        self,
        rows: List[OutcomeStatsRow],
        window_end_dates: Dict[Tuple[str, date, int], date],
    ) -> Dict[str, Any]:
        aggregate = self._aggregate([row.outcome for row in rows])
        evidence_rows = self._distinct_evidence_rows(rows, window_end_dates)
        evidence = self._aggregate(evidence_rows)
        direction_denominator = evidence["hit"] + evidence["miss"]
        sample_sufficient = direction_denominator >= MIN_PROFILE_CALIBRATION_SAMPLE_SIZE
        adverse_excursions = [
            value
            for row in evidence_rows
            if row.eval_status == "completed" and (value := self._row_max_adverse_excursion_pct(row)) is not None
        ]
        return {
            "total": aggregate["total"],
            "completed": aggregate["completed"],
            "unable": aggregate["unable"],
            "hit": aggregate["hit"],
            "miss": aggregate["miss"],
            "neutral": aggregate["neutral"],
            "directional_sample_size": direction_denominator,
            "sample_sufficient": sample_sufficient,
            "hit_rate_pct": evidence["hit_rate_pct"] if sample_sufficient else None,
            "avg_stock_return_pct": evidence["avg_stock_return_pct"] if sample_sufficient else None,
            "miss_rate_pct": (
                round(evidence["miss"] / direction_denominator * 100, 2)
                if sample_sufficient and direction_denominator
                else None
            ),
            "unable_rate_pct": (
                round(int(aggregate["unable"]) / int(aggregate["total"]) * 100, 2)
                if sample_sufficient and int(aggregate["total"])
                else None
            ),
            "max_adverse_excursion_pct": (
                round(max(adverse_excursions), 4)
                if sample_sufficient and adverse_excursions
                else None
            ),
        }

    @staticmethod
    def _window_end_dates(rows: List[OutcomeStatsRow]) -> Dict[Tuple[str, date, int], date]:
        windows_by_market: Dict[str, set[Tuple[date, int]]] = defaultdict(set)
        for stats_row in rows:
            row = stats_row.outcome
            if row.market and row.anchor_date and row.eval_window_days:
                windows_by_market[row.market].add((row.anchor_date, row.eval_window_days))

        ends: Dict[Tuple[str, date, int], date] = {}
        for market, windows in windows_by_market.items():
            first = min(anchor for anchor, _ in windows)
            last = max(anchor + timedelta(days=days * 3 + 7) for anchor, days in windows)
            sessions = get_trading_dates(market, first, last)
            if sessions is None:
                continue
            dates = [session.date() for session in sessions]
            indices = {session: index for index, session in enumerate(dates)}
            for anchor, days in windows:
                index = indices.get(anchor)
                if index is not None and index + days < len(dates):
                    ends[market, anchor, days] = dates[index + days]
        return ends

    @staticmethod
    def _distinct_evidence_rows(
        rows: List[OutcomeStatsRow], window_end_dates: Dict[Tuple[str, date, int], date],
    ) -> List[DecisionSignalOutcomeRecord]:
        """Take one deterministic forecast per instrument without overlapping return intervals."""
        by_stock: Dict[Tuple[str, str], List[DecisionSignalOutcomeRecord]] = defaultdict(list)
        for stats_row in rows:
            row = stats_row.outcome
            if not row.market or not row.anchor_date or not row.eval_window_days or not stats_row.stock_code:
                continue
            raw_code = stats_row.stock_code.strip().upper()
            code = normalize_code(raw_code) or raw_code
            if row.market == "us":
                code = code.removesuffix(".US").replace("-", ".")
            by_stock[row.market, code].append(row)

        distinct = []
        for (market, _), outcomes in by_stock.items():
            available_from = date.min
            last_anchor = None
            for row in sorted(outcomes, key=lambda item: (item.anchor_date, item.signal_id, item.eval_window_days)):
                if row.anchor_date == last_anchor or row.anchor_date < available_from:
                    continue
                distinct.append(row)
                last_anchor = row.anchor_date
                # If the session calendar cannot establish the end, at most
                # one such interval per ticker can serve as separate evidence.
                available_from = window_end_dates.get((market, row.anchor_date, row.eval_window_days), date.max)
        return distinct

    @classmethod
    def _row_max_adverse_excursion_pct(
        cls,
        row: DecisionSignalOutcomeRecord,
    ) -> Optional[float]:
        if not cls._is_positive_finite(row.start_price):
            return None
        start_price = float(row.start_price)
        if row.action in {"buy", "add", "hold", "watch", "alert"}:
            if not cls._is_positive_finite(row.min_low):
                return None
            return max(0.0, (start_price - float(row.min_low)) / start_price * 100)
        if row.action in {"sell", "reduce", "avoid"}:
            if not cls._is_positive_finite(row.max_high):
                return None
            return max(0.0, (float(row.max_high) - start_price) / start_price * 100)
        return None

    @staticmethod
    def _profile_dimension(value: Any) -> str:
        profile = str(value or "").strip().lower()
        return profile if profile in VALID_DECISION_PROFILES else "unknown"

    def _profile_source(self, metadata_json: Optional[str]) -> str:
        metadata = self._json_loads(metadata_json)
        if not isinstance(metadata, dict):
            return "unknown"
        profile_source = str(metadata.get("profile_source") or "").strip().lower()
        return profile_source if profile_source in PROFILE_SOURCES else "unknown"

    def _breakdown(self, rows: List[DecisionSignalOutcomeRecord], dimension: str) -> List[Dict[str, Any]]:
        grouped: Dict[str, List[DecisionSignalOutcomeRecord]] = defaultdict(list)
        for row in rows:
            value = getattr(row, dimension, None)
            key = str(value or "unknown")
            grouped[key].append(row)
        buckets = [
            {
                "dimension": dimension,
                "value": value,
                **self._aggregate(bucket_rows),
            }
            for value, bucket_rows in grouped.items()
        ]
        return sorted(buckets, key=lambda item: (-int(item["total"]), str(item["value"])))

    @staticmethod
    def _aggregate(rows: List[DecisionSignalOutcomeRecord]) -> Dict[str, Any]:
        total = len(rows)
        completed = [row for row in rows if row.eval_status == "completed"]
        unable = [row for row in rows if row.eval_status == "unable"]
        hit = sum(1 for row in completed if row.outcome == "hit")
        miss = sum(1 for row in completed if row.outcome == "miss")
        neutral = sum(1 for row in completed if row.outcome == "neutral")
        denominator = hit + miss
        returns = [
            float(row.stock_return_pct)
            for row in completed
            if row.stock_return_pct is not None
        ]
        unable_reasons = Counter(row.unable_reason or "unknown" for row in unable)
        return {
            "total": total,
            "completed": len(completed),
            "unable": len(unable),
            "hit": hit,
            "miss": miss,
            "neutral": neutral,
            "hit_rate_pct": round(hit / denominator * 100, 2) if denominator else None,
            "avg_stock_return_pct": round(sum(returns) / len(returns), 4) if returns else None,
            "unable_reasons": dict(sorted(unable_reasons.items())),
        }
