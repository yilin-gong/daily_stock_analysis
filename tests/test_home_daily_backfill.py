"""Real lease/cache integration with synthetic US daily provider responses."""

from datetime import datetime, timedelta, timezone
from itertools import product
from string import ascii_uppercase
from threading import Event
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from sqlalchemy import select

from src.services import home_daily_backfill as daily
from src.services import report_chart_price_cache
from src.services.home_attention import refresh_home_daily_coverage
from src.services.home_daily_evidence import read_home_daily_evidence
from src.services.us_chart_archive import read_us_chart_bars
from src.storage import DatabaseManager, StockDaily


@pytest.fixture
def store(tmp_path, monkeypatch):
    DatabaseManager.reset_instance()
    url = f"sqlite:///{tmp_path / 'home-daily.sqlite'}"
    db = DatabaseManager(url)
    clock = [datetime(2026, 11, 27, 18, 30, tzinfo=timezone.utc)]
    monkeypatch.setattr(daily, "_now", lambda: clock[0])
    monkeypatch.setattr(report_chart_price_cache, "time", lambda: clock[0].timestamp())
    monkeypatch.setattr(daily, "_credentials", lambda: ("", ""))
    try:
        yield db, url, clock
    finally:
        with daily._LOCK:
            running = list(daily._JOBS.values())
        for worker in running:
            worker.result(timeout=5)
        DatabaseManager.reset_instance()


def _wait(db):
    with daily._LOCK:
        daily._JOBS[db].result(timeout=5)


def _window(sessions, now, *, close=100, volume=200):
    return daily.HomeDailyWindow(
        {day: daily.HomeDailyBar(close, volume) for day in sessions},
        "yfinance_adjusted", now, "available",
    )


def test_unsettled_early_close_weekend_and_exact_market_calendar(store, monkeypatch):
    db, _, clock = store
    yahoo = Mock(return_value={})
    monkeypatch.setattr(daily, "_yahoo_windows", yahoo)
    friday = clock[0]
    before_close = daily.home_daily_sessions(friday - timedelta(minutes=31))
    at_close = daily.home_daily_sessions(friday - timedelta(minutes=30))
    assert str(before_close[-1]) == "2026-11-25"  # Thanksgiving Thursday is closed.
    assert str(at_close[-1]) == "2026-11-27"  # Friday's session closes 13:00 ET.
    assert daily.home_daily_sessions(friday + timedelta(days=2)) == at_close
    assert len(at_close) == 21
    clock[0] = friday - timedelta(minutes=20)
    assert not daily.schedule_home_daily_backfill(db, ["MSFT"], at_close, now=clock[0])
    assert not daily.schedule_home_daily_backfill(db, ["MSFT"], before_close, now=clock[0])
    assert not daily.schedule_home_daily_backfill(db, ["MSFT"], at_close[1:], now=clock[0])
    yahoo.assert_not_called()


def test_background_single_flight_durable_restart_and_no_intraday_write(store, monkeypatch):
    db, url, clock = store
    sessions = daily.home_daily_sessions(clock[0])
    started, release = Event(), Event()
    with db.get_session() as session:
        session.add(StockDaily(code="BRK.B", date=sessions[-1], close=103, volume=30, data_source="intraday"))
        session.commit()

    def download(codes, requested):
        assert codes == ("BRK.B",)
        assert requested == sessions
        started.set()
        assert release.wait(4)
        return {"BRK.B": _window(sessions, clock[0])}

    yahoo = Mock(side_effect=download)
    monkeypatch.setattr(daily, "_yahoo_windows", yahoo)
    try:
        assert daily.schedule_home_daily_backfill(db, ["BRK-B.US", "BRK.B"], sessions, now=clock[0])
        assert started.wait(3)
        pending = daily.read_home_daily_windows(db, ["BRK.B"], sessions, now=clock[0])
        assert pending.refresh_pending and not pending.by_symbol
        assert daily.schedule_home_daily_backfill(db, ["BRK.B"], sessions, now=clock[0])
        assert yahoo.call_count == 1
    finally:
        release.set()
    _wait(db)

    DatabaseManager.reset_instance()
    restarted = DatabaseManager(url)
    result = daily.read_home_daily_windows(restarted, ["BRK-B"], sessions, now=clock[0])
    assert not result.refresh_pending
    assert result.by_symbol["BRK.B"] == _window(sessions, clock[0])
    assert not daily.schedule_home_daily_backfill(restarted, ["BRK.B"], sessions, now=clock[0])
    yahoo.assert_called_once()
    with restarted.get_session() as session:
        bar = session.scalars(select(StockDaily)).one()
        assert (bar.close, bar.volume, bar.data_source) == (103, 30, "intraday")


