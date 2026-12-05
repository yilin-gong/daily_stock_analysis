"""Official BLS release parsing, Eastern dates and durable cache behavior."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from urllib.error import URLError

import pytest

from src.services import us_macro_calendar as calendar

NOW = datetime(2026, 12, 5, 3, tzinfo=timezone.utc)
ROWS = (
    ("October 2026", "Nov. 06, 2026", "08:30 AM"),
    ("November 2026", "Dec. 04, 2026", "08:30 AM"),
    ("December 2026", "Jan. 08, 2027", "08:30 AM"),
    ("March 2027", "Apr. 02, 2027", "08:30 AM"),
)


def _page(rows):
    body = "".join(f"<tr><td>{period}</td><td>{day}</td><td>{clock}</td></tr>" for period, day, clock in rows)
    return (
        '<table><tr><td>This table is unrelated</td></tr></table><table class="release-list">'
        "<tr><th>Reference Month</th><th>Release Date</th><th>Release Time</th></tr>"
        f"{body}</table>"
    ).encode()


@pytest.fixture
def store(tmp_path, monkeypatch):
    config = SimpleNamespace(database_path=str(tmp_path / "application.sqlite"))
    path = tmp_path / "application.sqlite.us-macro-calendar.sqlite3"
    stamp = [NOW]
    monkeypatch.setattr(calendar, "_now", lambda: stamp[0])
    yield config, path, stamp
    if (job := calendar._JOBS.get(path)) is not None:
        job.result(timeout=3)


def _complete(kind):
    return calendar._parse_schedule(kind, _page(ROWS))


def test_uses_actual_official_dates_ahead_and_behind_with_dst():
    events = calendar._parse_schedule("employment", _page((*ROWS, ("April 2027", "TBD", ""))))
    assert [row.reference_period for row in events] == ["2026-10", "2026-11", "2026-12", "2027-03"]
    assert events[2].scheduled_at.isoformat() == "2027-01-08T08:30:00-05:00"
    assert events[3].scheduled_at.isoformat() == "2027-04-02T08:30:00-04:00"
    assert events[2].source_url == "https://www.bls.gov/schedule/news_release/empsit.htm"
    amended, = calendar._parse_schedule("employment", _page((("December 2026", "Jan. 09, 2027", "8:45 a.m."),)))
    assert amended.id == events[2].id
    assert amended.date == date(2027, 1, 9)
    assert (amended.scheduled_at.hour, amended.scheduled_at.minute) == (8, 45)


@pytest.mark.parametrize(("body", "reason"), [
    (b"<html>Access denied</html>", "unrecognized_schedule"),
    (_page((("December 2026", "Jan. 32, 2027", "8:45 AM"),)), "unrecognized_release"),
    (_page((("December 2026", "Jan. 09, 2027", "TBD"),)), "empty_schedule"),
    (_page((ROWS[2], ("December 2026", "Jan. 09, 2027", "8:45 AM"))), "duplicate_reference_month"),
])
def test_malformed_and_unconfirmed_rows_do_not_become_appointments(body, reason):
    with pytest.raises(calendar._ScheduleError, match=reason):
        calendar._parse_schedule("cpi", body)


def test_cold_request_returns_promptly_and_cached_scope_is_inclusive(store, monkeypatch):
    config, path, _ = store
    started, release = Event(), Event()
    calls = []

    def fetch(kind):
        calls.append(kind)
        started.set()
        assert release.wait(3)
        return _complete(kind)

    monkeypatch.setattr(calendar, "_fetch_schedule", fetch)
    cold_only = calendar.get_us_macro_calendar(config=config, cache_only=True)
    assert cold_only.status == "unavailable"
    assert not cold_only.refresh_pending
    assert not path.exists()
    try:
        first = calendar.get_us_macro_calendar(config=config)
        assert first.status == "unavailable" and first.reason == "refresh_pending"
        assert first.refresh_pending
        assert started.wait(2)
        assert calendar.get_us_macro_calendar(config=config).refresh_pending
        assert calls == ["employment"]
    finally:
        release.set()
    calendar._JOBS[path].result(timeout=3)
    # A new serving instance uses durable state without retaining a Python job.
    with calendar._LOCK:
        calendar._JOBS.clear()
    snapshot = calendar.get_us_macro_calendar(config=config, start=date(2026, 12, 4), end=date(2027, 1, 8))
    assert (snapshot.status, snapshot.reason, snapshot.refresh_pending, snapshot.fetched_at) == ("ready", None, False, NOW)
    assert [row.date for row in snapshot.events] == [date(2026, 12, 4)] * 2 + [date(2027, 1, 8)] * 2
    assert calls == ["employment", "cpi"]


def test_partial_source_failure_retries_only_after_cooldown_and_preserves_old_events(store, monkeypatch):
    config, path, stamp = store
    calls = []

    def unavailable(kind):
        calls.append(kind)
        if kind == "cpi":
            raise URLError("simulated failure")
        return _complete(kind)

    monkeypatch.setattr(calendar, "_fetch_schedule", unavailable)
    calendar.get_us_macro_calendar(config=config)
    calendar._JOBS[path].result(timeout=3)
    partial = calendar.get_us_macro_calendar(config=config)
    assert (partial.status, partial.reason) == ("partial", "source_partial")
    assert {row.kind for row in partial.events} == {"employment"}
    stamp[0] += timedelta(minutes=20)
    assert not calendar.get_us_macro_calendar(config=config).refresh_pending
    assert calls == ["employment", "cpi"]

    stamp[0] += timedelta(minutes=15)
    monkeypatch.setattr(calendar, "_fetch_schedule", lambda kind: calls.append(kind) or _complete(kind))
    assert calendar.get_us_macro_calendar(config=config).refresh_pending
    calendar._JOBS[path].result(timeout=3)
    assert calls == ["employment", "cpi", "cpi"]
    assert calendar.get_us_macro_calendar(config=config).status == "ready"

    stamp[0] += timedelta(hours=13)
    monkeypatch.setattr(calendar, "_fetch_schedule", lambda kind: (_ for _ in ()).throw(URLError("simulated failure")))
    calendar.get_us_macro_calendar(config=config)
    calendar._JOBS[path].result(timeout=3)
    stale = calendar.get_us_macro_calendar(config=config, cache_only=True)
    assert (stale.status, stale.reason) == ("stale", "cached_schedule_stale")
    assert {row.kind for row in stale.events} == {"employment", "cpi"}

    stamp[0] += timedelta(days=8)
    expired = calendar.get_us_macro_calendar(config=config, cache_only=True)
    assert expired.status == "unavailable"
    assert not expired.events


def test_independent_workers_do_not_duplicate_same_bls_request(store, monkeypatch):
    config, path, _ = store
    started, release = Event(), Event()
    calls = []

    def fetch(kind):
        calls.append(kind)
        if kind == "employment":
            started.set()
            assert release.wait(3)
        return _complete(kind)

    monkeypatch.setattr(calendar, "_fetch_schedule", fetch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(calendar._refresh, path)
        try:
            assert started.wait(2)
            pool.submit(calendar._refresh, path).result(timeout=2)
            assert calls == ["employment", "cpi"]
        finally:
            release.set()
        first.result(timeout=3)
    outside = calendar.get_us_macro_calendar(config=config, cache_only=True, end=date(2027, 5, 1))
    assert (outside.status, outside.reason) == ("partial", "outside_published_range")
