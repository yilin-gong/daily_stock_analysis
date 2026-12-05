"""Bind stored decision observations to positions in one portfolio snapshot."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import logging
from typing import Any, Iterator, Literal
from zoneinfo import ZoneInfo

from data_provider.us_index_mapping import is_us_stock_code
from src.core.trading_calendar import MARKET_TIMEZONE
from src.repositories.decision_signal_repo import DecisionSignalRepository
from src.schemas.decision_profile import VALID_DECISION_PROFILES
from src.services.decision_signal_service import DECISION_ACTIONS, DecisionSignalService
from src.services.decision_signal_summary import SUMMARY_FIELDS, summarize_decision_signal
from src.storage import DecisionSignalRecord


logger = logging.getLogger(__name__)
SignalIdentity = tuple[str, str]
SignalState = Literal["active", "historical", "none", "unavailable"]


@dataclass(frozen=True)
class PositionSignal:
    state: SignalState
    item: dict[str, Any] | None = None
    active_at_cutoff: bool = False


def portfolio_signal_identity(market: Any, symbol: Any) -> SignalIdentity | None:
    market = str(market or "").strip().lower()
    if market not in MARKET_TIMEZONE or not str(symbol or "").strip():
        return None
    code = DecisionSignalService.normalize_stock_code_for_signal(symbol, market=market)
    if market == "us":
        us_code = code.removesuffix(".US").replace("-", ".")
        if is_us_stock_code(us_code):
            code = us_code
    return market, code


def list_signal_positions(snapshot: dict[str, Any]) -> Iterator[tuple[int | None, dict[str, Any], SignalIdentity | None]]:
    for account in snapshot.get("accounts", []):
        for position in account.get("positions", []):
            identity = portfolio_signal_identity(position.get("market") or account.get("market"), position.get("symbol"))
            yield account.get("account_id"), position, identity


def _lookup_codes(market: str, code: str) -> set[str]:
    if market == "us" and is_us_stock_code(code):
        dashed = code.replace(".", "-")
        return {code, dashed, f"{code}.US", f"{dashed}.US"}
    return {code}


def _utc(stamp: datetime | None) -> datetime | None:
    if stamp is None:
        return None
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _active_at(row: DecisionSignalRecord, cutoff: datetime) -> bool:
    expires = _utc(row.expires_at)
    # A terminal record can still be shown as historical advice. Its exact
    # status before the latest lifecycle transition is not recorded.
    return row.created_at is not None and row.status == "active" and (expires is None or expires > cutoff)


class PortfolioSignalService:
    def __init__(self, repo: DecisionSignalRepository | None = None):
        self.repo = repo or DecisionSignalRepository()

    def latest(
        self, identities: set[SignalIdentity], *, as_of: date | None,
    ) -> dict[SignalIdentity, PositionSignal]:
        if not identities:
            return {}
        now = datetime.now(timezone.utc)
        codes_by_market: dict[str, set[str]] = defaultdict(set)
        cutoff_by_market: dict[str, datetime] = {}
        current_markets = set()
        for market, code in identities:
            codes_by_market[market].update(_lookup_codes(market, code))
            if market not in cutoff_by_market:
                market_tz = ZoneInfo(MARKET_TIMEZONE[market])
                today = now.astimezone(market_tz).date()
                if as_of is None or as_of == today:
                    current_markets.add(market)
                if as_of is None or as_of >= today:
                    cutoff_by_market[market] = now
                else:
                    end = datetime.combine(as_of + timedelta(days=1), time.min, tzinfo=market_tz)
                    cutoff_by_market[market] = end.astimezone(timezone.utc) - timedelta(microseconds=1)

        rows = self.repo.get_latest_observations(
            codes_by_market=codes_by_market,
            cutoff_by_market=cutoff_by_market,
            undated_markets=current_markets,
        )
        latest: dict[SignalIdentity, tuple[tuple[datetime, int], DecisionSignalRecord]] = {}
        for row in rows:
            identity = portfolio_signal_identity(row.market, row.stock_code)
            if identity not in identities:
                continue
            sort_key = (_utc(row.created_at) or datetime.min.replace(tzinfo=timezone.utc), row.id)
            if identity not in latest or sort_key > latest[identity][0]:
                latest[identity] = (sort_key, row)

        signals: dict[SignalIdentity, PositionSignal] = {}
        for identity, (_, row) in latest.items():
            # A deliberately archived latest signal must not bring back a previous one.
            if row.status == "archived":
                continue
            if row.action not in DECISION_ACTIONS:
                signals[identity] = PositionSignal("unavailable")
                continue
            fields = {field: getattr(row, field) for field in SUMMARY_FIELDS}
            fields["stock_code"] = identity[1]
            for field in ("created_at", "expires_at"):
                stamp = _utc(fields[field])
                fields[field] = stamp.isoformat() if stamp else None
            summary = summarize_decision_signal(fields)
            if not summary:
                continue
            if row.decision_profile in VALID_DECISION_PROFILES:
                summary["decision_profile"] = row.decision_profile
            market = identity[0]
            active = _active_at(row, cutoff_by_market[market])
            signals[identity] = PositionSignal("active" if active and market in current_markets else "historical", summary, active)
        return signals

    def attach(self, snapshot: dict[str, Any], *, as_of: date | None = None) -> None:
        positions = list(list_signal_positions(snapshot))
        if not positions:
            return
        identities = {identity for _, _, identity in positions if identity is not None}
        try:
            signals = self.latest(identities, as_of=as_of)
        except Exception as error:
            logger.warning("Portfolio holding signals unavailable (%s)", type(error).__name__)
            signals = {identity: PositionSignal("unavailable") for identity in identities}
        report_advice = self._report_advice([signal.item for signal in signals.values() if signal.item is not None])
        for _, position, identity in positions:
            resolved = signals.get(identity, PositionSignal("none")) if identity is not None else PositionSignal("unavailable")
            position["decision_signal_state"] = resolved.state
            item = resolved.item
            if item and item.get("source_type") in {"analysis", "agent"} and item["id"] not in report_advice:
                item = {key: value for key, value in item.items() if key != "source_report_id"}
            position["decision_signal"] = item
            position["holding_advice"] = report_advice.get(item["id"]) if item else None

    def _report_advice(self, signals: list[dict[str, Any]]) -> dict[int, str | None]:
        if not signals:
            return {}
        try:
            from src.services.portfolio_holding_advice import load_portfolio_report_advice

            return load_portfolio_report_advice(signals, self.repo.db)
        except Exception as error:
            logger.warning("Portfolio holding report advice unavailable (%s)", type(error).__name__)
            return {}
