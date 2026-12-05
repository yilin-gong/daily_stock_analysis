"""Recent provider successes from persisted analyses and watchlist quote refreshes."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from sys import float_info
from typing import Literal

from sqlalchemy import case, func, select, true
from sqlalchemy.exc import SQLAlchemyError

from data_provider.us_index_mapping import is_us_index_code, is_us_stock_code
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
    ("news_search", "search_comprehensive_intel"): "news.events",
}
_STOCK_PROVIDERS = frozenset({
    "akshare", "alphavantage", "baostock", "efinance", "finnhub", "futu", "longbridge",
    "pytdx", "stooq", "tencent", "tickflow", "tickplus", "tushare", "yfinance",
})
_NEWS_PROVIDERS = frozenset({
    "anspire", "bocha", "brave", "codex_web", "finnhub", "minimax", "searxng", "serpapi", "tavily",
    "yahoo_finance_rss",
})
_VOLUME_PROFILE_PROVIDERS = {"alpaca_sip": "alpaca", "akshare_eastmoney": "akshare"}


@dataclass(frozen=True)
class DataCenterObservation:
    """Successful retrieval, independent of current readiness or data freshness."""

    provider: str
    last_success: str
    status: Literal["ok"] = "ok"


@dataclass(frozen=True)
class DataCenterEvidence:
    """Latest recorded successes by (dataset, market) and (provider, market)."""

    datasets: dict[tuple[str, str], DataCenterObservation]
    providers: dict[tuple[str, str], DataCenterObservation]


def _recent_report_snapshots(start_local: datetime, end_local: datetime):
    # Limit the indexed report scan before opening the JSON. Select only the
    # fixed diagnostic fields below, never the report or free-text errors.
    reports = (
        select(AnalysisHistory.code, AnalysisHistory.created_at, AnalysisHistory.context_snapshot)
        .where(AnalysisHistory.created_at.between(start_local, end_local))
        .order_by(AnalysisHistory.created_at.desc(), AnalysisHistory.id.desc())
        .limit(_REPORT_LIMIT)
        .subquery()
    )
    return select(
        reports.c.code,
        reports.c.created_at,
        case(
            (
                (func.length(reports.c.context_snapshot) <= _SNAPSHOT_LIMIT)
                & (func.json_valid(reports.c.context_snapshot) == 1),
                reports.c.context_snapshot,
            ),
            else_="{}",
        ).label("snapshot"),
    ).subquery()


def _report_identity(reports):
    return (
        reports.c.code,
        func.json_extract(reports.c.snapshot, "$.diagnostics.stock_code"),
        func.json_extract(reports.c.snapshot, "$.market_phase_summary.market"),
    )


def _successful_run_query(reports):
    snapshot = reports.c.snapshot
    runs_path = "$.diagnostics.provider_runs"
    run_array = case(
        (func.json_type(snapshot, runs_path) == "array", func.json_extract(snapshot, runs_path)),
        else_="[]",
    )
    runs = func.json_each(run_array).table_valued("key", "type", "value")
    run = case((runs.c.type == "object", runs.c.value), else_="{}")
    return (
        select(
            *_report_identity(reports),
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


def _successful_volume_profile_query(reports):
    snapshot = reports.c.snapshot
    profile = "$.us_volume_profile"
    source = func.json_extract(snapshot, f"{profile}.source")
    total_volume = func.json_extract(snapshot, f"{profile}.total_volume")
    first_bin_volume = func.json_extract(snapshot, f"{profile}.bins[0].volume")
    return select(
        *_report_identity(reports),
        reports.c.created_at,
        source,
        func.json_extract(snapshot, f"{profile}.stock_code"),
        func.json_extract(snapshot, f"{profile}.window_start"),
        func.json_extract(snapshot, f"{profile}.window_end"),
        func.json_extract(snapshot, f"{profile}.retrieved_at"),
    ).where(
        source.in_(tuple(_VOLUME_PROFILE_PROVIDERS)),
        func.json_extract(snapshot, f"{profile}.status") == "available",
        func.json_type(snapshot, f"{profile}.session_count") == "integer",
        func.json_extract(snapshot, f"{profile}.session_count").between(1, 5),
        func.json_type(snapshot, f"{profile}.bar_count") == "integer",
        func.json_extract(snapshot, f"{profile}.bar_count").between(1, 2000),
        func.json_type(snapshot, f"{profile}.total_volume").in_(("integer", "real")),
        total_volume > 0,
        total_volume <= float_info.max,
        func.json_type(snapshot, f"{profile}.bins") == "array",
        func.json_type(snapshot, f"{profile}.bins[0]") == "object",
        func.json_type(snapshot, f"{profile}.bins[0].volume").in_(("integer", "real")),
        first_bin_volume > 0,
        first_bin_volume <= float_info.max,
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


def _profile_stock(code: object) -> str | None:
    if not isinstance(code, str) or not code.isascii():
        return None
    canonical = parse_analysis_target(code).canonical_id.upper()
    symbol = canonical.removesuffix(".US").replace("-", ".").replace("_", ".")
    return symbol if is_us_stock_code(symbol) else None


def _observed_provider(dataset: str, name: object) -> str | None:
    if not isinstance(name, str):
        return None
    token = name.strip().casefold()
    if dataset == "news.events":
        return token if token in _NEWS_PROVIDERS else None
    token = token.removesuffix("fetcher")
    return token if token in _STOCK_PROVIDERS else None


def _timestamp(value: object, *, require_timezone: bool = False) -> datetime | None:
    if not isinstance(value, str) or "T" not in value or len(value) > 40:
        return None
    try:
        # Historic diagnostics used the server's naive local clock. Do not
        # interpret that wall time as the reporting market's time zone.
        timestamp = datetime.fromisoformat(value)
        if require_timezone and timestamp.tzinfo is None:
            return None
        return timestamp.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def load_data_center_evidence(
    db_manager: DatabaseManager | None = None,
    *,
    now: datetime | None = None,
) -> DataCenterEvidence:
    """Read verified observations from the bounded report and watchlist snapshots."""
    clock = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start = clock - _LOOKBACK
    reports = _recent_report_snapshots(
        start.astimezone().replace(tzinfo=None),
        clock.astimezone().replace(tzinfo=None),
    )
    evidence = DataCenterEvidence(datasets={}, providers={})

    def record(dataset: str, market: str, provider: str, timestamp: datetime) -> None:
        observation = DataCenterObservation(provider, timestamp.isoformat())
        for observations, key in ((evidence.datasets, (dataset, market)), (evidence.providers, (provider, market))):
            previous = observations.get(key)
            if previous is None or observation.last_success > previous.last_success:
                observations[key] = observation

    try:
        database = db_manager if db_manager is not None else get_db()
        with database.get_session() as session:
            markets: dict[tuple[object, object, object], str | None] = {}
            runs = session.execute(_successful_run_query(reports))
            for code, diagnostic_code, recorded_market, data_type, operation, name, created_at in runs:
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
                if market is not None:
                    record(dataset, market, provider, timestamp)

            profiles = session.execute(_successful_volume_profile_query(reports))
            for profile in profiles:
                (
                    code, diagnostic_code, recorded_market, created_at, source, profile_code,
                    window_start, window_end, retrieved_at,
                ) = profile
                if _report_market(code, diagnostic_code, recorded_market) != "us":
                    continue
                stock = _profile_stock(code)
                if stock is None or stock != _profile_stock(profile_code):
                    continue
                report_time = created_at.astimezone(timezone.utc) if isinstance(created_at, datetime) else None
                timestamp = _timestamp(retrieved_at, require_timezone=True)
                first_bar = _timestamp(window_start, require_timezone=True)
                last_bar = _timestamp(window_end, require_timezone=True)
                if None in (first_bar, last_bar, timestamp, report_time):
                    continue
                if not (first_bar <= last_bar <= timestamp <= report_time <= clock and start <= timestamp):
                    continue
                record("volume.profile", "us", _VOLUME_PROFILE_PROVIDERS[source], timestamp)
    except (SQLAlchemyError, RuntimeError, ValueError):
        logger.debug("Persisted data center observations are unavailable")

    if db_manager is None:
        try:
            from src.services.watchlist_quotes import read_watchlist_provider_successes

            for name, stamp in read_watchlist_provider_successes(since=start, until=clock).items():
                provider = _observed_provider("quote.realtime", name)
                if provider is None or not isinstance(stamp, datetime) or stamp.tzinfo is None:
                    continue
                timestamp = stamp.astimezone(timezone.utc)
                if start <= timestamp <= clock:
                    record("quote.realtime", "us", provider, timestamp)
        except (ImportError, OSError, RuntimeError, ValueError):
            logger.debug("Persisted watchlist quote observations are unavailable")
    return evidence


def load_data_center_observations(
    db_manager: DatabaseManager | None = None,
    *,
    now: datetime | None = None,
) -> dict[tuple[str, str], DataCenterObservation]:
    """Return the latest observed success per (dataset, market), when verifiable."""
    return load_data_center_evidence(db_manager, now=now).datasets
