"""Point-in-time consensus history from paired provider observations."""

from concurrent.futures import Future
from datetime import datetime, timezone
from types import SimpleNamespace

from src.services import us_eps_surprises as eps
from src.services.us_earnings_calendar import _cache_path as calendar_path
from src.services.us_public_earnings import write_earnings_observations


NOW = datetime(2026, 12, 5, 15, tzinfo=timezone.utc)


def _quarter(end="2026-09-26", *, currency="USD", form="10-K", basis="us_gaap"):
    return {"period_end": end, "currency": currency, "accounting_basis": basis,
            "filing": {"form": form, "filed": "2026-11-03"}}


def _payload(symbol="aapl", rows=None):
    return {"data": {"symbol": symbol, "earningsSurpriseTable": {"rows": rows if rows is not None else [{
        "fiscalQtrEnd": "Sep 2026", "dateReported": "11/2/2026", "eps": 2.05, "consensusForecast": "1.98",
        "percentageSurprise": "3.54",
    }]}}}


def _bundle(symbol="AAPL", **fields):
    row, = eps._nasdaq_rows(symbol, _payload(symbol.lower()))
    return {symbol: [{**row, "source": "nasdaq", "source_url": eps._PAGE.format(symbol.lower()),
                      "nasdaq_dollar_pair": True, "published_at": None,
                      "observed_at": "2026-12-03T19:00:00Z", **fields}]}


def test_nasdaq_currency_requires_exact_same_symbol_date_month_pair_and_unambiguous_us_period():
    row, = eps._nasdaq_rows("AAPL", _payload())
    assert row["provider_period_month"] == "2026-09" and row["reported_date"] == "2026-11-02"
    assert eps._nasdaq_rows("AAPL", _payload("msft")) == []
    bad = {"symbol": "AAPL", "fiscalQuarterEnding": "Sep/2026", "eps": "$2.05", "epsForecast": "$2.00"}
    assert eps._day_currency(row, [bad]) == (None, False)
    good = {**bad, "epsForecast": "$1.98"}
    assert eps._day_currency(row, [good]) == (None, True)
    assert eps._day_currency(row, [{**good, "fiscalQuarterEnding": "Jun/2026"}]) == (None, False)
    assert eps._day_currency(row, [{**good, "symbol": "MSFT"}]) == (None, False)
    second = {**_payload()["data"]["earningsSurpriseTable"]["rows"][0], "eps": 99}
    duplicate = [*_payload()["data"]["earningsSurpriseTable"]["rows"], second]
    assert eps._nasdaq_rows("AAPL", _payload(rows=duplicate)) == []


def test_frozen_report_filters_unobserved_pairs_and_no_dollar_currency_guess_for_foreign_issuer(monkeypatch):
    monkeypatch.setattr(eps, "_now", lambda: NOW)
    monkeypatch.setattr(eps, "_bundled", lambda: {**_bundle(), **_bundle("NOK")})
    assert eps.get_us_eps_surprises("AAPL", as_of=NOW, quarters=[_quarter()], exclude_periods=["2026-09-26"])["items"] == []
    assert eps.get_us_eps_surprises("AAPL", as_of=NOW, quarters=[_quarter(), _quarter("2026-09-30")])["items"] == []
    frozen = datetime.fromisoformat("2026-12-03T18:59:59Z")
    assert eps.get_us_eps_surprises("AAPL", as_of=frozen, quarters=[_quarter()])["items"] == []
    [item] = eps.get_us_eps_surprises("AAPL.US", as_of=NOW, quarters=[_quarter()])["items"]
    assert (item["eps_actual"], item["eps_estimate"], item["eps_difference"], item["currency"]) == (2.05, 1.98, .07, "USD")
    assert item["accounting_basis"] == "provider_unspecified"
    assert item["known_by"] == "2026-12-03T19:00:00+00:00" and item["published_at"] is None
    assert item["period_end"] == "2026-09-26" and item["reported_date"] == "2026-11-02"
    foreign = _quarter(currency="EUR", form="20-F", basis="ifrs")
    assert eps.get_us_eps_surprises("NOK", as_of=NOW, quarters=[foreign])["items"] == []
    monkeypatch.setattr(eps, "_bundled", lambda: _bundle("NOK", nasdaq_dollar_pair=False, currency="EUR"))
    assert eps.get_us_eps_surprises("NOK", as_of=NOW, quarters=[foreign])["items"][0]["currency"] == "EUR"


