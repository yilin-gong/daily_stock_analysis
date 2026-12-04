"""Recent provider successes from saved stock analysis runs, without active probes."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import case, func, select, true
from sqlalchemy.exc import SQLAlchemyError

from data_provider.us_index_mapping import is_us_index_code
from src.services.stock_list_parser import ParseStatus, parse_analysis_target
from src.storage import AnalysisHistory, DatabaseManager, get_db

logger = logging.getLogger(__name__)

_LOOKBACK = timedelta(days=14)
_REPORT_LIMIT = 64
_RUN_LIMIT = 80
_SNAPSHOT_LIMIT = 262_144
_EXCHANGE_MARKETS = {
    "SH": "cn", "SS": "cn", "SZ": "cn", "BJ": "cn", "HK": "hk", "US": "us",
    "T": "jp", "KS": "kr", "KQ": "kr", "TW": "tw", "TWO": "tw",
}
_OPERATIONS = {
    ("daily_data", "get_daily_data"): "kline.daily",
    ("realtime_quote", "get_realtime_quote"): "quote.realtime",
    ("news_search", "search_stock_news"): "news.events",
}
_STOCK_PROVIDERS = frozenset({
    "akshare", "alphavantage", "baostock", "efinance", "finnhub", "futu", "longbridge",
    "pytdx", "tencent", "tickflow", "tickplus", "tushare", "yfinance",
})
_NEWS_PROVIDERS = frozenset({"anspire", "bocha", "brave", "codex_web", "finnhub", "minimax", "searxng", "serpapi", "tavily"})


@dataclass(frozen=True)
class DataCenterObservation:
    """Successful retrieval, independent of current readiness or data freshness."""

    provider: str
    last_success: str
    status: Literal["ok"] = "ok"


def _successful_run_query(start_local: datetime, end_local: datetime):
    # Limit the indexed report scan before opening the JSON. Select only the
    # fixed diagnostic fields below, never the report or free-text errors.
    reports = (
        select(AnalysisHistory.code, AnalysisHistory.context_snapshot)
        .where(AnalysisHistory.created_at.between(start_local, end_local))
        .order_by(AnalysisHistory.created_at.desc(), AnalysisHistory.id.desc())
        .limit(_REPORT_LIMIT)
        .subquery()
    )
    snapshot = case(
        (
            (func.length(reports.c.context_snapshot) <= _SNAPSHOT_LIMIT)
            & (func.json_valid(reports.c.context_snapshot) == 1),
            reports.c.context_snapshot,
        ),
        else_="{}",
    )
    runs_path = "$.diagnostics.provider_runs"
    run_array = case(
        (func.json_type(snapshot, runs_path) == "array", func.json_extract(snapshot, runs_path)),
        else_="[]",
    )
    runs = func.json_each(run_array).table_valued("key", "type", "value")
    run = case((runs.c.type == "object", runs.c.value), else_="{}")
    return (
        select(
            reports.c.code,
            func.json_extract(snapshot, "$.diagnostics.stock_code"),
            func.json_extract(snapshot, "$.market_phase_summary.market"),
            func.json_extract(run, "$.data_type"),
            func.json_extract(run, "$.operation"),
            func.json_extract(run, "$.provider"),
            func.json_extract(run, "$.created_at"),
        )
        .select_from(reports.join(runs, true()))
        .where(
            runs.c.key < _RUN_LIMIT,
            func.json_type(run, "$.success") == "true",
            func.coalesce(func.json_type(run, "$.cache_hit"), "null") != "true",
            func.json_type(run, "$.record_count") == "integer",
            func.json_extract(run, "$.record_count") > 0,
        )
    )


def _report_market(code: object, diagnostic_code: object, recorded_market: object) -> str | None:
    if not isinstance(code, str) or (diagnostic_code is not None and not isinstance(diagnostic_code, str)):
        return None
    if is_us_index_code(code):
        return None
    target = parse_analysis_target(code)
    market = _EXCHANGE_MARKETS.get(target.exchange)
    if target.asset_type != ParseStatus.STOCK or market is None:
        return None
    if diagnostic_code is not None and parse_analysis_target(diagnostic_code).canonical_id != target.canonical_id:
        return None
    if isinstance(recorded_market, str) and recorded_market in _EXCHANGE_MARKETS.values() and recorded_market != market:
        return None
    return market


def _observed_provider(dataset: str, name: object) -> str | None:
    if not isinstance(name, str):
        return None
    token = name.strip().casefold()
    if dataset == "news.events":
        return token if token in _NEWS_PROVIDERS else None
    token = token.removesuffix("fetcher")
    return token if token in _STOCK_PROVIDERS else None


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or "T" not in value or len(value) > 40:
        return None
    try:
        # Historic diagnostics used the server's naive local clock. Do not
        # interpret that wall time as the reporting market's time zone.
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def load_data_center_observations(
    db_manager: DatabaseManager | None = None,
    *,
    now: datetime | None = None,
) -> dict[tuple[str, str], DataCenterObservation]:
    """Return the latest observed success per (dataset, market), when verifiable."""
    clock = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start = clock - _LOOKBACK
    query = _successful_run_query(
        start.astimezone().replace(tzinfo=None),
        clock.astimezone().replace(tzinfo=None),
    )
    observations: dict[tuple[str, str], DataCenterObservation] = {}
    latest: dict[tuple[str, str], datetime] = {}
    markets: dict[tuple[object, object, object], str | None] = {}
    try:
        with (db_manager or get_db()).get_session() as session:
            for code, diagnostic_code, recorded_market, data_type, operation, name, created_at in session.execute(query):
                if not isinstance(data_type, str) or not isinstance(operation, str):
                    continue
                dataset = _OPERATIONS.get((data_type, operation))
                if dataset is None:
                    continue
                provider = _observed_provider(dataset, name)
                timestamp = _timestamp(created_at)
                if provider is None or timestamp is None or not start <= timestamp <= clock:
                    continue
                market_key = (code, diagnostic_code, recorded_market)
                if market_key not in markets:
                    markets[market_key] = _report_market(*market_key)
                market = markets[market_key]
                if market is None:
                    continue
                key = (dataset, market)
                if key not in latest or timestamp > latest[key]:
                    latest[key] = timestamp
                    observations[key] = DataCenterObservation(provider, timestamp.isoformat())
    except (SQLAlchemyError, RuntimeError):
        logger.debug("Persisted data center observations are unavailable")
        return {}
    return observations
