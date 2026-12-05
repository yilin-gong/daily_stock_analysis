"""US slot calculations, persisted resume, and Codex-only job boundaries."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from src.analyzer import AnalysisResult
from src.config import Config
from src.search_service import scheduled_news_search_only
from src.services import us_session_scheduler as scheduler
from src.services.runtime_scheduler import RuntimeSchedulerService
from src.services import us_sector_snapshot
from src.services.us_sector_news import complete_us_sector_review_snapshot
from src.storage import AnalysisHistory, DatabaseManager


_ET = ZoneInfo("America/New_York")


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=_ET)


def _complete_context(occurrence, *, priced_sectors=11, generated_at=None) -> str:
    window = us_sector_snapshot._completed_window(occurrence.due_at)
    snapshot = us_sector_snapshot._blank_snapshot(window, "fixture")
    symbols = us_sector_snapshot._SYMBOLS
    us_sector_snapshot._apply_prices(snapshot, {
        symbol: {window.previous: 100.0, window.latest: 101.0}
        for symbol in symbols[:priced_sectors]
    }, window, "yfinance")
    return json.dumps({"market_review_payload": {
        "region": "us", "date": window.latest.isoformat(),
        "generated_at": generated_at,
        "us_sector_snapshot": complete_us_sector_review_snapshot(snapshot),
    }})


@pytest.fixture
def store(tmp_path):
    DatabaseManager.reset_instance()
    config = Config(
        database_path=str(tmp_path / "app.sqlite"), generation_backend="codex_cli",
        generation_fallback_backend="litellm", agent_mode=True, market_review_enabled=True,
    )
    db = DatabaseManager(config.get_db_url())
    try:
        yield config, db
    finally:
        DatabaseManager.reset_instance()


def test_hourly_schedule_skips_holidays_and_uses_actual_early_close():
    def assignment(value):
        item = scheduler.next_us_session_occurrence(_at(value))
        return (item.kind, item.due_at.astimezone(_ET).isoformat()) if item else None

    assert assignment("2026-12-04T09:30") == ("watchlist", "2026-12-04T09:30:00-05:00")
    assert assignment("2026-12-04T10:56") == ("watchlist", "2026-12-04T10:30:00-05:00")
    assert assignment("2026-12-04T15:45") == ("watchlist", "2026-12-04T15:30:00-05:00")
    assert assignment("2026-12-04T16:15") is None
    assert assignment("2026-12-04T16:16") == ("review", "2026-12-04T16:16:00-05:00")
    assert assignment("2026-11-26T11:00") == ("review", "2026-11-25T16:16:00-05:00")
    assert assignment("2026-11-27T12:30") == ("watchlist", "2026-11-27T12:30:00-05:00")
    assert assignment("2026-11-27T13:15") is None
    assert assignment("2026-11-28T12:00") == ("review", "2026-11-27T13:16:00-05:00")
    assert assignment("2026-11-30T09:29") == ("review", "2026-11-27T13:16:00-05:00")
    assert assignment("2026-11-30T09:30") == ("watchlist", "2026-11-30T09:30:00-05:00")


def test_restart_resumes_only_unsaved_stocks_and_never_uses_paid_generation(store, monkeypatch):
    config, db = store
    clock = [_at("2026-12-04T09:45")]
    occurrence = scheduler.next_us_session_occurrence(clock[0])
    args = SimpleNamespace(_scheduled_for=occurrence.due_at)
    joined = []
    monkeypatch.setattr(scheduler, "_now", lambda: clock[0])
    monkeypatch.setattr(Config, "refresh_stock_list", lambda self: setattr(
        self, "stock_list", ["AAPL", "AAPL.US", "MSFT", "BRK-B", "600519", "^GSPC"],
    ))

    class Pipeline:
        def __init__(self, **kwargs):
            runtime = kwargs["config"]
            assert runtime.generation_backend == "codex_cli" and runtime.generation_fallback_backend == ""
            assert runtime.agent_mode and kwargs["max_workers"] == 3
            assert runtime.generation_backend_max_concurrency == 3
            assert scheduled_news_search_only()

        def run(self, *, stock_codes, analysis_query_ids, send_notification, current_time):
            assert not send_notification and current_time == clock[0]
            assert stock_codes == list(analysis_query_ids)
            joined.append(dict(analysis_query_ids))
            entries = stock_codes[:-1] if len(joined) == 1 else stock_codes
            with db.session_scope() as session:
                for code in entries:
                    session.add(AnalysisHistory(code=code, report_type="full", query_id=analysis_query_ids[code]))

    monkeypatch.setattr("src.core.pipeline.StockAnalysisPipeline", Pipeline)
    assert not scheduler.run_us_session_occurrence(config, args, None)
    assert scheduler.run_us_session_occurrence(config, args, None)  # Cooldown, no repeated run.
    assert len(joined) == 1 and set(joined[0]) == {"AAPL", "MSFT", "BRK.B"}
    assert config.generation_fallback_backend == "litellm" and config.agent_mode
    assert not scheduled_news_search_only()

    clock[0] += timedelta(minutes=3)
    assert scheduler.run_us_session_occurrence(config, args, None)
    assert joined[1] == {"BRK.B": joined[0]["BRK.B"]}
    clock[0] += timedelta(minutes=3)
    assert scheduler.run_us_session_occurrence(config, args, None)
    assert len(joined) == 2

    clock[0] = _at("2026-12-04T10:30")
    assert scheduler.run_us_session_occurrence(config, args, None)  # Never backfill an old active slot.
    assert len(joined) == 2


def test_genuine_weekend_review_is_reused_and_same_day_intraday_record_is_not(store, monkeypatch):
    config, db = store
    now = _at("2026-11-28T08:00")
    occurrence = scheduler.next_us_session_occurrence(now)
    args = SimpleNamespace(_scheduled_for=occurrence.due_at)
    monkeypatch.setattr(scheduler, "_now", lambda: now)
    context = _complete_context(occurrence)
    with db.session_scope() as session:
        session.add(AnalysisHistory(
            code="MARKET_REVIEW", report_type="market_review", context_snapshot=context,
            created_at=_at("2026-11-27T12:49").astimezone().replace(tzinfo=None),
        ))
        session.add(AnalysisHistory(
            code="MARKET_REVIEW", report_type="market_review", context_snapshot=_complete_context(occurrence, priced_sectors=10),
            created_at=_at("2026-11-27T13:22").astimezone().replace(tzinfo=None),
        ))
    assert not scheduler._review_already_saved(config, occurrence)
    reviews = []
    monkeypatch.setattr("src.core.market_review_runtime.build_market_review_runtime", lambda _cfg: (None, None, None))

    def review(**kwargs):
        assert scheduled_news_search_only() and kwargs["override_region"] == "us"
        assert not kwargs["send_notification"] and kwargs["trigger_source"] == "schedule"
        assert not kwargs["save_report_file"]
        assert kwargs["expected_us_session"].isoformat() == "2026-11-27" and kwargs["review_time"] == now
        reviews.append(kwargs["query_id"])
        with db.session_scope() as session:
            session.add(AnalysisHistory(
                code="MARKET_REVIEW", report_type="market_review", query_id=kwargs["query_id"],
                created_at=now.astimezone().replace(tzinfo=None), context_snapshot=context,
            ))

    monkeypatch.setattr("src.core.market_review.run_market_review", review)
    assert scheduler.run_us_session_occurrence(config, args, None)
    assert scheduler.run_us_session_occurrence(config, args, None)
    assert reviews == [occurrence.report_id()]


def test_manual_completed_review_prevents_an_automatic_duplicate_without_taking_attempt(store):
    config, db = store
    occurrence = scheduler.next_us_session_occurrence(_at("2026-11-28T08:00"))
    with db.session_scope() as session:
        session.add(AnalysisHistory(
            code="MARKET_REVIEW", report_type="market_review", query_id="manual-review",
            created_at=_at("2026-11-27T13:25").astimezone().replace(tzinfo=None),
            context_snapshot=_complete_context(occurrence),
        ))
    assert scheduler._review_already_saved(config, occurrence)
    assert scheduler._attempt(config, occurrence) == (0, 0.0)


def test_partial_scheduled_report_retries_and_upgrades_in_place_without_spinning(store, monkeypatch):
    config, db = store
    clock = [_at("2026-11-28T08:00")]
    occurrence = scheduler.next_us_session_occurrence(clock[0])
    monkeypatch.setattr(scheduler, "_now", lambda: clock[0])
    with db.session_scope() as session:
        record = AnalysisHistory(
            code="MARKET_REVIEW", report_type="market_review", query_id=occurrence.report_id(),
            created_at=clock[0].astimezone().replace(tzinfo=None),
            context_snapshot=_complete_context(occurrence, priced_sectors=10),
        )
        session.add(record)
        session.flush()
        original_id = record.id
    assert not scheduler._review_already_saved(config, occurrence)
    calls = []
    monkeypatch.setattr("src.core.market_review_runtime.build_market_review_runtime", lambda _cfg: (None, None, None))

    def review(**kwargs):
        calls.append(kwargs["query_id"])
        if len(calls) == 1:
            return  # Prices still partial. Do not erase the viewable archival row.
        result = AnalysisResult("MARKET_REVIEW", "Market Review", 50, "Neutral", "Review")
        assert db.save_analysis_history(
            result, kwargs["query_id"], "market_review", None, json.loads(_complete_context(occurrence)),
            replace_existing_review=True,
        ) == original_id

    monkeypatch.setattr("src.core.market_review.run_market_review", review)
    args = SimpleNamespace(_scheduled_for=occurrence.due_at)
    assert not scheduler.run_us_session_occurrence(config, args, None)
    assert scheduler.run_us_session_occurrence(config, args, None)
    assert len(calls) == 1  # Exact same slot during cooldown cannot launch.
    clock[0] += timedelta(minutes=3)
    assert scheduler.run_us_session_occurrence(config, args, None)
    assert len(calls) == 1  # The existing partial provider cache has not expired yet.
    clock[0] += timedelta(minutes=2)
    assert scheduler.run_us_session_occurrence(config, args, None)
    assert scheduler._review_already_saved(config, occurrence)
    with db.get_session() as session:
        archived = session.scalars(select(AnalysisHistory).where(AnalysisHistory.query_id == occurrence.report_id())).all()
        assert [row.id for row in archived] == [original_id]
    assert scheduler.run_us_session_occurrence(config, args, None)
    assert calls == [occurrence.report_id(), occurrence.report_id()]


def test_scheduled_review_archive_retains_best_validated_coverage_and_same_link(store):
    _, db = store
    occurrence = scheduler.next_us_session_occurrence(_at("2026-11-28T08:00"))
    query_id = occurrence.report_id()

    def save(priced_sectors, minute, *, wrong_session=False):
        result = AnalysisResult("MARKET_REVIEW", "Market Review", 50, "Neutral", "Review")
        generated_at = _at(f"2026-11-28T08:{minute:02d}").isoformat()
        context = json.loads(_complete_context(occurrence, priced_sectors=priced_sectors, generated_at=generated_at))
        if wrong_session:
            context["market_review_payload"]["date"] = "2026-11-26"
        saved_id = db.save_analysis_history(
            result, query_id, "market_review", f"edition {minute}", context, replace_existing_review=True,
        )
        return saved_id, generated_at

    assert save(11, 0, wrong_session=True)[0] == 0
    stable_id, _ = save(0, 1)
    assert stable_id > 0
    first_priced, _ = save(6, 2)
    assert first_priced == stable_id
    assert save(4, 3)[0] == stable_id
    assert save(6, 4)[0] == stable_id
    with db.get_session() as session:
        saved = session.get(AnalysisHistory, stable_id)
        assert saved.news_content == "edition 2"
        assert json.loads(saved.context_snapshot)["market_review_payload"]["us_sector_snapshot"]["coverage"]["priced_sectors"] == 6

    full, winner_at = save(11, 5)
    weak, weak_at = save(10, 6)
    assert full == weak == stable_id
    assert db.update_analysis_history_diagnostics(
        query_id=query_id, diagnostics={"edition": "kept"}, expected_market_review_generated_at=winner_at,
    ) == 1
    assert db.update_analysis_history_diagnostics(
        query_id=query_id, diagnostics={"edition": "weaker"}, expected_market_review_generated_at=weak_at,
    ) == 0
    with db.get_session() as session:
        records = session.scalars(select(AnalysisHistory).where(AnalysisHistory.query_id == query_id)).all()
        assert [row.id for row in records] == [stable_id]
        assert records[0].news_content == "edition 5"
        assert json.loads(records[0].context_snapshot)["diagnostics"] == {"edition": "kept"}


def test_lock_and_non_codex_setup_do_not_enable_uncoordinated_jobs(store):
    config, _ = store
    with scheduler._session_lock(config) as first:
        assert first
        with scheduler._session_lock(config) as concurrent:
            assert not concurrent
    with scheduler._session_lock(config) as recovered:
        assert recovered
    config.generation_backend = "litellm"
    assert scheduler._codex_config(config) is None


def test_effective_scope_respects_agent_selection_and_review_switch(store, monkeypatch):
    config, _ = store
    monkeypatch.setenv("DSA_US_SESSION_AUTOMATION_ENABLED", "true")
    monkeypatch.setattr(scheduler, "has_explicit_litellm_agent_route", lambda _config: True)
    assert scheduler.us_session_report_schedule(config) == (False, 16)
    # An explicit non-Agent watchlist workflow can still use the same Codex report generator.
    config.agent_mode = False
    assert scheduler.us_session_report_schedule(config) == (True, 16)
    config.market_review_enabled = False
    assert scheduler.us_session_report_schedule(config) == (True, None)
    monkeypatch.delenv("DSA_US_SESSION_AUTOMATION_ENABLED")
    assert scheduler.us_session_report_schedule(config) == (False, None)


def test_effective_exchange_schedule_replaces_only_fixed_automatic_analysis(store, monkeypatch):
    config, _ = store
    config.schedule_enabled = True
    monkeypatch.setenv("DSA_US_SESSION_AUTOMATION_ENABLED", "true")
    runtime = RuntimeSchedulerService(exchange_schedule_active=lambda cfg: any(scheduler.us_session_report_schedule(cfg)))
    assert not runtime._is_schedule_enabled(config)
    called = []
    monkeypatch.setattr(runtime, "_start_analysis_watchdog", lambda: called.append(True) or True)
    assert runtime.run_now()["accepted"] and called == [True]
    monkeypatch.delenv("DSA_US_SESSION_AUTOMATION_ENABLED")
    assert runtime._is_schedule_enabled(config)
