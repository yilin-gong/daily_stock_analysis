from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.services import us_yahoo_earnings_estimates as yahoo

_OBSERVED = datetime(2026, 12, 5, 5, 7, tzinfo=timezone.utc)


def _trend(period="0q", end="2026-12-31", *, revenue=156_429_989_490, eps=2.91173):
    return {
        "period": period, "endDate": end,
        "revenueEstimate": {"avg": {"raw": revenue}, "revenueCurrency": "USD", "numberOfAnalysts": {"raw": 23}},
        "earningsEstimate": {"avg": {"raw": eps}, "earningsCurrency": "USD", "numberOfAnalysts": {"raw": 25}},
    }


def _response(*items, symbol="AAPL", quote_type="EQUITY", methodology="gaap"):
    return {"quoteSummary": {"error": None, "result": [{
        "price": {"symbol": symbol, "quoteType": quote_type, "currency": "USD"},
        "earningsTrend": {"trend": list(items), "defaultMethodology": methodology},
    }]}}


def test_quote_summary_uses_provider_quarter_dates_and_skips_duplicate_annual_horizon():
    parsed = yahoo._parse_summary("AAPL", _response(_trend(), _trend("+1q", "2027-03-31"),
                                                   _trend("0y", "2026-12-31", revenue=528_236_958_590)), _OBSERVED)
    revenue, eps, next_revenue, next_eps = parsed
    assert revenue == {"symbol": "AAPL", "period_end": "2026-12-31", "period_end_basis": "provider", "horizon": 0,
                       "metric": "revenue", "estimate": 156_429_989_490, "currency": "USD", "basis": "provider_comparable",
                       "known_by": _OBSERVED.isoformat(), "source": "Yahoo Finance", "analyst_count": 23,
                       "source_url": "https://finance.yahoo.com/quote/AAPL/analysis/", "is_upcoming": True}
    assert eps["basis"] == "reported" and eps["analyst_count"] == 25 and eps["estimate"] == 2.91173
    assert next_revenue["period_end"] == next_eps["period_end"] == "2027-03-31"
    assert next_revenue["horizon"] == 1
    assert not {"report_date", "actual", "fiscal_year", "fiscal_quarter"} & eps.keys()


def test_retains_loss_and_distinguishes_adjusted_default_without_using_quote_currency():
    row = _trend(eps=-0.18)
    row["revenueEstimate"].pop("revenueCurrency")
    parsed = yahoo._parse_summary("AAPL", _response(row, methodology="nongaap"), _OBSERVED)
    eps, = parsed
    assert eps["estimate"] == -0.18 and eps["basis"] == "adjusted"
    row["earningsEstimate"]["numberOfAnalysts"] = {"raw": "25"}
    eps, = yahoo._parse_summary("AAPL", _response(row, methodology=None), _OBSERVED)
    assert eps["basis"] == "provider_comparable" and eps["analyst_count"] is None


def test_retains_bracketing_ranges_and_exact_optional_revision_counts():
    row = _trend(revenue=100, eps=-0.18)
    row["revenueEstimate"].update(low={"raw": 90}, high={"raw": 100})
    row["earningsEstimate"].update(low={"raw": -0.3}, high={"raw": -0.1})
    row["epsRevisions"] = {
        "upLast7days": {"raw": 0}, "downLast7Days": {"raw": 5}, "upLast30days": {"raw": 2},
        "downLast30days": {"fmt": "3"}, "upLast90days": {"raw": 9}, "epsRevisionsCurrency": "USD",
    }
    revenue, eps = yahoo._parse_summary("AAPL", _response(row), _OBSERVED)
    assert (revenue["estimate_low"], revenue["estimate_high"]) == (90, 100)
    assert (eps["estimate_low"], eps["estimate_high"]) == (-0.3, -0.1)
    assert eps["revision_counts"] == {"7": {"up": 0, "down": 5}, "30": {"up": 2}}
    assert "revision_counts" not in revenue

    row["revenueEstimate"]["low"] = {"raw": -1}
    row["earningsEstimate"]["high"] = {"raw": -0.19}
    row["epsRevisions"]["epsRevisionsCurrency"] = "CAD"
    revenue, eps = yahoo._parse_summary("AAPL", _response(row), _OBSERVED)
    assert all("estimate_low" not in item and "estimate_high" not in item for item in (revenue, eps))
    assert "revision_counts" not in eps