def test_yahoo_splits_and_partial_supply_fall_back_as_an_entire_alpaca_window(store, monkeypatch):
    db, _, clock = store
    sessions = daily.home_daily_sessions(clock[0])
    columns = ["Close", "Volume", "Stock Splits"]
    regular = pd.DataFrame([[100, 200, 0]] * len(sessions), index=pd.to_datetime(sessions), columns=columns)
    split = regular.copy()
    split.iloc[7, 2] = 4
    partial = regular.iloc[:-1].copy()
    # The batch may pad one stock's missing day using another stock's index.
    frame = pd.concat({"MSFT": regular, "AAPL": split, "BRK-B": partial}, axis=1)
    yahoo = Mock(return_value=frame)
    monkeypatch.setattr("yfinance.download", yahoo)
    monkeypatch.setattr(daily, "_credentials", lambda: ("fixture-key", "fixture-secret"))
    alpaca_requests = []
    eastern = ZoneInfo("America/New_York")

    async def alpaca(codes, requested, close, _credentials):
        alpaca_requests.append(codes)
        assert requested == sessions
        assert close.tzinfo is not None
        return {"bars": {"AAPL": [
            {"t": datetime.combine(day, datetime.min.time(), tzinfo=eastern).isoformat(), "c": 280, "v": 500}
            for day in sessions
        ]}}

    monkeypatch.setattr(daily, "_request_alpaca", alpaca)
    assert daily.schedule_home_daily_backfill(db, ["MSFT", "AAPL", "BRK.B"], sessions, now=clock[0])
    _wait(db)
    result = daily.read_home_daily_windows(db, ["MSFT", "AAPL", "BRK.B"], sessions, now=clock[0])
    assert not result.refresh_pending
    assert result.by_symbol["MSFT"].source == "yfinance_adjusted"
    assert result.by_symbol["MSFT"].bars[sessions[-1]].volume == 200
    assert result.by_symbol["AAPL"].source == "alpaca_sip_all"
    assert set(result.by_symbol["AAPL"].bars.values()) == {daily.HomeDailyBar(280, 500)}
    assert result.by_symbol["BRK.B"].volume_status == "split_history_unavailable"
    assert sessions[-1] not in result.by_symbol["BRK.B"].bars
    assert all(b.volume is None for b in result.by_symbol["BRK.B"].bars.values())
    assert alpaca_requests == [("AAPL", "BRK.B")]
    assert yahoo.call_args.kwargs["end"] == "2026-11-28"
    assert yahoo.call_args.kwargs["auto_adjust"] and yahoo.call_args.kwargs["actions"]


def test_scheduler_archives_real_ohlcv_even_with_complete_local_daily_evidence(store, monkeypatch):
    db, url, clock = store
    clock[0] += timedelta(days=1)  # Weekend startup after the early Friday close.
    sessions = daily.home_daily_sessions(clock[0])
    with db.get_session() as session:
        session.add_all(StockDaily(
            code="AAPL", date=day, close=100, volume=200, data_source="YfinanceFetcher",
            updated_at=clock[0].astimezone().replace(tzinfo=None),
        ) for day in sessions)
        session.commit()
    existing = read_home_daily_evidence(db, ["AAPL"], now=clock[0]).by_symbol["AAPL"]
    assert existing.prices and existing.volumes
    assert not read_us_chart_bars(db, "AAPL", "1d", sessions[0], sessions[-1])

    frame = pd.DataFrame({"Open": 99, "High": 102, "Low": 98, "Close": 100, "Volume": 200, "Stock Splits": 0},
                         index=pd.to_datetime(sessions))
    yahoo = Mock(return_value=frame)
    monkeypatch.setattr("yfinance.download", yahoo)
    assert refresh_home_daily_coverage(db, ["AAPL"], now=clock[0])
    _wait(db)

    DatabaseManager.reset_instance()
    restarted = DatabaseManager(url)
    archived = read_us_chart_bars(restarted, "AAPL", "1d", sessions[0], sessions[-1])
    assert tuple(bar.session for bar in archived) == sessions
    assert archived[-1].values() == {"open": 99, "high": 102, "low": 98, "close": 100, "volume": 200}
    assert not refresh_home_daily_coverage(restarted, ["AAPL"], now=clock[0])
    yahoo.assert_called_once()


