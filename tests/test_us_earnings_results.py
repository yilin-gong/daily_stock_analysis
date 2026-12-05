from datetime import date, datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace

import pytest

from src.services import us_earnings_results as earnings
from src.services.us_public_earnings import write_earnings_observations


NOW = datetime(2026, 12, 5, 18, tzinfo=timezone.utc)
START = date(2026, 11, 28)
END = date(2026, 12, 20)


def _yahoo_html():
    return """
    <html><table><thead><tr><th>Symbol</th><th>Company</th><th>Earnings Date</th>
    <th>EPS Estimate</th><th>Reported EPS</th><th>Surprise (%)</th></tr></thead><tbody>
    <tr><td>MSFT</td><td>Synthetic mismatch</td><td>December 3, 2026 at 4 PM EST</td><td>88</td><td>99</td><td>0</td></tr>
    <tr><td>AAPL</td><td>Synthetic future</td><td>December 9, 2026 at 4 PM EST</td><td>0.25</td><td>-</td><td>-</td></tr>
    <tr><td>AAPL</td><td>Synthetic recent</td><td>December 3, 2026 at 4 PM EST</td><td>1.25</td><td>0</td><td>-</td></tr>
    <tr><td>AAPL</td><td>Synthetic prior</td><td>September 3, 2026 at 4 PM EDT</td><td>1.33</td><td>-0.40</td><td>-</td></tr>
    <tr><td>AAPL</td><td>Invalid date</td><td>2099-080-37</td><td>2</td><td>4</td><td>-</td></tr>
    </tbody></table></html>
    """


def _snapshot(config, *symbols, **options):
    return earnings.get_holding_earnings_results(symbols, config=config, now=NOW, start=START, end=END, **options)


def test_yahoo_history_binds_exact_symbol_and_announcement_and_keeps_prior_actual():
    raw = earnings._yahoo_rows("AAPL", _yahoo_html())
    assert raw is not None
    assert len(raw) == 3
    recent, upcoming = earnings._results(raw, START, END, NOW.astimezone(earnings._NY))
    # The provider orders its issuer page newest first. Sort by announcement for public display.
    by_day = {row["report_date"]: row for row in (recent, upcoming)}
    actual = by_day["2026-12-03"]
    assert (actual["time_of_day"], actual["result_status"], actual["date_certainty"]) == ("after_close", "published", "confirmed")
    assert actual["occurred_at"] is None  # Yahoo supplied an hour only, not the exact announcement minute.
    eps = actual["metrics"][0]
    assert (eps["actual"], eps["consensus"], eps["previous"]) == (0, 1.25, -.4)
    assert (eps["unit"], eps["currency"]) == ("per_share", None)
    assert len(actual["metrics"]) == 1
    future = by_day["2026-12-09"]
    assert (future["result_status"], future["date_certainty"]) == ("awaiting_release", "estimated")
    assert future["metrics"][0]["actual"] is None
    assert future["metrics"][0]["consensus"] == .25


def test_finnhub_revenue_requires_matching_release_and_uses_explicit_metadata():
    rows = earnings._finnhub_rows({"earningsCalendar": [
        {"symbol": "MSFT", "date": "2026-12-03", "revenueActual": 9, "revenueEstimate": 10},
        {"symbol": "AAPL", "date": "2026-12-03", "revenueActual": 51_000_000_000,
         "revenueEstimate": 50_000_000_000, "epsActual": 2, "epsEstimate": 1.9,
         "year": 2026, "quarter": 4, "currency": "USD", "hour": "amc", "fiscalDateEnding": "2026-09-30",
         "epsEstimateCount": 27},
        {"symbol": "AAPL", "date": "2026-09-30", "revenueActual": 123},
    ]}, {"AAPL"}, START, END)
    assert rows is not None
    records = earnings._results(rows["AAPL"], START, END, NOW.astimezone(earnings._NY))
    assert len(records) == 1
    result = records[0]
    assert (result["fiscal_period_end"], result["reference_period"], result["report_date"]) == (
        "2026-09-30", "FY2026 Q4", "2026-12-03",
    )
    metrics = {row["key"]: row for row in result["metrics"]}
    assert (metrics["revenue"]["actual"], metrics["revenue"]["consensus"], metrics["revenue"]["unit"]) == (
        51_000_000_000, 50_000_000_000, "usd",
    )
    assert metrics["eps"]["consensus_count"] == 27
    assert "consensus_count" not in metrics["revenue"]
    assert result["source_url"] == "https://finnhub.io/docs/api/earnings-calendar"


