# -*- coding: utf-8 -*-
"""Portfolio risk service for concentration, drawdown and stop-loss proximity."""

from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from datetime import date, timedelta
from math import isfinite
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple

from src.config import Config, get_config
from src.core.trading_calendar import get_trading_dates
from src.repositories.decision_signal_repo import DecisionSignalRepository
from src.repositories.portfolio_repo import PortfolioReplayEvents, PortfolioRepository
from src.services.alpaca_volume_data import alpaca_volume_symbol
from src.services.decision_signal_service import DecisionSignalService
from src.services.portfolio_market_quotes import (
    UsPortfolioPrice, completed_us_session, get_us_portfolio_history, get_us_portfolio_raw_history,
)
from src.services.portfolio_sector_pnl import build_sector_daily_pnl, empty_sector_daily_pnl
from src.services.portfolio_sectors import UsSector, get_us_portfolio_sectors
from src.services.portfolio_service import PortfolioService
from src.services.portfolio_signal_service import PortfolioSignalService, list_signal_positions

logger = logging.getLogger(__name__)

DEFENSIVE_DECISION_SIGNAL_ACTIONS = ("sell", "reduce", "alert")
_MAX_DRAWDOWN_REPLAYS = 24
_MAX_DRAWDOWN_REPAIR_DAYS = 366
_MAX_RAW_DRAWDOWN_SYMBOLS = 3  # A full year's three US ticker windows fit one bounded SIP result.
_RAW_DRAWDOWN_SOURCE = "alpaca_sip_raw"
_DRAWDOWN_REPAIR_LOCK = Lock()
_EQUITY_EPSILON = 1e-8


