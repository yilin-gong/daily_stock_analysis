from datetime import datetime, timedelta, timezone
import sys
from types import SimpleNamespace

from src.services import stock_earnings_expectations as expectations
from src.services import us_tradytics_earnings as tradytics
from src.services.stock_earnings_forecast import collect_earnings_forecasts


NOW = datetime(2026, 11, 9, 23, tzinfo=timezone.utc)
PAST = "2026-09-26"
SYMBOL = "AAPL"


def quarter(*, currency="USD"):
    return {"period_end": PAST, "fiscal_year": 2026, "fiscal_quarter": 4, "currency": currency,
            "filing": {"url": "https://www.sec.gov/Archives/edgar/data/320193/000032019326000110/aapl-20260926.htm",
                       "form": "10-K", "filed": "2026-11-02", "accepted_at": "2026-11-02T21:30:56Z"},
            "metrics": {"revenue": 114_474_000_000, "diluted_eps": 1.88}}


def historical(**values):
    return {"period_end": PAST, "fiscal_year": 2026, "fiscal_period": "Q4", "symbol": SYMBOL,
            "date": "2026-11-02", "eps_estimate": 1.8, "eps_adjusted": 1.98, "eps_diluted": 1.88,
            "revenue_usd": 114_474_000_000, "revenue_estimate_usd": 112_000_000_000, **values}


def upcoming(period="2026-12-26", label="Q1", **values):
    return {"period_end": period, "fiscal_year": 2027, "fiscal_period": label, "symbol": SYMBOL,
            "eps_average": 2.4, "eps_low": 2.2, "eps_high": 2.7, "eps_analysts": 15,
            "revenue_average_usd": 122_000_000_000, "revenue_low_usd": 120_000_000_000,
            "revenue_high_usd": 124_000_000_000, "revenue_analysts": 14, **values}


def provider(monkeypatch, *, historic=(), forward=(), as_of=None, pending=False):
    called = []
    provider_at = as_of or NOW - timedelta(minutes=2)

    def read(endpoint, *, params, **kw):
        called.append((endpoint, params, kw))
        rows = historic if endpoint == "/fundamentals/earnings" else forward
        return SimpleNamespace(data={"data": list(rows), "meta": {"as_of": provider_at.isoformat(), "count": len(rows)},
                                     "next_cursor": None, "next_url": None},
                               observed_at=NOW, as_of=provider_at, pending=pending)

    monkeypatch.setitem(sys.modules, "src.services.tradytics_client", SimpleNamespace(read_tradytics=read))
    monkeypatch.setattr(tradytics, "_now", lambda: NOW)
    return called


def read_history(**kwargs):
    return tradytics.read_tradytics_earnings_consensus(SYMBOL, as_of=kwargs.pop("as_of", NOW),
                                                      quarters=kwargs.pop("quarters", [quarter()]),
                                                      missing_metrics={(PAST, "eps"), (PAST, "revenue")}, **kwargs)


def test_history_exact_binding_pair_timestamps_and_safe_source(monkeypatch):
    called = provider(monkeypatch, historic=(historical(), historical(fiscal_year=2027), historical(period_end=None),
                                               historical(symbol="MSFT"), historical(date="2026-08-01")))
    rows, pending = read_history()
    assert not pending and len(rows) == 2
    eps = next(row for row in rows if row["metric"] == "eps")
    assert eps["actual"] == 1.98 and eps["estimate"] == 1.8 and eps["basis"] == "provider_comparable"
    assert eps["known_by"] == NOW.isoformat() and eps["report_date"] == "2026-11-02" and eps["currency"] == "USD"
    assert eps["source_url"] == "https://tradytics.com/docs/fundamentals/fundamentals-earnings"
    assert called == [("/fundamentals/earnings", {"symbol": SYMBOL, "limit": 24},
                       {"db_manager": None, "config": None, "refresh": False, "as_of": NOW})]
    assert read_history(as_of=NOW - timedelta(microseconds=1)) == ([], set())
    assert read_history(quarters=[quarter(currency="EUR")]) == ([], set())


def test_history_does_not_mix_or_replace_eps_and_filters_revenue_mismatch(monkeypatch):
    provider(monkeypatch, historic=(historical(eps_adjusted=None, revenue_usd=210_000_000_000),))
    assert read_history() == ([], set())
    provider(monkeypatch, historic=(historical(), historical(eps_estimate=2.2)))
    rows, _ = read_history()
    assert len(rows) == 1 and rows[0]["metric"] == "revenue"
    provider(monkeypatch, historic=(historical(),), as_of=NOW + timedelta(seconds=1))
    assert read_history() == ([], set())


