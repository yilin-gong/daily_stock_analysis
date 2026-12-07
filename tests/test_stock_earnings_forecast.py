from datetime import datetime, timedelta, timezone

from src.services import stock_earnings_forecast as service
from src.services import us_alpha_vantage_earnings_estimates as alpha
from src.services import us_finnhub_earnings_estimates as finnhub
from src.services import us_yahoo_earnings_estimates as yahoo


def _forecast(end, observed, *, source="Yahoo Finance", metric="eps", **extras):
    return {"symbol": "NBIS", "period_end": end.isoformat(), "metric": metric, "estimate": 1.5,
            "currency": "USD", "basis": "provider_comparable", "source": source,
            "source_url": "https://example.org/analyst-forecast", "known_by": observed.isoformat(),
            "is_upcoming": True, **extras}


def test_forward_results_use_post_request_observation_and_exact_provider_period(monkeypatch):
    start = datetime.now(timezone.utc) - timedelta(seconds=5)
    previous = start.date() - timedelta(days=70)
    first = start.date() + timedelta(days=20)
    second = first + timedelta(days=90)
    observed = start + timedelta(seconds=1)
    calls = []

    def primary(symbol, *, live, **_):
        calls.append(("yahoo", live))
        return [_forecast(first, observed, analyst_count=6, estimate_low=1, estimate_high=2,
                          revision_counts={"7": {"up": 0, "down": 1}, "30": {"down": -1}, "60": {"up": 4}}),
                _forecast(second, observed, estimate_low=3, estimate_high=5),
                _forecast(previous + timedelta(days=2), observed, metric="revenue"),
                _forecast(second, start + timedelta(days=1), metric="revenue")], set()

    def backup(symbol, *, live, **_):
        calls.append(("finnhub", live))
        return [_forecast(first, observed, metric="revenue", source="Finnhub", period_end_basis="verified"),
                _forecast(second - timedelta(days=4), observed, metric="revenue", source="Finnhub")], set()

    def final(symbol, *, live, refresh_forward, missing_metrics, **_):
        calls.append(("alpha", live))
        assert refresh_forward and "forward" in missing_metrics
        return [_forecast(second, observed, metric="revenue", source="Alpha Vantage")], set()

    monkeypatch.setattr(yahoo, "read_yahoo_earnings_estimates", primary)
    monkeypatch.setattr(finnhub, "get_finnhub_earnings_estimates", backup)
    monkeypatch.setattr(alpha, "read_alpha_vantage_earnings_estimates", final)
    rows, historical, pending = service.collect_earnings_forecasts(
        "NBIS", as_of=start, quarters=[{"period_end": previous.isoformat()}], db_manager=None, config=None,
        missing_history=set(),
    )
    assert calls == [("yahoo", True), ("finnhub", True), ("alpha", True)]
    assert [r["period_end"] for r in rows] == [first.isoformat(), second.isoformat()]
    assert rows[0]["estimates"]["eps"]["analyst_count"] == 6
    assert rows[0]["estimates"]["eps"]["estimate_high"] == 2
    assert rows[0]["estimates"]["eps"]["revision_counts"] == {"7": {"up": 0, "down": 1}}
    assert "estimate_high" not in rows[1]["estimates"]["eps"]
    assert rows[0]["estimates"]["revenue"]["source_label"] == "Finnhub"
    assert rows[0]["period_end_basis"] == "verified"
    assert rows[1]["estimates"]["revenue"]["source_label"] == "Alpha Vantage"
    assert not historical and not pending


def test_pending_preferred_refresh_reads_lower_priority_cache_without_calling_providers(monkeypatch):
    start = datetime.now(timezone.utc)
    events = []

    def preferred(symbol, *, live, **_):
        events.append(live)
        return [], {"forward"}

    def cache_only(symbol, *, live, **_):
        events.append(live)
        return [], set()

    monkeypatch.setattr(yahoo, "read_yahoo_earnings_estimates", preferred)
    monkeypatch.setattr(finnhub, "get_finnhub_earnings_estimates", cache_only)
    monkeypatch.setattr(alpha, "read_alpha_vantage_earnings_estimates", cache_only)
    previous = start.date() - timedelta(days=75)
    output = service.collect_earnings_forecasts("NBIS", as_of=start, quarters=[{"period_end": previous.isoformat()}],
                                               db_manager=None, config=None, missing_history=set())
    assert output == ([], [], True)
    assert events == [True, False, False]
