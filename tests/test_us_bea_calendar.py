"""BEA national GDP/PCE scheduling, release attribution and year-rollover caching."""

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from src.services import us_bea_calendar as bea
from src.services import us_macro_calendar as cache

NOW = datetime(2026, 12, 5, 3, tzinfo=timezone.utc)
GDP_SECOND = "GDP (Second Estimate) and Corporate Profits, 3rd Quarter 2026"
GDP_THIRD = "GDP (Third Estimate), Industries, Corporate Profits, State GDP, and State Personal Income, 3rd Quarter 2026"
CURRENT_ROWS = (
    ("November 25", GDP_SECOND, "/news/2026/gdp-second-estimate-and-corporate-profits-3rd-quarter-2026"),
    ("December 10", "Real Personal Consumption Expenditures by State, 2025", ""),
    ("December 15", "Gross Domestic Product by State, 3rd Quarter 2026", ""),
    ("December 23", GDP_THIRD, ""),
    ("December 23", "Personal Income and Outlays, November 2026", ""),
)
NEXT_ROWS = (
    ("January 28", "GDP (Advance Estimate), 4th Quarter and Year 2026", ""),
    ("January 28", "Personal Income and Outlays, December 2026", ""),
    ("March 26", "Personal Income and Outlays, February 2027", "https://example.org/news/2027/fake"),
)


def _page(year, rows):
    entries = "".join(
        f'<tr><td class="scheduled-date no-wrap"><div class="release-date">{day}</div><small>8:30 AM</small></td>'
        f'<td>News</td><td class="release-title">{title}</td>'
        f'<td class="views-field-field-scheduled-release-url"><a href="{link}">View</a></td></tr>'
        for day, title, link in rows
    )
    return (
        f'<table id="release-schedule-table"><thead><tr><th>Year {year}</th></tr></thead><tbody>{entries}</tbody></table>'
    ).encode()


def test_national_events_use_exact_eastern_time_and_published_link():
    rows = bea._parse_bea_schedule(_page(2026, CURRENT_ROWS), year=2026, source_url=bea._CURRENT)
    assert [(row.kind, row.reference_period) for row in rows] == [
        ("gdp", "2026-Q3"), ("gdp", "2026-Q3"), ("pce", "2026-11"),
    ]
    assert rows[0].id == "bea:gdp:2026-Q3:second"
    assert rows[1].id == "bea:gdp:2026-Q3:third"
    assert rows[1].title == GDP_THIRD
    assert rows[0].source_url.endswith("/news/2026/gdp-second-estimate-and-corporate-profits-3rd-quarter-2026")
    assert rows[1].scheduled_at.isoformat() == rows[2].scheduled_at.isoformat() == "2026-12-23T08:30:00-05:00"
    assert rows[1].source_url == bea._CURRENT
    assert rows[2].source == "bea"


def test_next_year_keeps_prior_reference_year_and_rejects_other_hosts():
    events = bea._parse_bea_schedule(_page(2027, NEXT_ROWS), year=2027, source_url=bea._NEXT)
    assert [(event.kind, event.reference_period) for event in events] == [
        ("gdp", "2026-Q4"), ("pce", "2026-12"), ("pce", "2027-02"),
    ]
    assert events[0].date == date(2027, 1, 28)
    assert events[2].source_url == bea._NEXT
    assert events[2].scheduled_at.isoformat() == "2027-03-26T08:30:00-04:00"
    with pytest.raises(bea._ScheduleError, match="unexpected_schedule_year"):
        bea._parse_bea_schedule(_page(2026, CURRENT_ROWS), year=2027, source_url=bea._NEXT)


def test_only_requested_years_are_fetched_and_results_survive_in_cache(tmp_path, monkeypatch):
    config = SimpleNamespace(database_path=str(tmp_path / "db.sqlite"))
    path = tmp_path / "db.sqlite.us-bea-calendar.sqlite3"
    monkeypatch.setattr(cache, "_now", lambda: NOW)
    calls = []

    def fetch(url):
        calls.append(url)
        return _page(2026, CURRENT_ROWS) if url == bea._CURRENT else _page(2027, NEXT_ROWS)

    monkeypatch.setattr(bea, "_fetch_schedule_html", fetch)
    assert not bea.get_us_bea_calendar(config=config, now=NOW, cache_only=True).refresh_pending
    assert not path.exists()
    first = bea.get_us_bea_calendar(config=config, now=NOW, start=date(2026, 11, 20), end=date(2027, 1, 29))
    assert first.refresh_pending
    cache._JOBS[path].result(timeout=3)
    loaded = bea.get_us_bea_calendar(config=config, now=NOW, start=date(2026, 11, 20), end=date(2027, 1, 29))
    assert loaded.status == "ready"
    assert calls == [bea._CURRENT, bea._NEXT]
    assert len(loaded.events) == 5
    assert loaded.events[0].date == date(2026, 11, 25)
    assert loaded.events[-1].date == date(2027, 1, 28)