@pytest.mark.parametrize("invalid_end", ["2026-12", "2026-02-30", None, "2024-12-31"])
def test_never_reconstructs_missing_or_inadmissible_fiscal_end(invalid_end):
    assert yahoo._parse_summary("AAPL", _response(_trend(end=invalid_end)), _OBSERVED) == []


def test_rejects_wrong_issuer_conflicting_horizons_and_inexact_numbers():
    assert yahoo._parse_summary("AAPL", _response(_trend(), symbol="NVDA"), _OBSERVED) is None
    assert yahoo._parse_summary("AAPL", _response(_trend(), quote_type="ETF"), _OBSERVED) == []
    assert yahoo._parse_summary("AAPL", _response(_trend(), _trend(eps=3.11)), _OBSERVED) == []
    assert yahoo._parse_summary("AAPL", _response(_trend(), _trend("+1q", "2026-12-31")), _OBSERVED) == []
    assert yahoo._parse_summary("AAPL", _response(_trend(revenue=-3, eps=float("inf"))), _OBSERVED) == []
    assert yahoo._parse_summary("AAPL", _response(_trend(revenue=True, eps="2.5")), _OBSERVED) == []


def test_optional_exact_declared_end_only_confirms_identical_date():
    decoded = yahoo._parse_summary("AAPL", _response(_trend(), _trend("+1q", "2027-03-31")), _OBSERVED)
    reply = yahoo.cache._Observation({"items": decoded})
    rows = yahoo._selected_rows(reply, cutoff=_OBSERVED, quarters=(), periods={0: "2026-12-26", 1: "2027-03-31"})
    assert {row["period_end_basis"] for row in rows if row["horizon"] == 0} == {"provider"}
    assert {row["period_end_basis"] for row in rows if row["horizon"] == 1} == {"verified"}
    rows = yahoo._selected_rows(reply, cutoff=_OBSERVED, quarters=[{"period_end": "2026-12-26"}], periods=None)
    assert {row["period_end"] for row in rows} == {"2027-03-31"}


def test_saved_reports_never_fetch_and_observation_times_guard_reuse(monkeypatch, tmp_path):
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'isolated.sqlite3'}")
    get = Mock(return_value=_response(_trend()))
    monkeypatch.setattr(yahoo, "_quote_summary", get)
    monkeypatch.setattr(yahoo, "_now", lambda: _OBSERVED)
    assert yahoo.read_yahoo_earnings_estimates("AAPL", as_of=_OBSERVED, db_manager=db) == ([], set())
    get.assert_not_called()

    result, pending = yahoo.read_yahoo_earnings_estimates("AAPL.US", as_of=_OBSERVED, db_manager=db, live=True)
    assert len(result) == 2 and not pending
    assert yahoo.read_yahoo_earnings_estimates("AAPL", as_of=_OBSERVED, db_manager=db) == (result, set())
    old_cutoff = _OBSERVED - timedelta(seconds=1)
    assert yahoo.read_yahoo_earnings_estimates("AAPL", as_of=old_cutoff, db_manager=db) == ([], set())
    late_cutoff = _OBSERVED + timedelta(days=4)
    assert yahoo.read_yahoo_earnings_estimates("AAPL", as_of=late_cutoff, db_manager=db) == ([], set())
    get.assert_called_once_with("AAPL")


def test_background_request_is_coalesced_and_persists_result(monkeypatch, tmp_path):
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'isolated.sqlite3'}")
    started, complete = Event(), Event()

    def wait_for_completion(_code):
        started.set()
        assert complete.wait(3)
        return _response(_trend())

    get = Mock(side_effect=wait_for_completion)
    monkeypatch.setattr(yahoo, "_quote_summary", get)
    monkeypatch.setattr(yahoo, "_now", lambda: _OBSERVED)
    monkeypatch.setattr(yahoo, "_WAIT", 0.01)
    try:
        for _ in range(2):
            assert yahoo.read_yahoo_earnings_estimates("AAPL", as_of=_OBSERVED, db_manager=db, live=True) == ([], {"forward"})
        assert started.wait(2)
        get.assert_called_once_with("AAPL")
    finally:
        complete.set()
    with yahoo._LOCK:
        task = yahoo._JOBS[yahoo._path(db), "AAPL"]
    task.result(timeout=2)
    selected, pending = yahoo.read_yahoo_earnings_estimates("AAPL", as_of=_OBSERVED, db_manager=db, live=True)
    assert len(selected) == 2 and not pending
    get.assert_called_once_with("AAPL")