@pytest.mark.parametrize("action", [4, None])
def test_yahoo_archived_volume_excludes_split_and_unverified_windows(store, monkeypatch, action):
    db, _, clock = store
    sessions = daily.home_daily_sessions(clock[0])
    frame = pd.DataFrame({"Open": 99, "High": 102, "Low": 98, "Close": 100, "Volume": 200, "Stock Splits": 0.0},
                         index=pd.to_datetime(sessions))
    frame.loc[pd.Timestamp(sessions[7]), "Stock Splits"] = action
    monkeypatch.setattr("yfinance.download", lambda *a, **k: frame)
    assert daily.schedule_home_daily_backfill(db, ["AAPL"], sessions, now=clock[0])
    _wait(db)

    archived = read_us_chart_bars(db, "AAPL", "1d", sessions[0], sessions[-1])
    assert tuple(bar.session for bar in archived) == sessions
    assert all(bar.close == 100 for bar in archived)
    assert [bar.volume for bar in archived] == [None] * 8 + [200] * (len(sessions) - 8)
    window = daily.read_home_daily_windows(db, ["AAPL"], sessions, now=clock[0]).by_symbol["AAPL"]
    assert all(bar.volume is None for bar in window.bars.values())


def test_partial_volume_can_retry_without_overwriting_better_edition(store, monkeypatch):
    db, _, clock = store
    sessions = daily.home_daily_sessions(clock[0])
    originally_fetched = clock[0]
    partial = _window(sessions, originally_fetched, close=80, volume=None)
    partial = daily.HomeDailyWindow(partial.bars, partial.source, partial.fetched_at, "missing_volume")
    yahoo = Mock(side_effect=[{"MSFT": partial}, {}, {}])
    monkeypatch.setattr(daily, "_yahoo_windows", yahoo)

    def schedule():
        return daily.schedule_home_daily_backfill(db, ["MSFT"], sessions, now=clock[0])

    assert schedule()
    _wait(db)
    assert not schedule()
    for retry_delay in (4, 12):
        clock[0] += timedelta(hours=retry_delay)
        assert schedule()
        _wait(db)
    clock[0] += timedelta(hours=12)
    assert not schedule()
    remaining = daily.read_home_daily_windows(db, ["MSFT"], sessions, now=clock[0])
    assert remaining.by_symbol["MSFT"] == partial
    assert not remaining.refresh_pending
    assert yahoo.call_count == 3


def test_oversized_watchlist_rotates_to_never_attempted_symbols(store, monkeypatch):
    db, _, clock = store
    sessions = daily.home_daily_sessions(clock[0])
    symbols = [f"QQ{first}{second}" for first, second in product(ascii_uppercase, repeat=2)][:70]
    yahoo = Mock(return_value={})
    monkeypatch.setattr(daily, "_yahoo_windows", yahoo)
    assert daily.schedule_home_daily_backfill(db, symbols, sessions, now=clock[0])
    _wait(db)
    assert daily.schedule_home_daily_backfill(db, symbols, sessions, now=clock[0])
    _wait(db)
    first, second = [call.args[0] for call in yahoo.call_args_list]
    assert len(first) == 64
    assert len(second) == 6
    assert set(first).isdisjoint(second)
    assert set(first + second) == set(symbols)
    assert not daily.schedule_home_daily_backfill(db, symbols, sessions, now=clock[0])