def _article(title, release, paragraph, heading, columns, numbers):
    cells = lambda tag, values: "".join(f"<{tag}>{value}</{tag}>" for value in values)
    return (
        f'<h1>{title}</h1><div class="field--name-field-release-date">{release}</div>'
        f'<div id="home"><p>{paragraph}</p><table><tr><th>{heading}</th></tr>'
        f"<tr>{cells('th', columns)}</tr><tr>{cells('td', numbers)}</tr></table></div>"
    ).encode()


def test_published_metrics_match_period_date_and_units_instead_of_previous_estimate():
    rows = (
        CURRENT_ROWS[0],
        ("November 25", "Personal Income and Outlays, October 2026", "/news/2026/personal-income-and-outlays-october-2026"),
    )
    gdp, pce = bea._parse_bea_schedule(_page(2026, rows), year=2026, source_url=bea._CURRENT)
    published = "EMBARGOED UNTIL RELEASE AT 8:30 a.m. EST, Wednesday, November 25, 2026"
    gdp_content = _article(
        GDP_SECOND, published, "In the second quarter, real GDP increased 2.2 percent.",
        "Real GDP and Related Measures [Percent change (SAAR) from 2026:Q2 to 2026:Q3]",
        ("", "Advance Estimate", "Second Estimate"), ("Real GDP", "3.4", "4.3"),
    )
    pce_content = _article(
        pce.title, published, "The PCE price index for October increased 0.3 percent.",
        "Personal Income and Related Measures [Percent change from preceding month]",
        ("", "September", "October"), ("PCE price index", "0.5", "0.3"),
    )
    gdp_metric = bea._published_metric(gdp, gdp_content)
    pce_metric = bea._published_metric(pce, pce_content)
    assert (gdp_metric.key, gdp_metric.actual, gdp_metric.previous, gdp_metric.previous_reference_period) == (
        "gdp_growth", 4.3, 2.2, "2026-Q2",
    )
    assert (pce_metric.key, pce_metric.actual, pce_metric.previous, pce_metric.previous_reference_period) == (
        "pce_mom", 0.3, 0.5, "2026-09",
    )
    assert bea._published_metric(gdp, gdp_content.replace(b"November 25", b"November 24")) is None
    assert bea._published_metric(pce, pce_content.replace(b"September", b"August")) is None


def test_official_results_are_persisted_after_the_actual_release(tmp_path, monkeypatch):
    from zoneinfo import ZoneInfo

    now = datetime(2026, 11, 25, 9, tzinfo=ZoneInfo("America/New_York"))
    monkeypatch.setattr(cache, "_now", lambda: now)
    config = SimpleNamespace(database_path=str(tmp_path / "db.sqlite"))
    path = tmp_path / "db.sqlite.us-bea-calendar.sqlite3"
    calls = []

    def fetch(url):
        calls.append(url)
        if url == bea._CURRENT:
            return _page(2026, CURRENT_ROWS)
        return _article(
            GDP_SECOND, "Wednesday, November 25, 2026", "In the second quarter, real GDP increased 2.2 percent.",
            "Real GDP and Related Measures [Percent change (SAAR) from 2026:Q2 to 2026:Q3]",
            ("", "Advance Estimate", "Second Estimate"), ("Real GDP", "3.4", "4.3"),
        )

    monkeypatch.setattr(bea, "_fetch_schedule_html", fetch)
    bea.get_us_bea_calendar(config=config, now=now)
    cache._JOBS[path].result(timeout=3)
    warm = bea.get_us_bea_calendar(config=config, now=now, cache_only=True)
    recent = next(event for event in warm.events if event.id == "bea:gdp:2026-Q3:second")
    assert recent.metrics[0].actual == 4.3
    assert recent.metrics[0].previous_source_url == recent.source_url
    assert calls == [bea._CURRENT, recent.source_url]
