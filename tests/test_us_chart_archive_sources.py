"""Lossless provider editions in existing SQLite chart archives."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from src.services import report_hourly_chart as hourly, us_chart_archive as archive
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
