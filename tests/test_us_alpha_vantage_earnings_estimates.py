from datetime import datetime, timedelta, timezone
from threading import Event
from time import time
from types import SimpleNamespace

from src.services import us_alpha_vantage_earnings_estimates as alpha


NOW = datetime(2026, 11, 9, 21, tzinfo=timezone.utc)
SYMBOL = "IBM"
SECRET = "test-credential"


def quarter(*, currency="USD", accounting="us_gaap", form="10-Q"):
    return {"period_end": "2026-09-30", "currency": currency, "accounting_basis": accounting,
            "filing": {"form": form, "filed": "2026-10-27", "accepted_at": "2026-10-27T17:00:00Z",
                       "url": "https://www.sec.gov/Archives/edgar/data/51143/example/ibm.htm"}}


def forecast(period="2026-12-31", **fields):
    return {"date": period, "horizon": "fiscal quarter", "eps_estimate_average": "4.20",
            "eps_estimate_high": "4.70", "eps_estimate_low": "4.00", "eps_estimate_analyst_count": "19.0000",
            "revenue_estimate_average": "20483000000.00", "revenue_estimate_analyst_count": "18.00",
            "eps_estimate_average_7_days_ago": "4.15", "eps_estimate_revision_up_trailing_7_days": "2.0000",
            "eps_estimate_revision_down_trailing_7_days": None, **fields}


def reported(**fields):
    return {"fiscalDateEnding": "2026-09-30", "reportedDate": "2026-10-21", "reportedEPS": "2.95",
            "estimatedEPS": "2.88", **fields}


def estimates(*rows, symbol=SYMBOL):
    return {"symbol": symbol, "estimates": list(rows)}


def history(*rows, symbol=SYMBOL):
    return {"symbol": symbol, "quarterlyEarnings": list(rows)}


def source(tmp_path):
    filename = tmp_path / "stocks.sqlite3"
    return SimpleNamespace(_db_url=f"sqlite:///{filename}"), tmp_path / "stocks.sqlite3.us-alpha-earnings-estimates.sqlite3"


def save(path, rows, *, historic=False):
    key, _ = alpha._keys(SYMBOL, history=historic)
    assert alpha.write_earnings_observations(path, {key: (time() + 100, {"rows": rows})})


def test_provider_schema_quarters_ranges_counts_and_revisions():
    data = estimates(forecast(), forecast(horizon="fiscal year"), forecast("2026-09-30"), forecast("2028-12-31"))
    rows = {row["metric"]: row for row in alpha._parse(data, SYMBOL, NOW)}
    assert set(rows) == {"eps", "revenue"}
    assert rows["eps"] == {
        "period_end": "2026-12-31", "metric": "eps", "estimate": 4.2, "currency": None,
        "estimate_low": 4, "estimate_high": 4.7, "analyst_count": 19, "revision_counts": {"7": {"up": 2}},
        "prior_estimates": {"7": 4.15}, "known_by": NOW.isoformat(),
    }
    assert rows["revenue"]["estimate"] == 20_483_000_000 and rows["revenue"]["analyst_count"] == 18
    assert alpha._parse({**data, "symbol": "NVDA"}, SYMBOL, NOW) == []
    duplicate = estimates(forecast(), forecast(eps_estimate_average="-1.0"))
    assert [row["metric"] for row in alpha._parse(duplicate, SYMBOL, NOW)] == ["revenue"]


def test_forward_and_persisted_historical_forecast_respect_first_observation(monkeypatch, tmp_path):
    monkeypatch.setattr(alpha, "_now", lambda: NOW)
    db, path = source(tmp_path)
    earlier = datetime(2026, 9, 15, 20, tzinfo=timezone.utc)
    initial = alpha._parse(estimates(forecast("2026-09-30")), SYMBOL, earlier)
    new = alpha._parse(estimates(forecast()), SYMBOL, NOW)
    save(path, alpha._editions(initial, new))
    before, pending = alpha.read_alpha_vantage_earnings_estimates(
        SYMBOL, as_of=NOW - timedelta(seconds=1), db_manager=db, quarters=[quarter()],
    )
    assert not pending and len(before) == 2 and all(row["period_end"] == "2026-09-30" for row in before)
    assert all(row["actual"] is None and row.get("report_date") is None and not row["is_upcoming"] for row in before)
    latest, _ = alpha.read_alpha_vantage_earnings_estimates(SYMBOL, as_of=NOW, db_manager=db, quarters=[quarter()])
    assert [(row["period_end"], row["is_upcoming"]) for row in latest] == [
        ("2026-12-31", True), ("2026-12-31", True), ("2026-09-30", False), ("2026-09-30", False),
    ]
    assert all(row["currency"] == "USD" and row["basis"] == "provider_comparable" for row in latest)
    foreign = quarter(currency="EUR", accounting="ifrs", form="20-F")
    assert alpha.read_alpha_vantage_earnings_estimates(SYMBOL, as_of=NOW, db_manager=db, quarters=[foreign]) == ([], set())


