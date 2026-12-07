"""Run the existing report pipeline on US regular sessions and verified closing dates."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import sqlite3
import threading
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from data_provider.us_index_mapping import is_us_stock_code
from src.agent.litellm_route_resolution import has_explicit_litellm_agent_route
from src.config import Config, get_config
from src.core import trading_calendar
from src.core.trading_calendar import get_market_now, get_trading_session_close
from src.llm.backend_registry import CODEX_CLI_BACKEND_ID, resolve_generation_backend_id
from src.llm.generation_backend import GenerationError
from src.services.portfolio_market_quotes import completed_us_session
from src.services.us_sector_snapshot import (
    _PUBLICATION_DELAY,
    _RETRY_DELAY as _SECTOR_PRICE_RETRY_DELAY,
    is_complete_us_sector_review_snapshot,
)
from src.services.watchlist_quotes import _session_slot, _us_symbols

try:
    import fcntl
except ImportError:  # The production Railway volume uses Linux file locking.
    fcntl = None

logger = logging.getLogger(__name__)
_ENABLED_ENV = "DSA_US_SESSION_AUTOMATION_ENABLED"
_CLOSE_DELAY = _PUBLICATION_DELAY
_RETRY_DELAY = timedelta(minutes=3)
_MAX_ATTEMPTS = 2
_MAX_WORKERS = 3
_POLL_SECONDS = 30


@dataclass(frozen=True)
class UsSessionOccurrence:
    kind: str
    due_at: datetime

    @property
    def key(self) -> str:
        return f"us-{self.kind}-{self.due_at.astimezone(timezone.utc):%Y%m%dT%H%MZ}"

    def report_id(self, code: str = "") -> str:
        return f"{self.key}-{code}" if code else self.key


def us_session_automation_enabled() -> bool:
    return fcntl is not None and os.getenv(_ENABLED_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _watchlist_works_with_codex(config: Config) -> bool:
    skills = getattr(config, "agent_skills", None)
    agent_requested = bool(getattr(config, "agent_mode", False) or (skills and skills != ["all"]))
    return not (agent_requested and has_explicit_litellm_agent_route(config))


def us_session_report_schedule(config: Config) -> tuple[bool, int | None]:
    """Expose the configured effective plan without starting provider work."""
    if not us_session_automation_enabled() or not trading_calendar._XCALS_AVAILABLE or _codex_config(config) is None:
        return False, None
    close_delay = int(_CLOSE_DELAY.total_seconds() // 60) if config.market_review_enabled else None
    return _watchlist_works_with_codex(config), close_delay


def _now() -> datetime:
    return datetime.now(timezone.utc)


def next_us_session_occurrence(now: datetime) -> UsSessionOccurrence | None:
    """Return only the current hourly slot or newest still-eligible closed session."""
    if now.utcoffset() is None:
        return None
    slot = _session_slot(now)
    if slot.market_state == "open":
        return UsSessionOccurrence("watchlist", slot.current) if slot.current else None
    if slot.market_state != "closed":
        return None
    session = completed_us_session(get_market_now("us", current_time=now).date(), now=now)
    close = get_trading_session_close("us", session) if session else None
    if close is None or now < close + _CLOSE_DELAY:
        return None
    return UsSessionOccurrence("review", close + _CLOSE_DELAY)


def _journal_path(config: Config) -> Path:
    database = Path(config.database_path)
    return database.with_name(f"{database.name}.us-session-scheduler.sqlite3")


@contextmanager
def _session_lock(config: Config):
    """Only one US automatic job can run on the mounted volume at a time."""
    if fcntl is None:
        yield False
        return
    path = _journal_path(config).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            try:
                yield True
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)


def _attempt(config: Config, occurrence: UsSessionOccurrence) -> tuple[int, float]:
    path = _journal_path(config)
    if not path.is_file():
        return 0, 0.0
    with closing(sqlite3.connect(str(path), timeout=1)) as db:
        row = db.execute(
            "SELECT attempts, attempted_at FROM us_occurrences WHERE id = ?",
            (occurrence.key,),
        ).fetchone()
    return row or (0, 0.0)


def _may_start(config: Config, occurrence: UsSessionOccurrence, now: datetime) -> bool:
    attempts, last = _attempt(config, occurrence)
    retry_delay = _SECTOR_PRICE_RETRY_DELAY if occurrence.kind == "review" else _RETRY_DELAY
    return attempts < _MAX_ATTEMPTS and (not attempts or now.timestamp() - last >= retry_delay.total_seconds())


def _record_attempt(config: Config, occurrence: UsSessionOccurrence, now: datetime) -> None:
    path = _journal_path(config)
    with closing(sqlite3.connect(str(path), timeout=1)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS us_occurrences "
            "(id TEXT PRIMARY KEY, attempts INTEGER NOT NULL, attempted_at REAL NOT NULL)"
        )
        db.execute(
            "INSERT INTO us_occurrences VALUES (?, 1, ?) "
            "ON CONFLICT(id) DO UPDATE SET attempts = attempts + 1, attempted_at = excluded.attempted_at",
            (occurrence.key, now.timestamp()),
        )
        db.execute("DELETE FROM us_occurrences WHERE attempted_at < ?", (now.timestamp() - 14 * 86400,))


def _watchlist_codes(config: Config) -> list[str]:
    config.refresh_stock_list()
    return [code for code in _us_symbols(config.stock_list) if is_us_stock_code(code)]


def _saved_reports(config: Config, ids: list[str]) -> set[str]:
    path = Path(config.database_path)
    if not ids or not path.is_file():
        return set()
    saved = set()
    with closing(sqlite3.connect(str(path), timeout=1)) as db:
        for offset in range(0, len(ids), 400):
            part = ids[offset:offset + 400]
            markers = ",".join("?" for _ in part)
            # Stable IDs are scoped to the symbol and exact trading slot.
            rows = db.execute(
                f"SELECT query_id FROM analysis_history WHERE query_id IN ({markers}) "
                "AND report_type != 'market_review'", part,
            )
            saved.update(row[0] for row in rows)
    return saved


def _missing_reports(config: Config, occurrence: UsSessionOccurrence, codes: list[str]) -> dict[str, str]:
    expected = {code: occurrence.report_id(code) for code in codes}
    saved = _saved_reports(config, list(expected.values()))
    return {code: report_id for code, report_id in expected.items() if report_id not in saved}


def _review_already_saved(config: Config, occurrence: UsSessionOccurrence) -> bool:
    # A real post-close review already saved by a manual or legacy schedule
    # also covers this session. Date-only report names or during-session
    # snapshots do not prove that the completed session was reviewed.
    path = Path(config.database_path)
    if not path.is_file():
        return False
    close = occurrence.due_at - _CLOSE_DELAY
    market_date = get_market_now("us", current_time=close).date()
    local_close = close.astimezone().replace(tzinfo=None).isoformat(sep=" ")
    with closing(sqlite3.connect(str(path), timeout=1)) as db:
        rows = db.execute(
            "SELECT context_snapshot FROM analysis_history WHERE report_type = 'market_review' "
            "AND created_at >= ? ORDER BY created_at DESC, id DESC LIMIT 32",
            (local_close,),
        )
        for (snapshot_json,) in rows:
            try:
                context = json.loads(snapshot_json or "{}")
            except (ValueError, RecursionError):
                continue
            payload = context.get("market_review_payload") if isinstance(context, dict) else None
            if not isinstance(payload, dict):
                continue
            market = payload.get("markets")
            us_payload = market.get("us") if isinstance(market, dict) else payload
            if (
                isinstance(us_payload, dict) and us_payload.get("date") == market_date.isoformat()
                and us_payload.get("region") == "us"
                and is_complete_us_sector_review_snapshot(
                    us_payload.get("us_sector_snapshot"), market_date, review_time=occurrence.due_at,
                )
            ):
                return True
    return False


def _codex_config(config: Config) -> Config | None:
    try:
        if resolve_generation_backend_id(config) != CODEX_CLI_BACKEND_ID:
            return None
    except GenerationError:
        return None
    runtime = copy.copy(config)
    runtime.generation_fallback_backend = ""
    runtime.generation_backend_max_concurrency = _MAX_WORKERS
    runtime.local_cli_backend_max_concurrency = _MAX_WORKERS
    return runtime


def _run_watchlist(config: Config, occurrence: UsSessionOccurrence, now: datetime, remaining: dict[str, str]) -> bool:
    from src.core.pipeline import StockAnalysisPipeline

    pipeline = StockAnalysisPipeline(
        config=config, max_workers=_MAX_WORKERS, query_id=occurrence.key, query_source="schedule",
        daily_market_context_allow_generate=False,
    )
    pipeline.run(
        stock_codes=list(remaining), send_notification=False, current_time=now,
        analysis_query_ids=remaining,
    )
    saved = _saved_reports(config, list(remaining.values()))
    logger.info("US scheduled watchlist slot %s saved %s/%s reports", occurrence.key, len(saved), len(remaining))
    return len(saved) == len(remaining)


def _run_review(config: Config, occurrence: UsSessionOccurrence, now: datetime) -> bool:
    from src.core.market_review import run_market_review
    from src.core.market_review_lock import release_market_review_lock, try_acquire_market_review_lock
    from src.core.market_review_runtime import build_market_review_runtime

    report_id = occurrence.report_id()
    if _review_already_saved(config, occurrence):
        return True
    lock = try_acquire_market_review_lock(config)
    if lock is None:
        return True  # A running manual review does not consume the automatic attempt.
    try:
        if _review_already_saved(config, occurrence):
            return True
        _record_attempt(config, occurrence, now)
        notifier, analyzer, search_service = build_market_review_runtime(config)
        run_market_review(
            notifier=notifier, analyzer=analyzer, search_service=search_service, config=config,
            send_notification=False, override_region="us", query_id=report_id, trigger_source="schedule",
            expected_us_session=get_market_now("us", current_time=occurrence.due_at).date(), review_time=now,
            save_report_file=False,
        )
        return _review_already_saved(config, occurrence)
    finally:
        release_market_review_lock(lock)


def run_us_session_occurrence(config: Config, args, stock_codes: list[str] | None) -> bool:
    """Execute inside the watchdog child and resume only reports still missing."""
    from src.search_service import scheduled_news_search

    now = _now()
    occurrence = next_us_session_occurrence(now)
    if occurrence is None or occurrence.due_at != getattr(args, "_scheduled_for", None):
        return True  # A child boot cannot revive an expired or superseded slot.
    runtime = _codex_config(config)
    if runtime is None:
        return True
    with _session_lock(runtime) as acquired:
        if not acquired or not _may_start(runtime, occurrence, now):
            return True
        with scheduled_news_search():
            if occurrence.kind == "review":
                return _run_review(runtime, occurrence, now) if runtime.market_review_enabled else True
            if not _watchlist_works_with_codex(runtime):
                return True
            codes = _watchlist_codes(runtime)
            remaining = _missing_reports(runtime, occurrence, codes)
            if not remaining:
                return True
            _record_attempt(runtime, occurrence, now)
            return _run_watchlist(runtime, occurrence, now, remaining)


def _dispatch_due(scheduler, stopped: threading.Event) -> None:
    if not us_session_automation_enabled() or stopped.is_set() or scheduler.status()["running"]:
        return
    now = _now()
    occurrence = next_us_session_occurrence(now)
    if occurrence is None:
        return
    config = _codex_config(get_config())
    if config is None or not _may_start(config, occurrence, now):
        return
    if occurrence.kind == "review":
        if not config.market_review_enabled or _review_already_saved(config, occurrence):
            return
    elif not _watchlist_works_with_codex(config) or not _missing_reports(config, occurrence, _watchlist_codes(config)):
        return
    if not stopped.is_set():
        scheduler.dispatch_occurrence(occurrence.due_at)


async def run_us_session_automation() -> None:
    """Poll independently of the browser and reuse the runtime's isolated watchdog."""
    from src.services.runtime_scheduler import RuntimeSchedulerService

    stop = threading.Event()
    scheduler = RuntimeSchedulerService(
        owns_schedule=False, us_session_automation=True, schedule_args_overrides={"no_notify": True},
    )
    try:
        while True:
            try:
                await asyncio.to_thread(_dispatch_due, scheduler, stop)
            except Exception as exc:
                logger.warning("US scheduled session dispatch unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(_POLL_SECONDS)
    finally:
        stop.set()
        await asyncio.to_thread(scheduler.stop)
