from concurrent.futures import Future
from datetime import date, datetime, timedelta, timezone

import requests

from src.services import us_fomc_calendar as fomc


_CALENDAR_HTML = b"""
<div class="panel panel-default">
 <div class="panel-heading"><h4><a id="fed26">2026 FOMC Meetings</a></h4></div>
 <div class="row fomc-meeting">
  <div class="fomc-meeting__month"><strong>September</strong></div>
  <div class="fomc-meeting__date">15-16*</div>
  <a href="/newsevents/pressreleases/monetary20260916a.htm">HTML</a>
 </div>
 <div class="row fomc-meeting">
  <div class="fomc-meeting__month"><strong>October</strong></div>
  <div class="fomc-meeting__date">27-28</div>
  <a href="https://not-the-fed.example/newsevents/pressreleases/monetary20261028a.htm">HTML</a>
  <a href="/newsevents/pressreleases/monetary20261028a.htm">HTML</a>
  <a href="/monetarypolicy/fomcminutes20261028.htm">HTML</a>
 </div>
 <div class="row fomc-meeting">
  <div class="fomc-meeting__month"><strong>December</strong></div>
  <div class="fomc-meeting__date">8-9*</div>
  <a href="/newsevents/pressreleases/monetary20261209a.htm">Do not read an unpublished statement</a>
 </div>
 <div class="row fomc-meeting">
  <div class="fomc-meeting__month"><strong>December</strong></div>
  <div class="fomc-meeting__date">29 (notation vote)</div>
 </div>
</div>
<div class="panel panel-default">
 <div class="panel-heading"><h4><a id="fed27">2027 FOMC Meetings</a></h4></div>
 <div class="row fomc-meeting">
  <div class="fomc-meeting__month"><strong>Jan/Feb</strong></div>
  <div class="fomc-meeting__date">31-1</div>
 </div>
</div>
"""
_NOW = datetime(2026, 12, 5, 2, tzinfo=timezone.utc)
_MINUTES = "It was agreed that the next meeting of the Committee would be held on Tuesday–Wednesday, December 8–9, 2026."


def _statement(day: str, target: str, time_zone: str = "EDT") -> bytes:
    return f"""
<article><div id="article">
 <p class="article__time">{day}</p>
 <h3 class="title">Federal Reserve issues FOMC statement</h3>
 <p class="releaseTime">For release at 2:00 p.m. {time_zone}</p>
 <p>The Committee decided to maintain the target range for the federal funds rate at {target} percent.</p>
 <p>Voting against the monetary policy action was someone who favored 20 to 21 percent.</p>
</div></article>""".encode()


def test_calendar_confirmation_and_future_url_handling(monkeypatch):
    calls = []

    def read(url):
        calls.append(url)
        return _CALENDAR_HTML if url == fomc._CALENDAR else f"<p>{_MINUTES}</p>".encode()

    monkeypatch.setattr(fomc, "_read_page", read)
    loaded = fomc._fetch_calendar(_NOW)
    events = {event.starts_on: event for event in loaded.events}
    december = events[date(2026, 12, 8)]
    assert december.ends_on == date(2026, 12, 9)
    assert december.event_id == "fomc:2026-12-08"
    assert december.status == "scheduled"
    assert december.statement_url is december.scheduled_at is december.decision is None
    assert december.source_url == f"{fomc._CALENDAR}#fed26"
    assert events[date(2027, 1, 31)].ends_on == date(2027, 2, 1)
    assert events[date(2027, 1, 31)].status == "tentative"
    assert loaded.covered_years == {2026, 2027}
    assert calls == [fomc._CALENDAR, f"{fomc._BASE}/monetarypolicy/fomcminutes20261028.htm"]


def test_recent_result_uses_only_exact_fed_statement_and_prior_range(monkeypatch):
    october = f"{fomc._BASE}/newsevents/pressreleases/monetary20261028a.htm"
    september = f"{fomc._BASE}/newsevents/pressreleases/monetary20260916a.htm"
    pages = {
        fomc._CALENDAR: _CALENDAR_HTML,
        october: _statement("October 28, 2026", "3-3/4 to 4"),
        september: _statement("September 16, 2026", "3.5 to 3.75").replace(
            b"rate at", b"rate by 1/4 percentage point to",
        ),
    }
    monkeypatch.setattr(fomc, "_read_page", pages.__getitem__)
    loaded = fomc._fetch_calendar(datetime(2026, 10, 28, 18, tzinfo=timezone.utc))
    current = loaded.events[1].decision
    assert current.published_on == date(2026, 10, 28)
    assert current.released_at.isoformat() == "2026-10-28T14:00:00-04:00"
    assert (current.target_low, current.target_high) == (3.75, 4.0)
    assert (current.previous_target_low, current.previous_target_high) == (3.5, 3.75)
    assert (current.source_url, current.previous_source_url) == (october, september)
    # Even a present, valid link cannot provide an actual ahead of its explicit release timestamp.
    early = fomc._fetch_calendar(datetime(2026, 10, 28, 17, 50, tzinfo=timezone.utc))
    assert early.events[1].decision is None


def test_mismatched_statement_does_not_make_meeting_unavailable(monkeypatch):
    def read(url):
        if url == fomc._CALENDAR:
            return _CALENDAR_HTML
        return _statement("October 29, 2026", "3-3/4 to 4")

    monkeypatch.setattr(fomc, "_read_page", read)
    loaded = fomc._fetch_calendar(datetime(2026, 10, 28, 19, tzinfo=timezone.utc))
    assert loaded.events[1].statement_url
    assert loaded.events[1].decision is None


def test_cached_empty_window_overlap_and_failed_refresh_coalescing(monkeypatch):
    meetings, years = fomc._parse_calendar(_CALENDAR_HTML, date(2026, 12, 4))
    ready = _NOW - timedelta(hours=5)
    calls = []

    class Pool:
        job = Future()

        def submit(self, function, now):
            calls.append((function, now))
            return self.job

    pool = Pool()
    monkeypatch.setattr(fomc, "_POOL", pool)
    monkeypatch.setattr(fomc, "_CACHE", None)
    monkeypatch.setattr(fomc, "_JOB", None)
    monkeypatch.setattr(fomc, "_RETRY_AT", None)

    start = date(2026, 12, 9)
    end = date(2026, 12, 10)
    lookup = fomc.get_us_fomc_calendar
    assert lookup(start, end, allow_network=False, now=_NOW).status == "unavailable"
    assert lookup(start, end, now=_NOW).status == "pending"
    assert lookup(start, end, now=_NOW).refresh_pending
    assert calls == [(fomc._fetch_calendar, _NOW)]

    pool.job.set_result(fomc._Calendar(tuple(x.event for x in meetings), years, ready))
    same_day = lookup(start, end, now=_NOW)
    assert same_day.status == "ready"
    assert [event.starts_on for event in same_day.events] == [date(2026, 12, 8)]
    empty = lookup(date(2026, 12, 10), end, now=_NOW)
    assert empty.status == "ready" and not empty.events
    assert lookup(date(2028, 1, 1), date(2028, 1, 17), now=_NOW).status == "unavailable"
    assert len(calls) == 1

    pool.job = Future()
    later = _NOW + timedelta(hours=2)
    stale = lookup(start, end, now=later)
    assert stale.status == "stale" and stale.refresh_pending
    pool.job.set_exception(requests.ConnectionError())
    backoff = lookup(start, end, now=later + timedelta(minutes=1))
    assert backoff.status == "stale" and not backoff.refresh_pending
    assert backoff.fetched_at == ready and backoff.events == same_day.events
    assert len(calls) == 2