def test_historical_eps_requires_exact_period_report_day_and_domestic_currency(monkeypatch, tmp_path):
    monkeypatch.setattr(alpha, "_now", lambda: NOW)
    db, path = source(tmp_path)
    invalid_day = reported(reportedDate="2026-09-30")
    wrong_period = reported(fiscalDateEnding="2026-09-29")
    rows = alpha._parse_pairs(history(invalid_day, wrong_period, reported()), SYMBOL, NOW)
    save(path, rows, historic=True)
    assert len(rows) == 2
    kwargs = {"db_manager": db, "quarters": [quarter()]}
    assert alpha.read_alpha_vantage_earnings_estimates(SYMBOL, as_of=NOW - timedelta(seconds=1), **kwargs) == ([], set())
    paired, pending = alpha.read_alpha_vantage_earnings_estimates(SYMBOL, as_of=NOW, **kwargs)
    assert not pending and len(paired) == 1
    assert (paired[0]["actual"], paired[0]["estimate"], paired[0]["report_date"]) == (2.95, 2.88, "2026-10-21")
    assert not paired[0]["is_upcoming"] and paired[0]["source_url"] == alpha._HISTORY_SOURCE
    foreign = quarter(accounting="ifrs", form="6-K")
    assert alpha.read_alpha_vantage_earnings_estimates(SYMBOL, as_of=NOW, db_manager=db, quarters=[foreign]) == ([], set())


def test_cache_miss_refreshes_only_requested_history_once_without_waiting(monkeypatch, tmp_path):
    monkeypatch.setattr(alpha, "_now", lambda: NOW)
    db, path = source(tmp_path)
    config = SimpleNamespace(alphavantage_api_key=SECRET)
    entered, released, calls = Event(), Event(), []

    def request(symbol, api_key, *, history):
        calls.append((symbol, history))
        assert api_key == SECRET
        entered.set()
        assert released.wait(3)
        return alpha._parse_pairs({"symbol": symbol, "quarterlyEarnings": [reported()]}, symbol, NOW), None

    monkeypatch.setattr(alpha, "_request", request)
    kwargs = {"as_of": NOW, "quarters": [quarter()], "db_manager": db, "config": config,
              "missing_metrics": {("2026-09-30", "eps")}, "refresh_forward": False}
    try:
        assert alpha.read_alpha_vantage_earnings_estimates(SYMBOL, **kwargs) == ([], set())
        for _ in range(2):
            assert alpha.read_alpha_vantage_earnings_estimates(SYMBOL, live=True, **kwargs) == ([], {"2026-09-30"})
            assert entered.wait(2)
    finally:
        released.set()
    for job in list(alpha._JOBS.values()):
        job.result(timeout=2)
    rows, pending = alpha.read_alpha_vantage_earnings_estimates(SYMBOL, live=True, **kwargs)
    assert len(rows) == 1 and not pending and calls == [(SYMBOL, True)]
    assert SECRET.encode() not in path.read_bytes()


def test_quota_applies_to_both_endpoints_and_failure_preserves_last_good(monkeypatch, tmp_path):
    db, path = source(tmp_path)
    monkeypatch.setattr(alpha, "_now", lambda: NOW)
    known = alpha._parse(estimates(forecast()), SYMBOL, NOW)
    save(path, known)
    monkeypatch.setattr(alpha, "_request", lambda *args, **kwargs: ([], "quota"))
    alpha._collect(path, SYMBOL, SECRET, False)
    latest, pending = alpha.read_alpha_vantage_earnings_estimates(
        SYMBOL, as_of=NOW, db_manager=db, live=True, quarters=[quarter()], config=SimpleNamespace(alphavantage_api_key=SECRET),
    )
    assert len(latest) == 2 and not pending
    assert alpha._schedule(path, "AAPL", SECRET, "2026-11-09", history=True) is None

    _, full = source(tmp_path / "cap")
    for slot in range(alpha._DAILY_CALLS):
        assert alpha.claim_earnings_refresh(full, f"lease:alpha-estimates:v1:2026-11-09:{slot}", alpha._DAY)
    assert alpha._schedule(full, SYMBOL, SECRET, "2026-11-09") is None
