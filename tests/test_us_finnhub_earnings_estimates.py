"""Finnhub estimates use exact fiscal evidence and dates actually observed by the app."""

from datetime import date, datetime, timedelta, timezone
from threading import Event
from time import time
from types import SimpleNamespace

from src.services import us_finnhub_earnings_estimates as service
from src.services.us_earnings_calendar import EarningsCalendarEvent, EarningsCalendarSnapshot
from src.services.us_public_earnings import write_earnings_observations

NOW = datetime(2026, 12, 7, 19, tzinfo=timezone.utc)


def _config(tmp_path, key=""):
    return SimpleNamespace(database_path=str(tmp_path / "analysis.db"), finnhub_api_key=key, alphavantage_api_key="")


def _quarter():
    return {
        "period_end": "2026-10-25", "fiscal_year": 2027, "fiscal_quarter": 3,
        "currency": "USD", "accounting_basis": "us_gaap",
        "filing": {"form": "10-Q", "filed": "2026-11-18", "accepted_at": "2026-11-18T22:00:00Z"},
    }


def _row(**overrides):
    return {
        "symbol": "NVDA", "source": "finnhub", "report_date": "2026-11-18", "currency": None,
        "reference_period": "FY2027 Q3", "time_of_day": "after_close", "eps_consensus": -0.2,
        "eps_actual": 0, "revenue_consensus": 3_000_000_000, "revenue_actual": 2_990_000_000,
    } | overrides


def _write(config, observed, *rows):
    path = service.calendar_path(config)
    slot = service._slot(observed.astimezone(service._NY))
    assert write_earnings_observations(path, {
        service._row_key("NVDA", slot): (time() + 86400, {"checked_at": observed.isoformat(), "rows": list(rows)}),
    })


def _result(config, **overrides):
    return service.get_finnhub_earnings_estimates(
        **({"symbol": "NVDA", "as_of": NOW, "quarters": [_quarter()], "config": config} | overrides),
    )


def test_historical_pairs_preserve_fiscal_identity_source_basis_and_point_in_time(tmp_path):
    config = _config(tmp_path, "fictional-token")
    observed = datetime(2026, 11, 19, 1, tzinfo=timezone.utc)
    _write(config, observed, _row(), _row(symbol="AAPL", eps_actual=99))
    revised = observed + timedelta(days=2)
    _write(config, revised, _row(eps_consensus=0.1, eps_actual=0.2))
    assert _result(config, as_of=observed - timedelta(seconds=1)) == ([], set())
    rows, pending = _result(config, as_of=observed)
    assert not pending
    assert [(row["metric"], row["estimate"], row["actual"]) for row in rows] == [
        ("eps", -0.2, 0), ("revenue", 3_000_000_000, 2_990_000_000),
    ]
    assert all(row["basis"] == "adjusted" and row["currency"] == "USD" and row["period_end"] == "2026-10-25"
               and row["period_end_basis"] == "verified" and row["known_by"] == observed.isoformat()
               and not row["is_upcoming"] for row in rows)
    assert _result(config, as_of=revised)[0][0]["estimate"] == 0.1
    assert _result(config, exclude_periods={"2026-10-25"}) == ([], set())


def test_future_fiscal_end_is_never_assumed_and_alpha_proof_has_own_observation(tmp_path, monkeypatch):
    config = _config(tmp_path)
    observed = NOW - timedelta(hours=2)
    forward = _row(report_date="2026-12-30", reference_period="FY2027 Q4", eps_actual=600, revenue_actual=None)
    _write(config, observed, forward)
    assert _result(config) == ([], set())

    checked = observed + timedelta(hours=1)
    event = EarningsCalendarEvent("NVDA", None, date(2026, 12, 30), date(2026, 12, 26), None, "USD", "after_close")
    monkeypatch.setattr(service, "get_us_earnings_calendar",
                        lambda **kwargs: EarningsCalendarSnapshot("ready", fetched_at=checked, events=(event,)))
    assert _result(config, as_of=observed) == ([], set())
    rows, pending = _result(config)
    assert not pending
    assert {row["metric"] for row in rows} == {"eps", "revenue"}
    assert all(row["is_upcoming"] and row["period_end"] == "2026-12-26" and row["period_end_basis"] == "provider"
               and row["known_by"] == checked.isoformat() and "actual" not in row for row in rows)


def test_only_verified_foreign_currency_or_matching_us_fiscal_identity_is_allowed(tmp_path):
    config = _config(tmp_path)
    foreign = _quarter() | {"currency": "EUR", "accounting_basis": "ifrs",
                            "filing": {"form": "6-K", "filed": "2026-11-20"}}
    bad = _row(reference_period="FY2027 Q4", fiscal_period_end="2026-10-25", currency="EUR")
    _write(config, NOW, bad, _row())
    assert _result(config, quarters=[foreign]) == ([], set())
    valid = _row(currency="EUR", eps_count=16, revenue_count=float("inf"))
    # Omit a count that the provider did not supply as a valid positive count.
    _write(config, NOW, valid)
    rows, _ = _result(config, quarters=[foreign])
    assert rows[0]["currency"] == "EUR" and rows[0]["analyst_count"] == 16
    assert "analyst_count" not in rows[1]