def test_early_close_before_after_hours_does_not_expose_reported_actual():
    candidate = {"symbol": "AAPL", "report_date": "2026-11-27", "time_of_day": "after_close",
                 "source": "finnhub", "source_url": earnings._FINNHUB_SOURCE, "eps_actual": 1.25, "eps_consensus": 1}
    day = date(2026, 11, 27)
    before_close = datetime(2026, 11, 27, 12, 59, tzinfo=earnings._NY)
    [before] = earnings._results([candidate], day, day, before_close)
    [after] = earnings._results([candidate], day, day, before_close + timedelta(minutes=2))
    assert (before["result_status"], before["metrics"][0]["actual"]) == ("awaiting_release", None)
    assert (after["result_status"], after["metrics"][0]["actual"]) == ("published", 1.25)


def test_cache_only_is_local_and_requests_coalesce_and_persist(tmp_path, monkeypatch):
    config = SimpleNamespace(database_path=tmp_path / "portfolio.sqlite", finnhub_api_key="fixture-token")
    started, release = Event(), Event()
    calls = []

    def yahoo(symbol):
        calls.append(symbol)
        started.set()
        assert release.wait(5)
        return earnings._yahoo_rows(symbol, _yahoo_html())

    def unexpected(*args):
        pytest.fail("Healthy public EPS must not incur a Finnhub lookup")

    monkeypatch.setattr(earnings, "_fetch_yahoo", yahoo)
    monkeypatch.setattr(earnings, "_fetch_finnhub", unexpected)
    monkeypatch.setattr(earnings, "_now", lambda: NOW)
    assert _snapshot(config, "aapl.US", cache_only=True).items == []
    assert not calls
    assert not earnings._cache_path(config).exists()
    try:
        pending = _snapshot(config, "AAPL", "aapl.US", "600519")
        assert pending.pending_codes == {"AAPL"}
        assert started.wait(5)
        assert _snapshot(config, "AAPL").pending_codes == {"AAPL"}
        assert calls == ["AAPL"]
    finally:
        release.set()
    with earnings._LOCK:
        job = earnings._JOBS[earnings._cache_path(config)]
    job.result(timeout=5)
    with earnings._LOCK:
        earnings._JOBS.pop(earnings._cache_path(config))
    ready = _snapshot(config, "AAPL", cache_only=True)
    assert not ready.pending_codes
    assert len(ready.items) == 2
    assert calls == ["AAPL"]


def test_optional_finnhub_calendar_uses_only_one_attempt_per_ny_day(tmp_path, monkeypatch):
    config = SimpleNamespace(database_path=tmp_path / "portfolio.sqlite", finnhub_api_key="fixture-token")
    calls = []

    def finnhub(key, codes, start, end):
        calls.append((key, codes, start, end))
        return earnings._finnhub_rows({"earningsCalendar": [
            {"symbol": "AAPL", "date": "2026-12-03", "epsActual": 1, "epsEstimate": .9},
            {"symbol": "MSFT", "date": "2026-12-03", "epsActual": 2, "epsEstimate": 2.4},
        ]}, codes, start, end)

    monkeypatch.setattr(earnings, "_fetch_yahoo", lambda symbol: None)
    monkeypatch.setattr(earnings, "_fetch_finnhub", finnhub)
    monkeypatch.setattr(earnings, "_now", lambda: NOW)
    path = earnings._cache_path(config)
    for code in ["AAPL", "MSFT"]:
        earnings._refresh(path, [code], ["AAPL", "MSFT"], set(), NOW.astimezone(earnings._NY), START, END, config.finnhub_api_key)
    assert len(calls) == 1
    read = _snapshot(config, "AAPL", "MSFT", cache_only=True)
    assert len(read.items) == 2
    assert all(row["source"] == "finnhub" and row["result_status"] == "published" for row in read.items)


def test_expired_snapshot_preserves_dated_actual_but_not_old_future_estimate(tmp_path):
    config = SimpleNamespace(database_path=tmp_path / "portfolio.sqlite")
    path = earnings._cache_path(config)
    payload = {"available": True, "checked_at": (NOW - timedelta(days=1)).isoformat(), "rows": earnings._yahoo_rows("AAPL", _yahoo_html())}
    assert write_earnings_observations(path, {earnings._key("AAPL"): (earnings.time() - 1, payload)})
    snapshot = _snapshot(config, "AAPL", cache_only=True)
    assert snapshot.pending_codes == {"AAPL"}
    assert [(item["report_date"], item["result_status"]) for item in snapshot.items] == [("2026-12-03", "published")]