class PortfolioRiskService:
    """Compute portfolio risk blocks on top of replayed snapshot data."""

    # Board membership rarely changes, but each lookup goes through the provider
    # rate limiter (efinance sleeps 1.5-3s per call) and the risk endpoint builds
    # a new service per request, so non-empty results are shared per process.
    _BELONG_BOARDS_CACHE_TTL_SECONDS = 24 * 60 * 60
    _belong_boards_cache_lock = Lock()
    _belong_boards_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}

    def __init__(
        self,
        *,
        repo: Optional[PortfolioRepository] = None,
        portfolio_service: Optional[PortfolioService] = None,
        decision_signal_service: Optional[DecisionSignalService] = None,
        config: Optional[Config] = None,
    ):
        self.repo = repo or PortfolioRepository()
        self.portfolio_service = portfolio_service or PortfolioService(repo=self.repo)
        signal_repo = decision_signal_service.repo if decision_signal_service else DecisionSignalRepository(
            getattr(self.repo, "db", None),
        )
        self.portfolio_signal_service = PortfolioSignalService(signal_repo)
        self.config = config or get_config()
        self._data_manager = None
        self._data_manager_init_error = ""

    def get_risk_report(
        self,
        *,
        account_id: Optional[int] = None,
        as_of: Optional[date] = None,
        cost_method: str = "fifo",
        include_realtime: bool = True,
    ) -> Dict[str, Any]:
        as_of_date = as_of or date.today()
        replay_events: dict[int, PortfolioReplayEvents] = {}
        snapshot = self.portfolio_service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=as_of_date,
            cost_method=cost_method,
            include_realtime=include_realtime,
            read_only=as_of_date != date.today(),
            risk_replay_events=replay_events,
        )

        thresholds = {
            "concentration_alert_pct": float(getattr(self.config, "portfolio_risk_concentration_alert_pct", 35.0)),
            "drawdown_alert_pct": float(getattr(self.config, "portfolio_risk_drawdown_alert_pct", 15.0)),
            "stop_loss_alert_pct": float(getattr(self.config, "portfolio_risk_stop_loss_alert_pct", 10.0)),
            "stop_loss_near_ratio": float(getattr(self.config, "portfolio_risk_stop_loss_near_ratio", 0.8)),
            "lookback_days": int(getattr(self.config, "portfolio_risk_lookback_days", 180)),
        }

        concentration = self._build_concentration(
            snapshot,
            thresholds["concentration_alert_pct"],
            as_of_date=as_of_date,
        )
        sector_concentration = self._build_sector_concentration(
            snapshot,
            thresholds["concentration_alert_pct"],
            as_of_date=as_of_date,
        )
        accounts = snapshot.get("accounts", [])
        us_only = bool(accounts) and all(
            account.get("market") == "us"
            and all(position.get("market") == "us" for position in account.get("positions", []))
            for account in accounts
        )
        split_dates = self._drawdown_split_dates(replay_events) if us_only else {}
        split_gaps: set[str] = set()
        if _DRAWDOWN_REPAIR_LOCK.acquire(blocking=False):
            try:
                split_gaps = self._ensure_drawdown_snapshot_window(
                    account_id=account_id,
                    as_of_date=as_of_date,
                    cost_method=cost_method,
                    lookback_days=thresholds["lookback_days"],
                    us_only=us_only,
                    split_dates=split_dates,
                )
            finally:
                _DRAWDOWN_REPAIR_LOCK.release()
        drawdown = self._build_drawdown(
            account_id=account_id,
            as_of_date=as_of_date,
            cost_method=cost_method,
            threshold_pct=thresholds["drawdown_alert_pct"],
            lookback_days=thresholds["lookback_days"],
            currency=snapshot.get("currency") or "CNY",
            us_only=us_only,
            split_dates=split_dates,
            split_gaps=split_gaps,
        )
        try:
            sector_daily_pnl = build_sector_daily_pnl(
                snapshot, as_of=as_of_date, repo=self.repo, portfolio_service=self.portfolio_service,
                replay_events=replay_events,
            )
        except Exception as exc:
            logger.warning("Portfolio session P&L unavailable (%s)", type(exc).__name__)
            sector_daily_pnl = empty_sector_daily_pnl(snapshot["currency"], "incomplete_coverage")
        stop_loss = self._build_stop_loss(snapshot, thresholds)
        decision_signal_risk = self._build_decision_signal_risk(snapshot, as_of=as_of)

        return {
            "as_of": as_of_date.isoformat(),
            "account_id": account_id,
            "cost_method": cost_method,
            "currency": snapshot["currency"],
            "thresholds": thresholds,
            "concentration": concentration,
            "sector_concentration": sector_concentration,
            "sector_daily_pnl": sector_daily_pnl,
            "drawdown": drawdown,
            "stop_loss": stop_loss,
            "decision_signal_risk": decision_signal_risk,
        }

    def _build_decision_signal_risk(
        self,
        snapshot: Dict[str, Any],
        *,
        as_of: Optional[date],
    ) -> Dict[str, Any]:
        try:
            positions = list(list_signal_positions(snapshot))
            identities = {identity for _, _, identity in positions if identity is not None}
            if not identities:
                return self._empty_decision_signal_risk(available=True)
            latest_by_identity = self.portfolio_signal_service.latest(identities, as_of=as_of)

            risk_items: List[Dict[str, Any]] = []
            action_counts = {action: 0 for action in DEFENSIVE_DECISION_SIGNAL_ACTIONS}
            seen: set[Tuple[Optional[int], str, str, int]] = set()
            for account_id, position, identity in positions:
                if identity is None:
                    continue
                signal = latest_by_identity.get(identity)
                if signal is None or not signal.active_at_cutoff or signal.item is None:
                    continue
                summary = signal.item
                action = str(summary.get("action") or "")
                if action not in action_counts:
                    continue
                signal_id = int(summary.get("id") or 0)
                dedupe_key = (account_id, *identity, signal_id)
                if dedupe_key in seen:
                    continue
                seen.add(dedupe_key)
                action_counts[action] += 1
                risk_items.append({
                    "account_id": account_id,
                    "symbol": position["symbol"],
                    "market": identity[0],
                    "signal": summary,
                })

            return {
                "available": all(signal.state != "unavailable" for signal in latest_by_identity.values()),
                "total": len(risk_items),
                "actions": action_counts,
                "items": risk_items,
            }
        except Exception as error:
            logger.warning("[PortfolioRiskService] Decision signal risk unavailable (%s)", type(error).__name__)
            return self._empty_decision_signal_risk(available=False)

    @staticmethod
    def _empty_decision_signal_risk(*, available: bool) -> Dict[str, Any]:
        return {
            "available": available,
            "total": 0,
            "actions": {action: 0 for action in DEFENSIVE_DECISION_SIGNAL_ACTIONS},
            "items": [],
        }

    def _ensure_drawdown_snapshot_window(
        self,
        *,
        account_id: Optional[int],
        as_of_date: date,
        cost_method: str,
        lookback_days: int,
        us_only: bool = False,
        split_dates: Optional[Dict[Tuple[int, str], date]] = None,
    ) -> set[str]:
        split_dates = split_dates or {}
        split_gaps: set[Tuple[int, str]] = set()
        repair_days = min(lookback_days, _MAX_DRAWDOWN_REPAIR_DAYS)
        if repair_days <= 0:
            return set()

        start_date = self._resolve_backfill_start_date(
            account_id=account_id,
            as_of_date=as_of_date,
            lookback_days=repair_days,
        )
        account_ids = [account_id] if account_id is not None else [
            int(account.id) for account in self.repo.list_accounts(include_inactive=False)
        ]
        if not account_ids or start_date > as_of_date:
            return set()

        rows = self.repo.list_daily_snapshots_for_risk(
            as_of=as_of_date,
            cost_method=cost_method,
            account_id=account_id,
            lookback_days=repair_days,
        )
        existing = {(int(row.account_id), row.snapshot_date): row for row in rows}
        pending = []
        if us_only:
            last_session = completed_us_session(as_of_date)
            if last_session is None or last_session < start_date:
                return set()
            sessions = get_trading_dates("us", start_date, last_session)
            if sessions is None:
                return set()
            replay_dates = [session.date() for session in reversed(sessions)]
        else:
            replay_dates = [
                as_of_date - timedelta(days=offset) for offset in range((as_of_date - start_date).days + 1)
            ]

        for day in replay_dates:
            for aid in account_ids:
                row = existing.get((aid, day))
                payload = self._drawdown_snapshot_payload(row) if row is not None else None
                if payload is None:
                    pending.append((aid, day, None))
                    continue
                positions = payload.get("positions", [])
                split_missing = [pos for pos in positions if self._drawdown_split_price_missing(pos, aid, day, split_dates)]
                if split_missing:
                    split_gaps.add((aid, day.isoformat()))
                missing = [pos for pos in positions if self._drawdown_price_missing(pos)] + split_missing
                if missing and all(pos.get("market") == "us" and pos.get("symbol") for pos in missing):
                    # Repricing a partial row must retain its other valid U.S. holdings.
                    symbols = {str(pos["symbol"]) for pos in positions if pos.get("market") == "us" and pos.get("symbol")}
                    pending.append((aid, day, symbols))
        if not pending:
            return {day for _, day in split_gaps}

        accounts_without_snapshots = {aid for aid, _, symbols in pending if symbols is None}
        account_symbols = {
            aid: {
                PortfolioService._normalize_symbol_for_position(trade.symbol)
                for trade in self.repo.list_trades(aid, as_of=as_of_date)
                if trade.market == "us"
            }
            for aid in accounts_without_snapshots
        }
        needs = [
            (aid, day, account_symbols[aid] if symbols is None else symbols, symbols is not None)
            for aid, day, symbols in pending
        ]
        sessions = {day: completed_us_session(day) for day in {day for _, day, symbols, _ in needs if symbols}}
        valid_sessions = [session for session in sessions.values() if session is not None]
        local_closes = {}
        us_history = {}
        raw_history = {}
        if valid_sessions:
            needed_symbols = {symbol for _, _, symbols, _ in needs for symbol in symbols}
            local_closes = self.repo.get_closes_in_range(needed_symbols, min(valid_sessions), max(valid_sessions))
            fetch_symbols = sorted({
                symbol
                for aid, day, symbols, _ in needs
                for symbol in symbols
                if sessions.get(day) is not None
                and not self._has_drawdown_close(local_closes, symbol, sessions[day])
                and not self._drawdown_requires_raw(aid, symbol, day, split_dates)
            })
            if fetch_symbols:
                latest_session = completed_us_session(as_of_date) or max(valid_sessions)
                us_history = get_us_portfolio_history(
                    fetch_symbols, as_of_date - timedelta(days=repair_days + 7), latest_session,
                )
            raw_needs = [
                (symbol, sessions[day]) for aid, day, symbols, _ in needs for symbol in symbols
                if sessions.get(day) is not None and self._drawdown_requires_raw(aid, symbol, day, split_dates)
            ]
            if raw_needs:
                raw_symbols = sorted({symbol for symbol, _ in raw_needs})[:_MAX_RAW_DRAWDOWN_SYMBOLS]
                raw_dates = [session for symbol, session in raw_needs if symbol in raw_symbols]
                raw_history = get_us_portfolio_raw_history(
                    raw_symbols, min(raw_dates), max(raw_dates), wait_seconds=0.4,
                ).closes

        replays = 0
        for aid, day, symbols, repair in needs:
            session = sessions.get(day)
            requires_raw = {symbol for symbol in symbols if self._drawdown_requires_raw(aid, symbol, day, split_dates)}
            if requires_raw and (session is None or any(
                not self._has_drawdown_close(raw_history, symbol, session) for symbol in requires_raw
            )):
                split_gaps.add((aid, day.isoformat()))
                continue
            prices = {}
            if session is not None:
                for symbol in symbols:
                    source = raw_history if symbol in requires_raw else us_history
                    provider = _RAW_DRAWDOWN_SOURCE if symbol in requires_raw else "yfinance"
                    if self._has_drawdown_close(source, symbol, session):
                        prices[symbol] = UsPortfolioPrice(source[symbol][session], session, "history_close", provider, False)
            if repair and not all(
                symbol in prices or (session is not None and self._has_drawdown_close(local_closes, symbol, session))
                for symbol in symbols
            ):
                continue
            self.portfolio_service.get_portfolio_snapshot(
                account_id=aid,
                as_of=day,
                cost_method=cost_method,
                include_realtime=False,
                historical_us_prices=prices,
                snapshot_only=True,
            )
            split_gaps.discard((aid, day.isoformat()))
            replays += 1
            if replays >= _MAX_DRAWDOWN_REPLAYS:
                break
        return {day for _, day in split_gaps}

    @staticmethod
    def _drawdown_split_dates(events: Dict[int, PortfolioReplayEvents]) -> Dict[Tuple[int, str], date]:
        dates: Dict[Tuple[int, str], date] = {}
        for account_id, account in events.items():
            for action in (*account.actions, *account.later_splits):
                if action.market != "us" or action.action_type != "split_adjustment" or action.split_ratio == 1:
                    continue
                if symbol := alpaca_volume_symbol(action.symbol):
                    key = account_id, symbol
                    dates[key] = max(dates.get(key, date.min), action.effective_date)
        return dates

    @staticmethod
    def _drawdown_requires_raw(account_id: int, symbol: str, day: date, splits: Dict[Tuple[int, str], date]) -> bool:
        normalized = alpaca_volume_symbol(symbol) if splits and isinstance(symbol, str) else None
        return normalized is not None and day < splits.get((account_id, normalized), date.min)

    @classmethod
    def _drawdown_split_price_missing(
        cls, position: Dict[str, Any], account_id: int, day: date, splits: Dict[Tuple[int, str], date],
    ) -> bool:
        if position.get("market") != "us" or not cls._drawdown_requires_raw(account_id, position.get("symbol") or "", day, splits):
            return False
        return (
            position.get("price_provider") != _RAW_DRAWDOWN_SOURCE or position.get("price_date") != day.isoformat()
            or cls._drawdown_price_missing(position)
        )

    @staticmethod
    def _has_drawdown_close(closes: Dict[str, Dict[date, float]], symbol: str, session: date) -> bool:
        return 0 < closes.get(symbol, {}).get(session, 0.0) < float("inf")

    @staticmethod
    def _drawdown_snapshot_payload(row: Any) -> Optional[Dict[str, Any]]:
        raw = getattr(row, "payload", None)
        try:
            payload = json.loads(raw) if isinstance(raw, str) and raw else {}
        except ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        positions = payload.get("positions", [])
        if not isinstance(positions, list) or any(not isinstance(position, dict) for position in positions):
            return None
        return payload

    @staticmethod
    def _drawdown_price_missing(position: Dict[str, Any]) -> bool:
        return position.get("price_available") is False or (
            position.get("market") == "us"
            and (position.get("price_stale") is True or position.get("price_source") == "realtime_quote")
        )

    def _resolve_backfill_start_date(
        self,
        *,
        account_id: Optional[int],
        as_of_date: date,
        lookback_days: int,
    ) -> date:
        window_start = as_of_date - timedelta(days=lookback_days)
        if account_id is not None:
            first_activity = self.repo.get_first_activity_date(account_id=account_id, as_of=as_of_date)
            return max(window_start, first_activity or as_of_date)

        first_activity_candidates: List[date] = []
        for account in self.repo.list_accounts(include_inactive=False):
            first_activity = self.repo.get_first_activity_date(account_id=int(account.id), as_of=as_of_date)
            if first_activity is not None:
                first_activity_candidates.append(first_activity)
        if not first_activity_candidates:
            return as_of_date
        return max(window_start, min(first_activity_candidates))

    def _build_concentration(self, snapshot: Dict[str, Any], threshold_pct: float, *, as_of_date: date) -> Dict[str, Any]:
        total_mv = float(snapshot.get("total_market_value", 0.0) or 0.0)
        currency = snapshot.get("currency") or "CNY"
        exposure_by_symbol: Dict[str, float] = {}
        coverage_complete = not bool(snapshot.get("fx_stale")) and "fx_rates_missing" not in (
            snapshot.get("limitations") or []
        )
        position_count = 0
        for account in snapshot.get("accounts", []):
            for pos in account.get("positions", []):
                position_count += 1
                symbol = str(pos.get("symbol") or "").strip().upper()
                if not symbol or pos.get("price_available") is False or pos.get("fx_available") is False:
                    coverage_complete = False
                    continue
                if pos.get("price_stale") or pos.get("fx_stale"):
                    coverage_complete = False
                market_value = float(pos.get("market_value_base") or 0.0)
                if not isfinite(market_value) or market_value <= 0:
                    coverage_complete = False
                    continue
                valuation_currency = str(pos.get("valuation_currency") or account.get("base_currency") or "CNY")
                converted, stale, source = self.portfolio_service.convert_amount(
                    amount=market_value,
                    from_currency=valuation_currency,
                    to_currency=currency,
                    as_of_date=as_of_date,
                )
                if stale or source == "missing_rate":
                    coverage_complete = False
                if source == "missing_rate" or not isfinite(converted) or converted <= 0:
                    coverage_complete = False
                    continue
                exposure_by_symbol[symbol] = exposure_by_symbol.get(symbol, 0.0) + converted

        coverage_complete = coverage_complete and position_count > 0 and isfinite(total_mv) and total_mv > 0
        rows = []
        for symbol, exposure in exposure_by_symbol.items():
            weight = (exposure / total_mv * 100.0) if total_mv > 0 else 0.0
            rows.append(
                {
                    "symbol": symbol,
                    "market_value_base": round(exposure, 6),
                    "weight_pct": round(weight, 4),
                    "is_alert": bool(coverage_complete and weight >= threshold_pct),
                }
            )
        rows.sort(key=lambda item: item["market_value_base"], reverse=True)

        top_weight = rows[0]["weight_pct"] if rows else 0.0
        return {
            "total_market_value": round(total_mv, 6),
            "top_weight_pct": round(float(top_weight), 4),
            "alert": bool(coverage_complete and top_weight >= threshold_pct),
            "coverage_complete": coverage_complete,
            "unavailable_reason": None if coverage_complete else (
                "incomplete_valuation" if position_count else "no_positions"
            ),
            "top_positions": rows[:10],
        }

    def _build_sector_concentration(
        self,
        snapshot: Dict[str, Any],
        threshold_pct: float,
        *,
        as_of_date: date,
    ) -> Dict[str, Any]:
        total_mv = float(snapshot.get("total_market_value", 0.0) or 0.0)
        currency = snapshot.get("currency") or "CNY"
        sector_exposure: Dict[str, float] = {}
        sector_symbols: Dict[str, set] = {}
        coverage = {
            "classified_count": 0,
            "unclassified_count": 0,
            "failed_count": 0,
            "unsupported_count": 0,
            "pending_count": 0,
        }
        errors: List[str] = []
        board_cache: Dict[Tuple[str, str], str] = {}
        sources: set[str] = set()
        valuation_complete = not bool(snapshot.get("fx_stale")) and "fx_rates_missing" not in (
            snapshot.get("limitations") or []
        )
        us_symbols = [
            str(pos.get("symbol") or "").strip().upper()
            for account in snapshot.get("accounts", [])
            for pos in account.get("positions", [])
            if str(pos.get("market") or account.get("market") or "").strip().lower() == "us"
            and pos.get("symbol")
        ]
        us_sectors = get_us_portfolio_sectors(us_symbols) if us_symbols else {}

        for account in snapshot.get("accounts", []):
            for pos in account.get("positions", []):
                symbol = str(pos.get("symbol") or "").strip().upper()
                market = str(pos.get("market") or account.get("market") or "").strip().lower()
                if not symbol:
                    valuation_complete = False
                    continue

                market_value = float(pos.get("market_value_base") or 0.0)
                valuation_currency = str(pos.get("valuation_currency") or account.get("base_currency") or "CNY")
                converted, stale, source = self.portfolio_service.convert_amount(
                    amount=market_value,
                    from_currency=valuation_currency,
                    to_currency=currency,
                    as_of_date=as_of_date,
                )

                sector = self._resolve_primary_sector(
                    symbol=symbol,
                    market=market,
                    board_cache=board_cache,
                    coverage=coverage,
                    errors=errors,
                    us_sectors=us_sectors,
                )
                if stale or pos.get("price_stale") or pos.get("fx_stale"):
                    valuation_complete = False
                if (
                    pos.get("price_available") is False or pos.get("fx_available") is False
                    or source == "missing_rate" or not isfinite(converted) or converted <= 0
                ):
                    valuation_complete = False
                    continue
                sector_exposure[sector] = sector_exposure.get(sector, 0.0) + converted
                sector_symbols.setdefault(sector, set()).add(symbol)
                if sector != "UNCLASSIFIED":
                    sources.add("yfinance" if market == "us" else "a_share_board_membership")

        coverage_complete = valuation_complete and bool(sector_exposure) and coverage["unclassified_count"] == 0
        coverage_complete = coverage_complete and isfinite(total_mv) and total_mv > 0
        rows = []
        for sector, exposure in sector_exposure.items():
            weight = (exposure / total_mv * 100.0) if total_mv > 0 else 0.0
            rows.append(
                {
                    "sector": sector,
                    "market_value_base": round(exposure, 6),
                    "weight_pct": round(weight, 4),
                    "symbol_count": len(sector_symbols.get(sector, set())),
                    "is_alert": bool(coverage_complete and weight >= threshold_pct),
                }
            )
        rows.sort(key=lambda item: item["market_value_base"], reverse=True)
        top_weight = rows[0]["weight_pct"] if rows else 0.0

        return {
            "total_market_value": round(total_mv, 6),
            "top_weight_pct": round(float(top_weight), 4),
            "alert": bool(coverage_complete and top_weight >= threshold_pct),
            "coverage_complete": coverage_complete,
            "top_sectors": rows[:10],
            "coverage": coverage,
            "classified_market_value_pct": round(
                100 * sum(exposure for sector, exposure in sector_exposure.items() if sector != "UNCLASSIFIED") / total_mv,
                4,
            ) if total_mv > 0 else None,
            "sources": sorted(sources),
            "errors": errors[:20],
        }

    def _resolve_primary_sector(
        self,
        *,
        symbol: str,
        market: str,
        board_cache: Dict[Tuple[str, str], str],
        coverage: Dict[str, int],
        errors: List[str],
        us_sectors: Dict[str, UsSector],
    ) -> str:
        cache_key = (symbol, market)
        if cache_key in board_cache:
            return board_cache[cache_key]

        if market == "us":
            profile = us_sectors.get(symbol)
            if profile and profile.status == "available" and profile.name:
                coverage["classified_count"] += 1
                board_cache[cache_key] = profile.name
                return profile.name
            if profile and profile.status in {"failed", "unsupported", "pending"}:
                coverage[f"{profile.status}_count"] += 1
            coverage["unclassified_count"] += 1
            board_cache[cache_key] = "UNCLASSIFIED"
            return board_cache[cache_key]

        if market != "cn":
            coverage["unclassified_count"] += 1
            coverage["unsupported_count"] += 1
            board_cache[cache_key] = "UNCLASSIFIED"
            return board_cache[cache_key]

        try:
            boards = self._fetch_belong_boards(symbol)
            sector_name = self._pick_primary_board_name(boards)
            if sector_name:
                coverage["classified_count"] += 1
                board_cache[cache_key] = sector_name
                return board_cache[cache_key]
        except Exception as exc:
            coverage["failed_count"] += 1
            errors.append(f"{symbol}: {exc}")

        coverage["unclassified_count"] += 1
        board_cache[cache_key] = "UNCLASSIFIED"
        return board_cache[cache_key]

    @classmethod
    def clear_belong_boards_cache_for_tests(cls) -> None:
        with cls._belong_boards_cache_lock:
            cls._belong_boards_cache.clear()

    def _fetch_belong_boards(self, symbol: str) -> List[Dict[str, Any]]:
        cls = self.__class__
        now = time.monotonic()
        with cls._belong_boards_cache_lock:
            cached = cls._belong_boards_cache.get(symbol)
        if cached and cached[0] > now:
            return [dict(item) for item in cached[1]]

        manager = self._get_data_manager()
        if manager is None:
            return []
        result = manager.get_belong_boards(symbol)
        if not isinstance(result, list):
            return []
        if result:
            # Empty or failed lookups are not cached, so the next request retries them.
            expires_at = time.monotonic() + cls._BELONG_BOARDS_CACHE_TTL_SECONDS
            with cls._belong_boards_cache_lock:
                for key in [key for key, value in cls._belong_boards_cache.items() if value[0] <= now]:
                    cls._belong_boards_cache.pop(key, None)
                cls._belong_boards_cache[symbol] = (
                    expires_at,
                    [dict(item) for item in result if isinstance(item, dict)],
                )
        return result

    @staticmethod
    def _pick_primary_board_name(boards: List[Dict[str, Any]]) -> Optional[str]:
        if not boards:
            return None

        preferred: Optional[str] = None
        fallback: Optional[str] = None
        for item in boards:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            if fallback is None:
                fallback = name
            type_text = str(item.get("type") or "").strip().lower()
            if "行业" in type_text or "industry" in type_text:
                preferred = name
                break
        return preferred or fallback

    def _get_data_manager(self):
        if self._data_manager is not None:
            return self._data_manager
        if self._data_manager_init_error:
            return None
        try:
            from data_provider import DataFetcherManager

            self._data_manager = DataFetcherManager()
            return self._data_manager
        except Exception as exc:  # pragma: no cover - fail-open initialization
            self._data_manager_init_error = str(exc)
            return None

    def _build_drawdown(
        self,
        *,
        account_id: Optional[int],
        as_of_date: date,
        cost_method: str,
        threshold_pct: float,
        lookback_days: int,
        currency: str = "CNY",
        us_only: bool = False,
        split_dates: Optional[Dict[Tuple[int, str], date]] = None,
        split_gaps: Optional[set[str]] = None,
    ) -> Dict[str, Any]:
        rows = self.repo.list_daily_snapshots_for_risk(
            as_of=as_of_date,
            cost_method=cost_method,
            account_id=account_id,
            lookback_days=lookback_days,
        )
        expected_accounts = {account_id} if account_id is not None else {
            int(account.id) for account in self.repo.list_accounts(include_inactive=False)
        }
        grouped: Dict[str, float] = {}
        accounts_by_date: Dict[str, set[int]] = {}
        missing_price_dates: set[str] = set()
        missing_fx_dates: set[str] = set()
        stale_fx_dates: set[str] = set()
        split_dates = split_dates or {}
        split_gaps = set(split_gaps or ())
        us_session_dates: Dict[date, Optional[date]] = {}
        for row in rows:
            key = row.snapshot_date.isoformat()
            if us_only:
                if row.snapshot_date not in us_session_dates:
                    us_session_dates[row.snapshot_date] = completed_us_session(row.snapshot_date)
                if us_session_dates[row.snapshot_date] != row.snapshot_date:
                    continue
            accounts_by_date.setdefault(key, set()).add(int(row.account_id))
            payload = self._drawdown_snapshot_payload(row)
            if payload is None:
                missing_price_dates.add(key)
                continue
            positions = payload.get("positions", [])
            if any(self._drawdown_split_price_missing(pos, int(row.account_id), row.snapshot_date, split_dates) for pos in positions):
                split_gaps.add(key)
            converted, stale, source = self.portfolio_service.convert_amount(
                amount=float(row.total_equity or 0.0),
                from_currency=str(row.base_currency or "CNY"),
                to_currency=currency,
                as_of_date=row.snapshot_date,
            )
            if any(self._drawdown_price_missing(pos) for pos in positions) or not isfinite(converted):
                missing_price_dates.add(key)
            if (
                source == "missing_rate" or "fx_rates_missing" in (payload.get("limitations") or [])
                or any(pos.get("fx_available") is False for pos in positions)
            ):
                missing_fx_dates.add(key)
            if stale or bool(row.fx_stale):
                stale_fx_dates.add(key)
            grouped[key] = grouped.get(key, 0.0) + converted

        missing_price_dates.update(split_gaps)
        excluded = missing_price_dates | missing_fx_dates
        series = sorted(
            (key, value) for key, value in grouped.items()
            if key not in excluded and accounts_by_date[key] == expected_accounts
        )

        stale_flag = any(key in stale_fx_dates for key, _ in series)
        unavailable_reason = None
        if split_gaps:
            unavailable_reason = "missing_prices"
        elif not rows:
            unavailable_reason = "no_history"
        elif len(series) < 2:
            if missing_fx_dates:
                unavailable_reason = "missing_fx"
            elif missing_price_dates:
                unavailable_reason = "missing_prices"
            else:
                unavailable_reason = "insufficient_points"
        elif stale_flag:
            unavailable_reason = "stale_fx"

        max_drawdown = current_drawdown = 0.0
        if unavailable_reason is None:
            flows, missing_flow_fx, stale_flow_fx = self._drawdown_cash_flows(series, expected_accounts, currency)
            missing_fx_dates.update(missing_flow_fx)
            if missing_flow_fx:
                unavailable_reason = "missing_fx"
            elif stale_flow_fx:
                stale_flag = True
                unavailable_reason = "stale_fx"
            else:
                max_drawdown, current_drawdown, unavailable_reason = self._cashflow_adjusted_drawdown(series, flows)

        return {
            "series_points": len(series),
            "max_drawdown_pct": round(max_drawdown, 4),
            "current_drawdown_pct": round(current_drawdown, 4),
            "alert": unavailable_reason is None and max_drawdown >= threshold_pct,
            "fx_stale": stale_flag,
            "unavailable_reason": unavailable_reason,
            "method": "cashflow_adjusted_end_of_period",
            "first_snapshot_date": series[0][0] if series else None,
            "latest_snapshot_date": series[-1][0] if series else None,
            "excluded_missing_price_dates": len(missing_price_dates),
            "excluded_missing_fx_dates": len(missing_fx_dates),
        }

    def _drawdown_cash_flows(
        self, series: List[Tuple[str, float]], account_ids: set[int], currency: str,
    ) -> Tuple[Dict[str, float], set[str], set[str]]:
        dates = [date.fromisoformat(key) for key, _ in series]
        events = self.repo.list_cash_ledger_window(account_ids, dates[0], dates[-1])
        # Same-day same-currency transfers within the selected scope net to zero.
        net_by_date_currency: Dict[Tuple[date, str], float] = defaultdict(float)
        for event in events:
            sign = 1 if event.direction == "in" else -1
            net_by_date_currency[event.event_date, event.currency] += sign * float(event.amount)

        flows: Dict[str, float] = defaultdict(float)
        missing_fx: set[str] = set()
        stale_fx: set[str] = set()
        slot = 1
        for (event_date, event_currency), amount in sorted(net_by_date_currency.items()):
            if abs(amount) <= _EQUITY_EPSILON:
                continue
            while dates[slot] < event_date:
                slot += 1
            key = series[slot][0]
            converted, stale, source = self.portfolio_service.convert_amount(
                amount=amount, from_currency=event_currency, to_currency=currency, as_of_date=event_date,
            )
            if source == "missing_rate" or not isfinite(converted):
                missing_fx.add(key)
            elif stale:
                stale_fx.add(key)
            else:
                flows[key] += converted
        return flows, missing_fx, stale_fx

    @staticmethod
    def _cashflow_adjusted_drawdown(
        series: List[Tuple[str, float]], flows: Dict[str, float],
    ) -> Tuple[float, float, Optional[str]]:
        # Cash ledger dates have no intraday ordering. Treat flows as occurring
        # at the end of each interval and chain returns against prior equity.
        relative_to_peak = 1.0
        max_drawdown = current_drawdown = 0.0
        computed = False
        for index in range(1, len(series)):
            previous_equity = series[index - 1][1]
            key, equity = series[index]
            flow = flows.get(key, 0.0)
            if previous_equity < -_EQUITY_EPSILON:
                return 0.0, 0.0, "nonpositive_equity"
            if previous_equity <= _EQUITY_EPSILON:
                if abs(equity - flow) > _EQUITY_EPSILON or equity < -_EQUITY_EPSILON:
                    return 0.0, 0.0, "nonpositive_equity"
                # A contribution to an empty account establishes a new base.
                continue
            factor = max(0.0, (equity - flow) / previous_equity)
            if not isfinite(factor):
                return 0.0, 0.0, "nonpositive_equity"
            relative_to_peak = min(1.0, relative_to_peak * factor)
            current_drawdown = (1.0 - relative_to_peak) * 100.0
            max_drawdown = max(max_drawdown, current_drawdown)
            computed = True
        if not computed:
            return 0.0, 0.0, "nonpositive_equity"
        return max_drawdown, current_drawdown, None

    @staticmethod
    def _build_stop_loss(snapshot: Dict[str, Any], thresholds: Dict[str, Any]) -> Dict[str, Any]:
        stop_loss_pct = float(thresholds["stop_loss_alert_pct"])
        near_ratio = float(thresholds["stop_loss_near_ratio"])
        near_threshold = stop_loss_pct * near_ratio

        warnings: List[Dict[str, Any]] = []
        evaluated_count = 0
        unavailable_count = 0
        for account in snapshot.get("accounts", []):
            for pos in account.get("positions", []):
                try:
                    avg_cost = float(pos.get("avg_cost") or 0.0)
                    last_price = float(pos.get("last_price") or 0.0)
                except (TypeError, ValueError, OverflowError):
                    unavailable_count += 1
                    continue
                price_currency = pos.get("price_currency") or pos.get("currency")
                if (
                    pos.get("price_available") is False or pos.get("price_stale") is True
                    or price_currency != pos.get("currency")
                    or not isfinite(avg_cost) or avg_cost <= 0 or not isfinite(last_price) or last_price <= 0
                ):
                    unavailable_count += 1
                    continue
                evaluated_count += 1
                loss_pct = max(0.0, (avg_cost - last_price) / avg_cost * 100.0)
                if loss_pct < near_threshold:
                    continue
                warnings.append(
                    {
                        "account_id": account.get("account_id"),
                        "symbol": pos.get("symbol"),
                        "avg_cost": round(avg_cost, 8),
                        "last_price": round(last_price, 8),
                        "loss_pct": round(loss_pct, 4),
                        "near_threshold_pct": round(near_threshold, 4),
                        "is_triggered": bool(loss_pct >= stop_loss_pct),
                    }
                )

        warnings.sort(key=lambda item: item["loss_pct"], reverse=True)
        return {
            "near_alert": len(warnings) > 0,
            "triggered_count": sum(1 for item in warnings if item["is_triggered"]),
            "near_count": len(warnings),
            "evaluated_count": evaluated_count,
            "unavailable_count": unavailable_count,
            "items": warnings[:20],
        }
