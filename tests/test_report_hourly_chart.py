"""Hourly chart window, data provenance, and durable cache regressions."""

from datetime import date, datetime, timedelta, timezone
from threading import Event
from zoneinfo import ZoneInfo
import json

import pytest

from src.config import Config
from src.services import report_hourly_chart as hourly
from src.storage import AnalysisHistory, DatabaseManager, ReportChartPriceWindow

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 5, 12, tzinfo=ET)
EARLY = datetime(2026, 11, 27, 14, tzinfo=ET)
CLOSED = datetime(2026, 12, 4, 17, tzinfo=ET)
PRICE = {"open": 100, "high": 104, "low": 99, "close": 101, "volume": 42}


@pytest.fixture
def db(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.touch()
    monkeypatch.setenv("ENV_FILE", str(env))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "hourly.sqlite"))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    try:
        yield DatabaseManager.get_instance()
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def _report(db, stamp=CLOSED, *, code="AAPL", report_type="simple", success=True):
    context = {"market_phase_summary": {"market": "us", "phase": "postmarket", "market_local_time": stamp.isoformat()}} if stamp else {}
    with db.get_session() as session:
        row = AnalysisHistory(
            code=code, report_type=report_type, context_snapshot=json.dumps(context),
            raw_result=json.dumps({"success": success}),
        )
        session.add(row)
        session.commit()
        return row.id


def _edition(slots, *, omit=(), source=hourly._YAHOO):
    bars = hourly._bars([(slot.start, PRICE) for slot in slots if slot.start not in omit], slots)
    return hourly._Edition(bars, source if bars else None, slots[-1].end, NOW.astimezone(timezone.utc))


def test_exchange_slots_use_closed_930_anchors_dst_and_shortened_official_close():
    slots = hourly._slots(EARLY)
    today = [slot for slot in slots if slot.start.date() == EARLY.date()]
    assert [slot.start.strftime("%H:%M") for slot in today] == ["09:30", "10:30", "11:30", "12:30"]
    assert today[-1].end.strftime("%H:%M") == "13:00"
    assert not any(slot.start.date() == date(2026, 11, 26) for slot in slots)
    assert next(slot.start for slot in slots if slot.start.date() == date(2026, 10, 30)).isoformat().endswith("-04:00")
    assert next(slot.start for slot in slots if slot.start.date() == date(2026, 11, 2)).isoformat().endswith("-05:00")

    intraday = CLOSED.replace(hour=13, minute=15)
    current = [slot for slot in hourly._slots(intraday) if slot.start.date() == intraday.date()]
    assert [slot.start.strftime("%H:%M") for slot in current] == ["09:30", "10:30", "11:30"]
    assert current[-1].end.strftime("%H:%M") == "12:30"


def test_yahoo_uses_exact_bounds_and_filters_nontrading_and_future_rows(monkeypatch):
    import pandas as pd
    import yfinance

    slots = tuple(slot for slot in hourly._slots(EARLY) if slot.start.date() == EARLY.date())
    observations = [
        slots[0].start - timedelta(hours=1), slots[0].start, slots[2].start, slots[3].start, slots[-1].end,
    ]

    class Ticker:
        def __init__(self, symbol):
            assert symbol == "BRK-B"

        def history(self, **kwargs):
            assert (kwargs["start"], kwargs["end"], kwargs["interval"], kwargs["prepost"]) == (
                slots[0].start, slots[-1].end, "60m", False,
            )
            return pd.DataFrame(
                [{field.capitalize(): value for field, value in PRICE.items()} for _ in observations], index=observations,
            )

    monkeypatch.setattr(yfinance, "Ticker", Ticker)
    values = hourly._yahoo_bars("BRK.B", slots)
    assert [row["timestamp"] for row in values] == [slots[index].start.isoformat() for index in (0, 2, 3)]
    assert [row["session_break"] for row in values] == [False, True, False]
    assert values[-1]["shortened"] and values[-1]["ended_at"].endswith("13:00:00-05:00")


def test_alpaca_requires_both_half_hours_and_retains_verified_short_segment(monkeypatch):
    slots = tuple(slot for slot in hourly._slots(EARLY) if slot.start.date() == EARLY.date())
    # No second half of the 10:30 hour; no opening or after-hours data leaks.
    stamps = [
        slots[0].start - timedelta(minutes=30), slots[0].start, slots[0].start + timedelta(minutes=30),
        slots[1].start, slots[-1].start, slots[-1].end,
    ]

    async def raw(*args):
        return [{"t": stamp.isoformat(), "o": 100, "h": 105, "l": 98, "c": 102, "v": 50} for stamp in stamps]

    monkeypatch.setattr(hourly, "_alpaca_half_hours", raw)
    result = hourly._alpaca_bars("AAPL", slots)
    assert [row["volume"] for row in result] == [100, 50]
    assert [row["timestamp"] for row in result] == [slots[0].start.isoformat(), slots[-1].start.isoformat()]
    assert result[-1]["shortened"] and result[-1]["session_break"]