def test_forward_fiscal_rollover_provider_date_counts_ranges_and_no_annual(monkeypatch):
    called = provider(monkeypatch, forward=(upcoming(), upcoming("2027-03-27", "Q2"),
                                           upcoming("2027-09-25", "Q4"), upcoming("2027-01-01", "FY"),
                                           upcoming("2026-09-26", "Q4", fiscal_year=2026)))
    rows, pending = tradytics.read_tradytics_forward_estimates(SYMBOL, as_of=NOW, quarters=[quarter()], live=True)
    assert not pending and len(rows) == 4
    assert {row["period_end"] for row in rows} == {"2026-12-26", "2027-03-27"}
    eps = next(row for row in rows if row["metric"] == "eps")
    assert eps["analyst_count"] == 15 and eps["estimate_low"] == 2.2 and eps["estimate_high"] == 2.7
    assert eps["is_upcoming"] and eps["period_end_basis"] == "provider" and eps["known_by"] == NOW.isoformat()
    assert called[0][0:2] == ("/fundamentals/estimates", {"symbol": SYMBOL, "period": "quarter"})
    assert called[0][2]["refresh"] is True and called[0][2]["as_of"] is None


def test_forward_conflicting_dates_and_stale_estimates_are_not_paired(monkeypatch):
    provider(monkeypatch, forward=(upcoming(), upcoming("2026-12-31")))
    assert tradytics.read_tradytics_forward_estimates(SYMBOL, as_of=NOW, quarters=[quarter()]) == ([], set())
    provider(monkeypatch, forward=(upcoming(),), as_of=NOW - timedelta(days=8))
    assert tradytics.read_tradytics_forward_estimates(SYMBOL, as_of=NOW, quarters=[quarter()]) == ([], set())


def test_aggregator_uses_cache_only_while_free_is_pending_and_prioritizes_free(monkeypatch):
    free_pending = True
    free_eps = {"symbol": SYMBOL, "is_upcoming": True, "period_end": "2026-12-26", "metric": "eps",
                "estimate": 8, "currency": "USD", "basis": "provider_comparable", "source": "Yahoo Finance",
                "source_url": "https://finance.yahoo.com/quote/AAPL/analysis/", "known_by": NOW.isoformat()}

    monkeypatch.setattr("src.services.us_yahoo_earnings_estimates.read_yahoo_earnings_estimates",
                        lambda *_, **__: ([free_eps], {"forward"} if free_pending else set()))
    monkeypatch.setattr("src.services.us_finnhub_earnings_estimates.get_finnhub_earnings_estimates", lambda *_, **__: ([], set()))
    monkeypatch.setattr("src.services.us_alpha_vantage_earnings_estimates.read_alpha_vantage_earnings_estimates",
                        lambda *_, **__: ([], set()))
    called = provider(monkeypatch, historic=(historical(),), forward=(upcoming(),))
    kwargs = {"as_of": NOW, "quarters": [quarter()], "config": object(), "db_manager": None,
              "missing_history": {(PAST, "revenue")}}
    out, past, pending = collect_earnings_forecasts(SYMBOL, **kwargs, history_pending=True)
    assert out[0]["estimates"]["eps"]["estimate"] == 8 and out[0]["estimates"]["revenue"]["source_label"] == "Tradytics"
    assert pending and len(past) == 1 and past[0]["metric"] == "revenue"
    assert all(not kw["refresh"] for _, _, kw in called)
    called.clear()
    free_pending = False
    collect_earnings_forecasts(SYMBOL, **kwargs)
    assert len(called) == 2 and all(kw["refresh"] for _, _, kw in called)


def test_normal_and_saved_views_only_read_historical_cache(monkeypatch):
    for name in ("_dated_reports", "_history_table", "_eps_history"):
        monkeypatch.setattr(expectations, name, lambda *_args, **_kwargs: ([], set()))
    called = provider(monkeypatch, historic=(historical(),))
    payload = {"quarters": [quarter()]}
    response = expectations.add_earnings_expectations(payload, symbol=SYMBOL, as_of=NOW)
    assert response["quarters"][0]["expectations"]["eps"]["source_label"] == "Tradytics"
    freeze = NOW - timedelta(seconds=1)
    response = expectations.add_earnings_expectations(payload, symbol=SYMBOL, as_of=freeze)
    assert response["quarters"][0]["expectations"] == {}
    assert len(called) == 2 and all(not kw["refresh"] for _, _, kw in called)


def test_shared_client_stores_once_and_replays_only_eligible_observations(monkeypatch, tmp_path):
    from src.services import tradytics_client as client

    monkeypatch.setattr(tradytics, "_now", lambda: NOW)
    monkeypatch.setattr(client, "_now", lambda: NOW)
    checked = []
    secret = "tradytics-test-token"

    def fetch(endpoint, values, api_key):
        assert api_key == secret and endpoint == "/fundamentals/earnings"
        checked.append((endpoint, values))
        return client.TradyticsObservation({"data": [historical()]}, "fresh", observed_at=NOW, as_of=NOW), 0

    monkeypatch.setattr(client, "_request", fetch)
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'events.sqlite3'}")
    config = SimpleNamespace(tradytics_api_key=secret)
    kwargs = {"db_manager": db, "config": config}
    assert read_history(**kwargs) == ([], set())
    fresh, _ = read_history(**kwargs, live=True)
    assert len(fresh) == 2
    assert read_history(**kwargs)[0] == fresh and read_history(**kwargs, live=True)[0] == fresh
    assert read_history(**kwargs, as_of=NOW - timedelta(seconds=1)) == ([], set())
    assert checked == [("/fundamentals/earnings", {"symbol": SYMBOL, "limit": 24})]
