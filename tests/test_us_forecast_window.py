"""Public forecast windows must start after the actual archive timestamp."""

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.repositories.stock_repo import StockRepository
from src.services.us_forecast_window import forecast_window, forecast_window_return


@pytest.mark.parametrize(("archive", "horizon", "expected"), [
    ("2024-11-29T09:29:59-05:00", 1, ("2024-11-29",)),
    ("2024-11-29T09:30:00-05:00", 1, ("2024-12-02",)),
    ("2024-11-29T12:00:00-05:00", 1, ("2024-12-02",)),
    ("2024-11-28T16:05:00-05:00", 2, ("2024-11-29", "2024-12-02")),
    ("2024-03-08T20:30:00-05:00", 2, ("2024-03-11", "2024-03-12")),
    ("2024-03-11T13:29:59+00:00", 1, ("2024-03-11",)),
    ("2024-03-11T13:30:00+00:00", 1, ("2024-03-12",)),
])
def test_first_regular_open_must_be_strictly_after_archive_including_dst_and_holidays(archive, horizon, expected):
    assert forecast_window(datetime.fromisoformat(archive), horizon) == tuple(date.fromisoformat(day) for day in expected)


def test_unknown_archive_time_or_calendar_cannot_yield_a_window(monkeypatch):
    assert forecast_window(datetime(2024, 12, 2, 8), 1) is None
    known = datetime.fromisoformat("2024-12-02T08:00:00-05:00")
    assert forecast_window(known, 0) is None
    assert forecast_window(known, True) is None
    monkeypatch.setattr("src.services.us_forecast_window.get_trading_dates", lambda *args: None)
    assert forecast_window(known, 1) is None


def _bar(day, *, opens=100.0, closes=90.0, source="YfinanceFetcher", batch="2024-12-02T16:10:00-05:00"):
    return SimpleNamespace(
        date=day, open=opens, close=closes, data_source=source, updated_at=datetime.fromisoformat(batch),
    )


def _repo(*by_code):
    repository = Mock(spec=StockRepository)
    rows = dict(by_code)
    repository.get_daily_on_dates.side_effect = lambda *, code, dates: {
        bar.date: bar for bar in rows.get(code, ()) if bar.date in dates
    }
    return repository


def test_percent_uses_entry_open_not_earlier_close_and_requires_same_alias_batch():
    sessions = date(2024, 11, 29), date(2024, 12, 2)
    entry = _bar(sessions[0], opens=100.0, closes=116.0)
    exit = _bar(sessions[1], opens=115.0, closes=90.0)
    as_of = datetime.fromisoformat("2024-12-02T16:11:00-05:00")
    split = _repo(("BRK-B", [entry]), ("BRK.B", [exit]))
    assert forecast_window_return(split, ("BRK-B", "BRK.B"), sessions, as_of) is None

    repo = _repo(("BRK-B", [entry]), ("BRK.B", [entry, exit]))
    assert forecast_window_return(repo, ("BRK-B", "BRK.B"), sessions, as_of) == pytest.approx(-10)


@pytest.mark.parametrize("edition", [
    {"batch": "2024-12-02T15:59:00-05:00"},
    {"batch": "2024-12-02T16:12:00-05:00"},
    {"source": "Manual"},
    {"opens": float("nan")},
    {"closes": 0.0},
])
def test_invalid_prices_or_unverifiable_editions_do_not_score(edition):
    day = date(2024, 12, 2)
    repo = _repo(("AAPL", [_bar(day, **edition)]))
    as_of = datetime.fromisoformat("2024-12-02T16:11:00-05:00")
    assert forecast_window_return(repo, ("AAPL",), (day,), as_of) is None


def test_early_close_requires_real_scheduled_end_and_post_close_provider_edition():
    day = date(2024, 11, 29)
    repo = _repo(("AAPL", [_bar(day, batch="2024-11-29T13:00:15-05:00")]))
    assert forecast_window_return(repo, ("AAPL",), (day,), datetime.fromisoformat("2024-11-29T12:59:59-05:00")) is None
    repo.get_daily_on_dates.assert_not_called()
    assert forecast_window_return(repo, ("AAPL",), (day,), datetime.fromisoformat("2024-11-29T13:00:00-05:00")) is None
    assert forecast_window_return(repo, ("AAPL",), (day,), datetime.fromisoformat("2024-11-29T13:00:15-05:00")) == pytest.approx(-10)


def test_missing_session_or_mixed_adjustment_editions_are_not_spliced():
    days = date(2024, 11, 27), date(2024, 12, 2)
    as_of = datetime.fromisoformat("2024-12-02T17:00:00-05:00")
    first, last = _bar(days[0]), _bar(days[1])
    repo = _repo(("AAPL", [first, last]))
    assert forecast_window_return(repo, ("AAPL",), days, as_of) is None
    repo.get_daily_on_dates.assert_not_called()

    prior = _bar(date(2024, 11, 29), batch="2024-12-02T16:09:59-05:00")
    repo = _repo(("AAPL", [prior, last]))
    assert forecast_window_return(repo, ("AAPL",), (prior.date, last.date), as_of) is None
