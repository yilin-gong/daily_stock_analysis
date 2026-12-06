"""Historical Street comparisons remain independent from issuer financial statements."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from api.v1.schemas.stock_earnings import EarningsExpectation
from src.services import stock_earnings_expectations as service

AS_OF = datetime(2026, 11, 17, 21, 20, 51, tzinfo=timezone.utc)
END = "2026-10-25"


def evidence(metric="eps", actual=2.68, estimate=2.47, **overrides):
    return {"period_end": END, "metric": metric, "actual": actual, "estimate": estimate, "symbol": "NVDA",
            "known_by": AS_OF.isoformat(), "report_date": "2026-11-17", "currency": "USD",
            "source_url": "https://example.org/earnings", "basis": "adjusted", "source": "Provider", **overrides}


def resolve(monkeypatch, *, dated=(), table=(), fallback=(), as_of=AS_OF, quarters=None):
    seen = []
    for function, rows in [("_dated_reports", dated), ("_history_table", table), ("_eps_history", fallback)]:
        def load(symbol, *, rows=rows, name=function, **kwargs):
            seen.append((name, kwargs))
            if isinstance(rows, Exception):
                raise rows
            return list(rows), set()
        monkeypatch.setattr(service, function, load)
    q = quarters if quarters is not None else [{"period_end": END, "metrics": {"diluted_eps": 2.70}}]
    original = deepcopy(q)
    response = service.add_earnings_expectations({"quarters": q, "status": "available"}, symbol="NVDA", as_of=as_of)
    assert q == original and response["status"] == "available"
    return response["quarters"], seen


@pytest.mark.parametrize(("actual", "estimate", "outcome", "delta", "surprise"), [
    (2.68, 2.47, "beat", .21, 100 * .21 / 2.47), (-.16, -.10, "miss", -.06, -60),
    (-.05, -.10, "beat", .05, 50), (0, 0, "met", 0, None), (-.12, -.12, "met", 0, 0),
    (1, 0, "beat", 1, None),
])
def test_result_at_published_precision(monkeypatch, actual, estimate, outcome, delta, surprise):
    quarters, _ = resolve(monkeypatch, dated=[evidence(actual=actual, estimate=estimate)])
    row = EarningsExpectation.model_validate(quarters[0]["expectations"]["eps"])
    assert row.outcome == outcome and row.delta == delta
    if surprise is None:
        assert row.surprise_pct is None
    else:
        assert row.surprise_pct == pytest.approx(surprise)
    assert quarters[0]["metrics"]["diluted_eps"] == 2.70


def test_report_cutoff_wrong_period_missing_and_unsafe_values_cannot_create_marker(monkeypatch):
    invalid = [evidence(known_by="2026-11-17T21:20:52Z"), evidence(estimate=None), evidence(actual=False),
               evidence(period_end="2026-10-31"), evidence(symbol="AAPL"), evidence(actual=float("nan")),
               evidence(currency=None), evidence(basis=None), evidence(source_url="http://example.org/file"),
               evidence(report_date="2026-09-01"), evidence(known_by="2026-11-16T00:00:00Z")]
    quarters, _ = resolve(monkeypatch, dated=invalid)
    assert quarters[0]["expectations"] == {}


def test_sources_stay_paired_and_do_not_overwrite_contemporaneous_evidence(monkeypatch):
    press = evidence("revenue", 115840000000, 111000000000, basis="reported")
    full = [press, evidence()]
    q, seen = resolve(monkeypatch, dated=full, table=[evidence(estimate=2.48)])
    assert q[0]["expectations"]["eps"]["estimate"] == 2.47 and q[0]["expectations"]["revenue"]["outcome"] == "beat"
    assert [name for name, _ in seen] == ["_dated_reports"]
    partial = [evidence(actual=None), evidence(estimate=None)]
    q, seen = resolve(monkeypatch, dated=partial, table=[press], fallback=[evidence()])
    assert q[0]["expectations"]["eps"]["basis"] == "adjusted" and seen[-1][1]["exclude_periods"] == set()
    q, seen = resolve(monkeypatch, dated=[evidence()], table=[evidence("revenue", 12, 13, currency="EUR")])
    assert q[0]["expectations"]["revenue"]["currency"] == "EUR" and len(seen) == 2


def test_provider_error_empty_quarter_and_conflicting_vintage(monkeypatch):
    q, seen = resolve(monkeypatch, dated=OSError(), table=[evidence(), evidence(estimate=2.22)])
    assert q[0]["expectations"] == {} and len(seen) == 3
    assert resolve(monkeypatch, quarters=[]) == ([], [])


def test_only_in_flight_providers_for_missing_recent_metrics_prompt_a_live_recheck(monkeypatch):
    periods = [END, "2026-07-26", "2026-04-26", "2026-01-25", "2025-10-26"]
    history = {"status": "available", "quarters": [{"period_end": period} for period in periods]}
    pending = {END}
    rev = evidence("revenue", 115840000000, 111000000000, basis="reported")
    archived = {periods[-1]}
    monkeypatch.setattr(service, "_dated_reports", lambda *args, **kwargs: ([evidence()], set()))
    monkeypatch.setattr(service, "_history_table", lambda *args, **kwargs: ([], pending))
    monkeypatch.setattr(service, "_eps_history", lambda *args, **kwargs: ([], archived))

    def read(*, live=True):
        return service.add_earnings_expectations(history, symbol="NVDA", as_of=AS_OF, live=live)

    response = read()
    assert response["status"] == "available" and response["expectations_pending"]
    assert set(response["quarters"][0]["expectations"]) == {"eps"}
    assert not read(live=False)["expectations_pending"]
    pending.clear()
    assert not read()["expectations_pending"]
    pending.add(END)
    monkeypatch.setattr(service, "_history_table", lambda *args, **kwargs: ([rev], pending))
    assert not read()["expectations_pending"]
    monkeypatch.setattr(service, "_history_table", lambda *args, **kwargs: ([], set()))
    archived.add(END)
    assert not read()["expectations_pending"]  # The EPS worker cannot fill the missing revenue pair.
    no_quarters = service.add_earnings_expectations({"quarters": [], "reason": "fund_not_applicable"},
                                                    symbol="SPY", as_of=AS_OF, live=True)
    assert not no_quarters.get("expectations_pending", False)


def test_saved_nvda_quarter_uses_the_original_story_only_after_its_publication():
    press = next(r for r in service._articles_by_symbol()["NVDA"] if r["period_end"] == END and r["metric"] == "eps")
    stamp = datetime.fromisoformat(press["known_by"])
    quarter = {"period_end": END, "fiscal_year": 2027, "fiscal_quarter": 3, "currency": "USD",
               "metrics": {"diluted_eps": 2.70}, "filing": {"filed": "2026-11-17", "form": "8-K",
               "url": "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000088/q3fy27pr.htm"}}

    def view(at):
        return service.add_earnings_expectations({"quarters": [quarter]}, symbol="NVDA", as_of=at,
                                                 db_manager=SimpleNamespace(_db_url="sqlite:///:memory:"))["quarters"][0]

    assert view(stamp - timedelta(microseconds=1))["expectations"] == {}
    selected = view(stamp)
    eps = EarningsExpectation.model_validate(selected["expectations"]["eps"])
    assert (eps.actual, eps.estimate, eps.outcome, eps.basis) == (2.68, 2.48, "beat", "adjusted")
    assert eps.source_url == press["source_url"] and selected["metrics"]["diluted_eps"] == 2.70