def test_reuses_holding_cache_and_never_uses_a_snapshot_from_saved_reports_future(tmp_path, monkeypatch):
    config = _config(tmp_path, "fictional-token")
    observed = NOW - timedelta(hours=2)
    path = service.calendar_path(config)
    assert write_earnings_observations(path, {"holding-results:NVDA": (
        time() + 86400, {"checked_at": observed.isoformat(), "rows": [_row(currency="USD")],
                        "available": True},
    )})

    def unexpected(*args, **kwargs):
        raise AssertionError("read-only request attempted a provider call")

    monkeypatch.setattr(service, "_fetch_calendar_json", unexpected)
    monkeypatch.setattr(service, "_schedule", unexpected)
    assert _result(config, as_of=observed - timedelta(seconds=1)) == ([], set())
    rows, pending = _result(config)
    assert len(rows) == 2 and not pending


def test_same_day_after_close_actual_is_not_visible_in_preclose_edition(tmp_path):
    config = _config(tmp_path)
    before = datetime(2026, 11, 18, 20, tzinfo=timezone.utc)
    after = datetime(2026, 11, 19, 2, tzinfo=timezone.utc)
    record = _row(fiscal_period_end="2026-10-25", currency="USD")
    _write(config, before, record)
    _write(config, after, record)
    _write(config, after + timedelta(days=1), record | {"eps_actual": None})
    early, _ = _result(config, as_of=before)
    assert all(row["is_upcoming"] and "actual" not in row for row in early)
    reported, _ = _result(config, as_of=after)
    assert all(not row["is_upcoming"] and "actual" in row for row in reported)
    later, _ = _result(config, as_of=after + timedelta(days=1))
    eps = [row for row in later if row["metric"] == "eps"]
    assert len(eps) == 2 and eps[1]["actual"] == 0 and eps[1]["known_by"] == after.isoformat()


def test_live_refresh_is_shared_across_tickers_and_persisted_without_key(tmp_path, monkeypatch):
    config = _config(tmp_path, "fictional-token")
    entered, release = Event(), Event()
    requests = []
    monkeypatch.setattr(service, "_now", lambda: NOW)

    def fetch(url, params, headers):
        requests.append((url, params, headers))
        entered.set()
        assert release.wait(timeout=3)
        return {"earningsCalendar": [
            {"symbol": symbol, "date": "2026-12-29", "fiscalDateEnding": "2026-12-26", "currency": "USD",
             "hour": "amc", "year": 2027, "quarter": 4, "epsEstimate": 0.5, "revenueEstimate": 3_000_000_000}
            for symbol in ("NVDA", "AAPL")
        ]}

    monkeypatch.setattr(service, "_fetch_calendar_json", fetch)
    try:
        assert _result(config, live=True) == ([], {"2026-10-25", "forward"})
        assert entered.wait(timeout=3)
        assert _result(config, symbol="aapl.us", live=True) == ([], {"2026-10-25", "forward"})
    finally:
        release.set()
    job = service._JOBS[service.calendar_path(config)]
    job.result(timeout=3)
    rows, pending = _result(config, live=True)
    assert len(rows) == 2 and not pending
    assert len(_result(config, symbol="AAPL")[0]) == 2
    assert len(requests) == 1
    url, params, headers = requests[0]
    assert url == "https://finnhub.io/api/v1/calendar/earnings"
    assert params == {"from": "2026-11-08", "to": "2027-01-05", "international": "false"}
    assert headers["X-Finnhub-Token"] == "fictional-token" and "token" not in params
    assert b"fictional-token" not in service.calendar_path(config).read_bytes()
    assert _result(config, as_of=NOW - timedelta(days=1), live=True) == ([], set())
    assert len(requests) == 1


def test_failed_live_attempt_is_bounded_and_no_key_does_not_start_work(tmp_path, monkeypatch):
    config = _config(tmp_path)
    calls = []
    monkeypatch.setattr(service, "_now", lambda: NOW)

    def fetch(*args):
        calls.append(1)
        raise OSError("synthetic transport failure")

    monkeypatch.setattr(service, "_fetch_calendar_json", fetch)
    assert _result(config, live=True) == ([], set())
    assert not calls
    config.finnhub_api_key = "fictional-token"
    assert _result(config, live=True) == ([], {"2026-10-25", "forward"})
    service._JOBS[service.calendar_path(config)].result(timeout=3)
    assert _result(config, live=True) == ([], set())
    assert _result(config, symbol="AAPL", live=True) == ([], set())
    assert len(calls) == 1
