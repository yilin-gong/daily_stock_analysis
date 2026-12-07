"""Lossless provider editions in existing SQLite chart archives."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from src.services import report_hourly_chart as hourly, report_technical_chart as technical, us_chart_archive as archive
from src.services.report_chart_price_cache import CachedChartPrices, claim_chart_prices, finish_chart_prices
from src.storage import DatabaseManager, ReportChartPriceWindow

_ET = ZoneInfo("America/New_York")
_START = datetime(2026, 12, 4, 9, 30, tzinfo=_ET)
_FIRST = _START.replace(hour=17)
_LATER = _FIRST + timedelta(hours=1)
_SLOTS = tuple(hourly._Slot(_START + timedelta(hours=i), _START + timedelta(hours=i + 1)) for i in range(3))


@pytest.fixture
def storage(tmp_path):
    DatabaseManager.reset_instance()
    url = f"sqlite:///{tmp_path / 'chart-sources.sqlite'}"
    try:
        yield DatabaseManager(url), url
    finally:
        DatabaseManager.reset_instance()


def _bar(slot, fetched, *, value=100, volume=500, source="Yahoo Finance", adjustment="split_dividend"):
    result = archive.chart_archive_bar(
        slot.start, slot.end,
        {"open": value, "high": value + 2, "low": value - 1, "close": value + 1, "volume": volume},
        source=source, adjustment=adjustment, fetched_at=fetched,
    )
    assert result is not None
    return result


def _history(db):
    return archive.read_us_chart_bars(db, "AAPL", "1h", _START.date(), _START.date())


def test_v1_history_and_other_adjustments_survive_newer_partial_provider_across_restart(storage):
    db, url = storage
    legacy_key = "us-bar-archive-v1:AAPL:1h:2026-12"
    existing = archive._encode(_bar(slot, _FIRST) for slot in _SLOTS)
    with db.get_session() as session:
        session.add(ReportChartPriceWindow(cache_key=legacy_key, payload=existing))
        session.commit()
    assert len(_history(db)) == 3

    older_slot_patch = _bar(_SLOTS[1], _LATER, value=37, adjustment="unadjusted")
    newest_slot_patch = _bar(_SLOTS[-1], _LATER, value=50, source="Alpaca SIP", adjustment="split")
    assert archive.save_us_chart_bars(db, "1h", {"AAPL.US": (older_slot_patch, newest_slot_patch)})
    DatabaseManager.reset_instance()
    reopened = DatabaseManager(url)
    with reopened.get_session() as session:
        assert session.get(ReportChartPriceWindow, legacy_key).payload == existing
        assert session.get(ReportChartPriceWindow, "us-bar-archive-v2:AAPL:1h:2026-12") is not None
    bars = _history(reopened)
    cohorts = {(rows[0].source, rows[0].adjustment): len(rows) for rows in archive.chart_archive_editions(bars)}
    assert cohorts == {("Yahoo Finance", "split_dividend"): 3, ("Alpaca SIP", "split"): 1, ("Yahoo Finance", "unadjusted"): 1}
    visible = hourly._archived_edition(reopened, "AAPL", _SLOTS, _LATER)
    assert visible.source == "Yahoo Finance" and visible.price_basis == "provider_adjusted"
    assert [row["close"] for row in visible.bars] == [101, 101, 101]


def test_same_observation_conflicts_do_not_replace_and_only_a_newer_revision_can_withdraw_volume(storage):
    db, _ = storage
    first = _bar(_SLOTS[0], _FIRST)
    assert archive.save_us_chart_bars(db, "1h", {"AAPL": (first,)})
    assert archive.save_us_chart_bars(db, "1h", {"AAPL": (
        _bar(_SLOTS[0], _FIRST, value=999),
        _bar(_SLOTS[1], _FIRST, value=200), _bar(_SLOTS[1], _FIRST, value=300),
    )})
    assert _history(db) == (first,)

    newest = _bar(_SLOTS[0], _LATER, value=60, volume=None)
    assert archive.save_us_chart_bars(db, "1h", {"AAPL": (newest,)})
    assert archive.save_us_chart_bars(db, "1h", {"AAPL": (first,)})
    assert _history(db) == (newest,)


def test_new_price_correction_can_supersede_equal_coverage_old_hourly_cache(storage, monkeypatch):
    db, _ = storage
    original = tuple(_bar(slot, _FIRST) for slot in _SLOTS)
    assert archive.save_us_chart_bars(db, "1h", {"AAPL": original})
    old = hourly._archived_edition(db, "AAPL", _SLOTS, _FIRST)
    key = hourly._cache_key("AAPL", _SLOTS)
    before = json.loads(hourly._encode(old, key))
    before.pop("adjustment")  # Previously written rolling hourly caches are unchanged on disk.
    claim = claim_chart_prices(db, key)
    assert finish_chart_prices(db, key, claim.token, payload=json.dumps(before), complete=True)

    revised = tuple(_bar(slot, _LATER, value=47, volume=None) for slot in _SLOTS)
    assert archive.save_us_chart_bars(db, "1h", {"AAPL": revised})

    def download(*_args):
        raise AssertionError("do not reread this provider just to recover a stored revision")

    monkeypatch.setattr(hourly, "_download", download)
    result, pending = hourly._resolve(db, "AAPL", _SLOTS, _LATER)
    assert not pending and result.source == "Yahoo Finance" and result.price_cache == "reused"
    assert [row["close"] for row in result.bars] == [48, 48, 48]
    assert all(row["volume"] is None for row in result.bars)


def test_cached_edition_retains_reported_unadjusted_basis_without_stitching(storage):
    db, _ = storage
    raw = tuple(_bar(slot, _FIRST, adjustment="unadjusted") for slot in _SLOTS)
    one_adjusted = _bar(_SLOTS[-1], _FIRST, value=30)
    assert archive.save_us_chart_bars(db, "1h", {"AAPL": (*raw, one_adjusted)})
    selected = hourly._archived_edition(db, "AAPL", _SLOTS, _FIRST)
    assert selected.price_basis == "unadjusted"
    assert [row["close"] for row in selected.bars] == [101, 101, 101]

    key = hourly._cache_key("AAPL", _SLOTS)
    restored = hourly._cached(CachedChartPrices(hourly._encode(selected, key), _FIRST.timestamp(), None), key, _SLOTS)
    assert restored.price_basis == "unadjusted" and restored.bars == selected.bars


def test_watchlist_technical_chart_http_uses_completed_archives_without_a_report(storage, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.deps import get_database_manager
    from api.v1.endpoints import stocks

    db, _ = storage
    at = datetime(2026, 11, 27, 13, 40, tzinfo=_ET)  # Black Friday: 13:00 close.
    anchor = technical._anchor("us", at - timedelta(minutes=30), None)
    raw_day_candles = [
        (day, {"open": 100 + i, "high": 103 + i, "low": 99 + i, "close": 101 + i, "volume": 600 + i})
        for i, day in enumerate(anchor.sessions)
    ]
    days = archive.daily_chart_archive_bars(raw_day_candles, source="Yahoo Finance", adjustment="split_dividend", fetched_at=at)
    slots = hourly._slots(at - timedelta(minutes=16))
    hours = tuple(_bar(slot, at, value=200 + i) for i, slot in enumerate(slots))
    assert archive.save_us_chart_bars(db, "1d", {"AAPL": days})
    assert archive.save_us_chart_bars(db, "1h", {"AAPL": hours})

    fetches = []

    def reject_provider(*args, **kwargs):
        fetches.append((args, kwargs))
        raise AssertionError("complete saved watchlist charts should not fetch from an upstream provider")

    monkeypatch.setattr(technical, "_provider_window", reject_provider)
    monkeypatch.setattr(hourly, "_download", reject_provider)
    monkeypatch.setattr(
        stocks, "load_watchlist_technical_chart",
        lambda *a, **kw: technical.load_watchlist_technical_chart(*a, now=at, **kw),
    )
    app = FastAPI()
    app.include_router(stocks.router, prefix="/api/v1/stocks")
    app.dependency_overrides[get_database_manager] = lambda: db
    route = "/api/v1/stocks/watchlist/technical-chart"
    with TestClient(app) as client:
        day = client.get(route, params={"code": "AAPL.US"})
        hour = client.get(route, params={"code": "AAPL", "interval": "1h", "limit": 20})
        unknown = client.get(route, params={"code": "0700.HK", "interval": "1h"})
        assert client.get(route, params={"code": "AAPL", "interval": "5m"}).status_code == 422
        assert client.get(route, params={"code": "AAPL", "limit": 1}).status_code == 422

    assert day.status_code == hour.status_code == unknown.status_code == 200
    day, hour, unknown = day.json(), hour.json(), unknown.json()
    for payload in (day, hour):
        assert payload["stock_code"] == "AAPL" and payload["market"] == "us"
        assert payload["source"] == "Yahoo Finance" and payload["price_cache"] == "reused"
        assert payload["as_of_session"] == "2026-11-27"
        assert "report_id" not in payload and "report_at" not in payload and "warmup_bars" not in payload
        assert payload["indicators"]["ema"]["periods"] == [20, 50]
        assert payload["bars"][-1]["ema50"] is not None
    assert day["interval"] == "1d" and len(day["bars"]) == 60
    assert day["bars"][-1]["date"] == day["as_of_session"]
    assert hour["interval"] == "1h" and len(hour["bars"]) == 20
    assert hour["as_of_at"] == "2026-11-27T13:00:00-05:00"
    assert hour["bars"][-1]["timestamp"] == "2026-11-27T12:30:00-05:00"
    assert hour["bars"][-1]["ended_at"] == hour["as_of_at"] and hour["bars"][-1]["shortened"]
    assert hour["momentum_indicators"]["points"][-1]["timestamp"] == hour["bars"][-1]["timestamp"]
    assert unknown["reason"] == "unsupported_asset" and unknown["bars"] == []
    assert fetches == []
