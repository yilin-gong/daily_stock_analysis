from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from src.services import us_key_date_results as results


def test_employment_change_and_prior_are_month_matched_and_keep_a_decrease(monkeypatch):
    def series(series_id, _month):
        numbers = ("159209", "159215", "159071") if series_id.startswith("CES") else ("4.0", "4.1", "4.2")
        return dict(zip(("2026-11", "2026-10", "2026-09"), map(Decimal, numbers)))
    monkeypatch.setattr(results, "_series", series)
    payroll, rate = results._fetch("employment", "2026-11")
    assert (payroll["actual"], payroll["previous"], payroll["unit"]) == (-6000, 144000, "jobs")
    assert (rate["actual"], rate["previous"], rate["source_url"].split("/")[-1]) == (4, 4.1, "LNS14000000")
    assert results._fetch("employment", "2026-12") == []


def test_cpi_seasonal_month_over_month_and_unadjusted_year_over_year(monkeypatch):
    def series(series_id, _month):
        raw = {"2026-01": "312", "2025-12": "310.75", "2025-11": "311"} if series_id.startswith("CUSR") else {
            "2026-01": "324", "2025-01": "300", "2025-12": "318", "2024-12": "300",
        }
        return {key: Decimal(value) for key, value in raw.items()}
    monkeypatch.setattr(results, "_series", series)
    mom, yoy = results._fetch("cpi", "2026-01")
    assert (mom["actual"], mom["previous"]) == (0.4, -0.1)
    assert (yoy["actual"], yoy["previous"]) == (8, 6)
    assert mom["previous_reference_period"] == "2025-12"
    assert mom["source_url"] != yoy["source_url"]


def test_period_cache_survives_reads_and_cooldown_does_not_invent_values(tmp_path, monkeypatch):
    config = SimpleNamespace(database_path=str(tmp_path / "db"))
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    calls = []
    def fetch(kind, month):
        calls.append((kind, month))
        return [{"key": "unemployment_rate", "actual": 4.0}] if kind == "employment" else []
    monkeypatch.setattr(results, "_fetch", fetch)
    periods = [("employment", "2026-11"), ("cpi", "2026-11")]
    assert results.get_bls_release_results(periods, config=config, now=now, cache_only=True).by_period == {}
    results._refresh(results._cache_path(config), periods)
    snapshot = results.get_bls_release_results(periods, config=config, now=now)
    assert not snapshot.refresh_pending and set(snapshot.by_period) == {periods[0]}
    results._refresh(results._cache_path(config), periods)
    assert calls == periods
