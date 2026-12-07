"""SQLite regressions for cumulative completed-session OHLCV."""

import json
from datetime import date, datetime, timedelta
from threading import Event
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from sqlalchemy import delete, select

from src.services import home_daily_backfill as daily, report_hourly_chart as hourly
from src.services.us_chart_archive import (
    chart_archive_bar,
    chart_archive_editions,
    daily_chart_archive_bars,
    read_us_chart_bars,
    save_us_chart_bars,
)
from src.storage import AnalysisHistory, DatabaseManager, ReportChartPriceWindow

ET = ZoneInfo("America/New_York")
FRIDAY = datetime(2026, 11, 27, 9, 30, tzinfo=ET)
MONDAY = datetime(2026, 11, 30, 9, 30, tzinfo=ET)
TUESDAY = datetime(2026, 12, 1, 9, 30, tzinfo=ET)
PRICE = {"open": 100, "high": 104, "low": 99, "close": 101, "volume": 42}


@pytest.fixture
def database(tmp_path):
    DatabaseManager.reset_instance()
    url = f"sqlite:///{tmp_path / 'chart-archive.sqlite'}"
    try:
        yield DatabaseManager(url), url
    finally:
        DatabaseManager.reset_instance()


def _hour(start, fetched, *, price=PRICE, source="Yahoo Finance", adjustment="split_dividend"):
    bar = chart_archive_bar(start, start + timedelta(hours=1), price, source=source, adjustment=adjustment, fetched_at=fetched)
    assert bar is not None
    return bar


def test_upsert_backfill_and_revisions_survive_restart_without_pruning(database):
    db, url = database
    original = FRIDAY.replace(hour=14)
    older = _hour(FRIDAY, original)
    later = _hour(FRIDAY.replace(hour=11), original)
    assert save_us_chart_bars(db, "1h", {"BRK-B.US": (older, later)})

    newer = TUESDAY.replace(hour=12)
    missing = _hour(FRIDAY.replace(hour=10), newer)
    same = _hour(later.timestamp, newer, price={**PRICE, "volume": 49})
    december = _hour(TUESDAY, newer)
    assert save_us_chart_bars(db, "1h", {"BRK.B": (missing, same, december)})
    assert save_us_chart_bars(db, "1h", {"BRK.B": (later,)})  # stale retry cannot revert revised volume
    assert save_us_chart_bars(db, "1h", {"AAPL": (december,)})
    assert save_us_chart_bars(db, "1d", {"BRK.B": daily_chart_archive_bars(
        [(FRIDAY.date(), PRICE)], source="Yahoo Finance", adjustment="split_dividend", fetched_at=newer,
    )})

    DatabaseManager.reset_instance()
    reopened = DatabaseManager(url)
    rows = read_us_chart_bars(reopened, "BRK-B", "1h", FRIDAY.date(), TUESDAY.date())
    assert [bar.timestamp for bar in rows] == [bar.timestamp for bar in (older, missing, same, december)]
    assert [bar.volume for bar in rows] == [42, 42, 49, 42]
    assert len(tuple(chart_archive_editions(rows))) == 1
    assert len(read_us_chart_bars(reopened, "BRK-B", "1d", FRIDAY.date(), TUESDAY.date())) == 1
    assert len(read_us_chart_bars(reopened, "AAPL", "1h", FRIDAY.date(), TUESDAY.date())) == 1
    with reopened.get_session() as session:
        assert all(row.expires_at is None for row in session.scalars(select(ReportChartPriceWindow)))


def test_price_basis_revision_does_not_stitch_differently_adjusted_ohlc(database):
    db, _ = database
    prior = FRIDAY.replace(hour=14)
    same_basis = dict(price={field: value / 2 for field, value in PRICE.items()})
    now = TUESDAY.replace(hour=12)
    assert save_us_chart_bars(db, "1h", {"AAPL": (_hour(FRIDAY, prior), _hour(FRIDAY.replace(hour=10), prior))})
    assert save_us_chart_bars(db, "1h", {"AAPL": (
        _hour(FRIDAY.replace(hour=10), now, **same_basis),
        _hour(TUESDAY, now, **same_basis),
        _hour(TUESDAY.replace(hour=10), now, source="Alpaca SIP", adjustment="split"),
    )})
    rows = read_us_chart_bars(db, "AAPL", "1h", FRIDAY.date(), TUESDAY.date())
    assert [row.close for row in rows] == [101, 50.5, 50.5, 101]
    assert [[row.close for row in group] for group in chart_archive_editions(rows)] == [[101], [50.5, 50.5], [101]]


def test_daily_archive_uses_full_settled_exchange_session_and_skips_holiday():
    early_unsettled = FRIDAY.replace(hour=13, minute=15)
    holidays = [(date(2026, 11, 26), PRICE), (FRIDAY.date(), PRICE)]
    provenance = dict(source="Yahoo Finance", adjustment="split_dividend")
    assert not daily_chart_archive_bars(holidays, fetched_at=early_unsettled, **provenance)
    assert not daily_chart_archive_bars(holidays, fetched_at=early_unsettled.replace(tzinfo=None), **provenance)
    settled = early_unsettled + timedelta(seconds=30)
    bar, = daily_chart_archive_bars(holidays, fetched_at=settled, **provenance)
    assert bar.timestamp == FRIDAY
    assert bar.ended_at == FRIDAY.replace(hour=13, minute=0)
    assert bar.fetched_at == settled
    assert bar.values() == PRICE