def test_live_cutoff_can_use_a_new_observation_but_frozen_reads_never_schedule(tmp_path, monkeypatch):
    monkeypatch.setattr(eps, "_now", lambda: NOW)
    monkeypatch.setattr(eps, "_bundled", lambda: _bundle(observed_at="2026-12-05T14:59:59Z"))
    manager = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'dsa.sqlite3'}")
    earlier = datetime.fromisoformat("2026-12-05T14:59:58Z")
    calls = []
    monkeypatch.setattr(eps, "_schedule", lambda *args: calls.append(args) or True)
    assert eps.get_us_eps_surprises("AAPL", as_of=earlier, quarters=[_quarter()], db_manager=manager)["items"] == []
    assert not calls
    valid = eps.get_us_eps_surprises("AAPL", as_of=earlier, quarters=[_quarter()], db_manager=manager, live=True)
    assert valid["status"] == "available" and valid["items"][0]["period_end"] == "2026-09-26"
    assert not calls  # An already verified pair incurs no refresh against the same quarter.
    pending = eps.get_us_eps_surprises("AAPL", as_of=earlier, quarters=[_quarter("2026-06-26")], db_manager=manager, live=True)
    assert pending["status"] == "pending" and pending["pending_periods"] == ["2026-06-26"] and len(calls) == 1


def test_existing_eps_remains_displayable_while_another_eligible_period_is_in_flight(tmp_path, monkeypatch):
    monkeypatch.setattr(eps, "_now", lambda: NOW)
    monkeypatch.setattr(eps, "_bundled", lambda: _bundle())
    task = Future()
    assert task.set_running_or_notify_cancel()
    calls = []
    monkeypatch.setattr(eps, "_JOBS", {})
    monkeypatch.setattr(eps, "_POOL", SimpleNamespace(submit=lambda *args: calls.append(args) or task))
    manager = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'dsa.sqlite3'}")
    quarters = [_quarter("2026-09-26"), _quarter("2026-06-26")]

    def read(*, live=True):
        return eps.get_us_eps_surprises("AAPL", as_of=NOW, quarters=quarters, db_manager=manager, live=live)

    assert read(live=False)["pending_periods"] == []
    assert not calls
    result = read()
    assert result["status"] == "available"
    assert [item["period_end"] for item in result["items"]] == ["2026-09-26"]
    assert result["pending_periods"] == ["2026-06-26"] and len(calls) == 1
    task.set_result(None)
    assert read()["pending_periods"] == []


def test_reuse_only_cached_finnhub_exact_pair_with_explicit_currency(tmp_path, monkeypatch):
    monkeypatch.setattr(eps, "_now", lambda: NOW)
    monkeypatch.setattr(eps, "_bundled", lambda: {})
    path = tmp_path / "market.sqlite"
    manager = SimpleNamespace(_db_url=f"sqlite:///{path}")
    key = "holding-results:NOK"
    source = {"symbol": "NOK", "source": "finnhub", "report_date": "2026-11-02", "currency": "EUR",
              "fiscal_period_end": "2026-09-30", "eps_actual": -.05, "eps_consensus": -.06}
    payload = {"checked_at": "2026-12-04T15:00:00Z", "rows": [source]}
    holdings = calendar_path(SimpleNamespace(database_path=path))
    assert write_earnings_observations(holdings, {key: (eps.time.time() + 1000, payload)})
    q = _quarter("2026-09-30", currency="EUR", form="20-F", basis="ifrs")
    [item] = eps.get_us_eps_surprises("NOK", as_of=NOW, quarters=[q], db_manager=manager)["items"]
    assert item["source"] == "finnhub" and item["currency"] == "EUR" and item["eps_difference"] == .01
    assert item["accounting_basis"] == "adjusted"
    wrong = {**payload, "rows": [{**source, "fiscal_period_end": "2026-09-29"}]}
    assert write_earnings_observations(holdings, {key: (eps.time.time() + 1000, wrong)})
    assert eps.get_us_eps_surprises("NOK", as_of=NOW, quarters=[q], db_manager=manager)["items"] == []
