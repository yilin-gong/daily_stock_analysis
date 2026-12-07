"""Exact report scope and completed local bars for post-backtest reviews."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from src.core.trading_calendar import get_trading_dates, get_trading_session_close
from src.repositories.stock_repo import StockRepository
from src.services.stock_code_utils import DailyStockIdentity, resolve_daily_stock_identity
from src.services.stock_daily_window_resolver import StockDailyWindow, resolve_stock_daily_window


@dataclass(frozen=True)
class BacktestOutcomeScope:
    identity: DailyStockIdentity
    analysis_date: date
    anchor_date: date

    def matches(self, code: str, market: str | None = None) -> bool:
        if market is not None and market != self.identity.market:
            return False
        other = resolve_daily_stock_identity(code, market_hint=self.identity.market)
        return other is not None and (other.market, other.normalized_code) == (
            self.identity.market, self.identity.normalized_code,
        )


class ClosedOutcomeWindows:
    """Read each identical local market/code/anchor window once per backtest."""

    def __init__(self, stock_repo: StockRepository, *, as_of: datetime):
        self.stock_repo = stock_repo
        self.as_of = as_of
        self._sessions: dict[tuple[str, date], tuple[date, ...]] = {}
        self._windows: dict[tuple[DailyStockIdentity, date, int], StockDailyWindow | None] = {}

    def get(self, identity: DailyStockIdentity, anchor: date, days: int) -> StockDailyWindow | None:
        key = identity, anchor, days
        if key not in self._windows:
            self._windows[key] = self._load(identity, anchor, days)
        return self._windows[key]

    def _load(self, identity: DailyStockIdentity, anchor: date, days: int) -> StockDailyWindow | None:
        key = identity.market, anchor
        if key not in self._sessions:
            labels = get_trading_dates(identity.market, anchor, anchor + timedelta(days=35))
            self._sessions[key] = tuple(day.date() for day in labels[:11]) if labels is not None else ()
        sessions = self._sessions[key]
        if not 1 <= days <= 10 or len(sessions) <= days or sessions[0] != anchor:
            return None
        close = get_trading_session_close(identity.market, sessions[days])
        if close is None or close > self.as_of:
            return None
        selected = resolve_stock_daily_window(
            stock_repo=self.stock_repo,
            code_candidates=identity.code_candidates,
            expected_start_date=anchor,
            eval_window_days=days,
            expected_forward_dates=sessions[1:days + 1],
            require_completed_us_basis=identity.market == "us",
        )
        if selected is None or len(selected.forward_bars) != days:
            return None
        for bar in (selected.start_bar, *selected.forward_bars):
            observed = bar.updated_at
            if not isinstance(observed, datetime) or observed.astimezone() > self.as_of:
                return None
            if identity.market != "us":
                # An intraday bar cached on its session date stays partial even after close.
                bar_close = get_trading_session_close(identity.market, bar.date)
                if bar_close is None or observed.astimezone() < bar_close:
                    return None
        return selected