def test_background_daily_batch_archives_weekend_without_reports_and_retains_old_window(database, monkeypatch):
    import yfinance

    db, url = database
    start = FRIDAY + timedelta(days=1, hours=4)
    later = start + timedelta(days=45)
    clock = [start]
    requests = []

    def provider(codes, **kwargs):
        assert codes == ["AAPL"] and kwargs["interval"] == "1d"
        days = daily.home_daily_sessions(clock[0])
        requests.append(days)
        return pd.DataFrame(
            [{**{key.capitalize(): value for key, value in PRICE.items()}, "Stock Splits": 0} for _ in days],
            index=pd.to_datetime(days),
        )

    monkeypatch.setattr(daily, "_now", lambda: clock[0])
    monkeypatch.setattr(daily, "_credentials", lambda: ("", ""))
    monkeypatch.setattr(yfinance, "download", provider)
    sessions = daily.home_daily_sessions(clock[0])
    # Older deployments can already have a complete Home summary on this
    # weekend, although it has no open/high/low to use for a chart.
    with db.get_session() as session:
        session.add(ReportChartPriceWindow(cache_key=daily._key("AAPL", sessions), payload=json.dumps({
            "sessions": [day.isoformat() for day in sessions], "attempts": 1, "source": daily._YAHOO,
            "price_basis": daily._BASIS, "fetched_at": start.isoformat(), "volume_status": "available",
            "bars": [[day.isoformat(), 101, 42] for day in sessions],
        }), saved_at=start.timestamp()))
        session.commit()
    assert daily.schedule_home_daily_backfill(db, ["AAPL"], sessions, now=clock[0])
    daily._JOBS[db].result(timeout=5)
    assert not daily.schedule_home_daily_backfill(db, ["AAPL"], sessions, now=clock[0])
    assert requests[-1][-1] == FRIDAY.date()
    with db.get_session() as session:
        assert not session.scalars(select(AnalysisHistory)).all()
        # Removing the disposable Home summary has no effect on the archive.
        session.execute(delete(ReportChartPriceWindow).where(~ReportChartPriceWindow.cache_key.startswith("us-bar-archive-")))
        session.commit()
    DatabaseManager.reset_instance()
    reopened = DatabaseManager(url)
    clock[0] = later
    assert daily.schedule_home_daily_backfill(reopened, ["AAPL"], daily.home_daily_sessions(clock[0]), now=clock[0])
    daily._JOBS[reopened].result(timeout=5)
    assert len(requests) == 2 and requests[0][-1] < requests[1][0]
    archived = read_us_chart_bars(reopened, "AAPL", "1d", requests[0][0], requests[1][-1])
    assert tuple(bar.session for bar in archived) == requests[0] + requests[1]
    assert archived[0].values() == archived[-1].values() == PRICE


def test_hourly_worker_completes_recent_sessions_without_a_report_and_reuses_after_restart(database, monkeypatch):
    db, url = database
    calls = []
    release = Event()

    def provider(codes, slots):
        calls.append((codes, slots))
        assert release.wait(timeout=5)
        return {"BRK.B": hourly._bars([(slot.start, PRICE) for slot in slots], slots)}

    monkeypatch.setattr(hourly, "_yahoo_watchlist_bars", provider)
    now = MONDAY.replace(hour=17)

    class ProviderDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(hourly, "datetime", ProviderDatetime)
    start = FRIDAY + timedelta(days=1, hours=4)
    hourly.schedule_watchlist_hourly_archive(db, ["BRK.B", "BRK-B.US", "600519"], now=start)
    first = hourly._WATCHLIST_JOBS[db]
    hourly.schedule_watchlist_hourly_archive(db, ["BRK.B"], now=start)
    release.set()
    first.result(timeout=5)
    assert len(calls) == 1 and calls[0][0] == ("BRK.B",)
    with db.get_session() as session:
        assert not session.scalars(select(AnalysisHistory)).all()

    closed = read_us_chart_bars(db, "BRK-B", "1h", FRIDAY.date(), FRIDAY.date())
    assert len(closed) == 4 and closed[-1].ended_at == FRIDAY.replace(hour=13, minute=0)
    assert hourly._archived_edition(db, "BRK.B", calls[0][1], now).price_cache == "reused"
    DatabaseManager.reset_instance()
    reopened = DatabaseManager(url)
    hourly.schedule_watchlist_hourly_archive(reopened, ["BRK.B"], now=start)
    assert reopened not in hourly._WATCHLIST_JOBS
    hourly.schedule_watchlist_hourly_archive(reopened, ["BRK.B"], now=MONDAY.replace(hour=13, minute=20))
    hourly._WATCHLIST_JOBS[reopened].result(timeout=5)
    assert len(calls) == 2
    archived = read_us_chart_bars(reopened, "BRK-B", "1h", FRIDAY.date(), MONDAY.date())
    assert [bar.ended_at.astimezone(ET).strftime("%a %H:%M") for bar in archived] == [
        "Fri 10:30", "Fri 11:30", "Fri 12:30", "Fri 13:00", "Mon 10:30", "Mon 11:30", "Mon 12:30",
    ]