def test_falls_back_only_to_a_better_intact_cohort(monkeypatch):
    slots = hourly._slots(EARLY)
    yahoo = _edition(slots, omit=(slots[-1].start,))
    better = _edition(slots, source=hourly._ALPACA)
    monkeypatch.setattr(hourly, "_yahoo_bars", lambda *a: yahoo.bars)
    monkeypatch.setattr(hourly, "_alpaca_bars", lambda *a: better.bars)
    assert hourly._download("AAPL", slots).source == hourly._ALPACA
    monkeypatch.setattr(hourly, "_alpaca_bars", lambda *a: better.bars[1:-1])
    assert hourly._download("AAPL", slots).source == hourly._YAHOO


def test_same_anchor_persists_across_reports_and_visible_limits(db, monkeypatch):
    calls = []

    def provider(code, slots):
        calls.append((code, slots[-1].end))
        return _edition(slots)

    monkeypatch.setattr(hourly, "_download", provider)
    first = hourly.load_report_hourly_chart(_report(db), db_manager=db, limit=60, now=NOW)
    second_id = _report(db, CLOSED + timedelta(hours=1), code="AAPL.US")
    DatabaseManager.reset_instance()
    reloaded = DatabaseManager.get_instance()
    second = hourly.load_report_hourly_chart(second_id, db_manager=reloaded, limit=120, now=NOW)
    assert len(calls) == 1
    assert (first["price_cache"], second["price_cache"]) == ("saved", "reused")
    assert len(first["bars"]) == 60 and len(second["bars"]) == 120
    assert first["bars"] == second["bars"][-60:]
    assert len(second["expected_timestamps"]) == len(first["warmup_bars"]) == 238
    assert first["bars"][-1]["ended_at"] == first["as_of_at"] == "2026-12-04T16:00:00-05:00"
    assert first["bars"][-1]["shortened"]
    assert first["data_mode"] == "provider_reconstruction"


def test_worker_completion_survives_wait_timeout(db, monkeypatch):
    started, release = Event(), Event()

    def provider(code, slots):
        started.set()
        assert release.wait(3)
        return _edition(slots)

    monkeypatch.setattr(hourly, "_download", provider)
    monkeypatch.setattr(hourly, "_PROVIDER_WAIT_SECONDS", 0.01)
    report = _report(db)
    try:
        first = hourly.load_report_hourly_chart(report, db_manager=db, now=NOW)
        assert first["status"] == "unavailable" and first["reason"] == "provider_pending"
        assert started.wait(2)
    finally:
        release.set()
    next(iter(hourly._JOBS.values())).result(timeout=3)
    second = hourly.load_report_hourly_chart(report, db_manager=db, now=NOW)
    assert second["status"] == "available"
    assert second["price_cache"] == "reused"


def test_empty_window_negative_cache_and_post_close_publication_gate(db, monkeypatch):
    calls = []

    def provider(code, slots):
        calls.append(slots[-1].end)
        return _edition(slots, omit=tuple(slot.start for slot in slots))

    monkeypatch.setattr(hourly, "_download", provider)
    stamp = CLOSED.replace(hour=16, minute=10)
    report_id = _report(db, stamp)
    first = hourly.load_report_hourly_chart(report_id, db_manager=db, now=stamp)
    assert first["reason"] == "provider_pending"
    assert calls[0].strftime("%H:%M") == "15:30"
    settled = stamp.replace(minute=16)
    second = hourly.load_report_hourly_chart(report_id, db_manager=db, now=settled)
    third = hourly.load_report_hourly_chart(report_id, db_manager=db, now=settled)
    assert second["reason"] == third["reason"] == "no_hourly_bars"
    assert len(calls) == 2 and calls[-1].strftime("%H:%M") == "16:00"
    with db.get_session() as session:
        assert session.query(ReportChartPriceWindow).count() == 1


def test_missing_failed_wrong_scope_and_naive_report_times_do_not_query(db, monkeypatch):
    monkeypatch.setattr(hourly, "_download", lambda *a: pytest.fail("Unexpected provider I/O"))
    assert hourly.load_report_hourly_chart(9999, db_manager=db, now=NOW) is None
    cases = [
        (_report(db, None), "missing_report_time"),
        (_report(db, success=False), "report_failed"),
        (_report(db, code="^GSPC"), "unsupported_asset"),
        (_report(db, report_type="market_review"), "unsupported_asset"),
    ]
    for report_id, reason in cases:
        assert hourly.load_report_hourly_chart(report_id, db_manager=db, now=NOW)["reason"] == reason
