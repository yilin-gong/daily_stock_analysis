import json
from datetime import datetime, timedelta, timezone

import pytest

from src.services import stock_earnings_guidance as service

_CIK = "0001018724"
_PRIOR_ACCESSION = "0001018724-25-000111"
_ACTUAL_ACCESSION = "0001018724-25-000222"
_GUIDANCE_URL = "https://www.sec.gov/Archives/edgar/data/1018724/000101872425000111/release.htm"
_ACTUAL_URL = "https://www.sec.gov/Archives/edgar/data/1018724/000101872425000222/report.htm"
_CUTOFF = datetime(2025, 11, 7, tzinfo=timezone.utc)


def _observation(**changes):
    return {
        "symbol": "AMZN", "period_end": "2025-09-30", "fiscal_year": 2025, "fiscal_quarter": 3,
        "metric": "revenue", "basis": "reported", "currency": "USD", "low": 160_000_000_000, "high": 164_000_000_000,
        "source_label": "Amazon quarterly earnings release", "source_url": _GUIDANCE_URL,
        "filing_accession": _PRIOR_ACCESSION, "issued_at": "2025-07-31T20:05:00Z",
    } | changes


def _history(*, actual=164_001_000_000, actual_at="2025-10-29T20:03:00Z"):
    return {
        "symbol": "AMZN", "cik": _CIK, "status": "partial", "quarters": [{
            "period_start": "2025-07-01", "period_end": "2025-09-30", "fiscal_year": 2025, "fiscal_quarter": 3,
            "currency": "USD", "accounting_basis": "us_gaap",
            "metrics": {"revenue": actual, "diluted_eps": 0.62},
            "metric_methods": {"revenue": "reported", "diluted_eps": "reported"},
            "metric_filings": {"revenue": [{
                "url": _ACTUAL_URL, "accession": _ACTUAL_ACCESSION, "form": "10-Q", "accepted_at": actual_at,
            }]},
            "analyst_estimates": {"revenue": {"estimate": 148_000_000_000}},
            "expectations": {"revenue": {"estimate": 148_000_000_000, "outcome": "beat"}},
        }],
    }


def _seed(monkeypatch, *items):
    monkeypatch.setattr(service, "_guidance_by_symbol", lambda: {"AMZN": items})


@pytest.mark.parametrize(("actual", "label"), [
    (164_001_000_000, "above"), (164_000_000_000, "within"), (160_000_000_000, "within"), (159_999_000_000, "below"),
])
def test_reported_revenue_against_original_range_uses_raw_values_and_filing(monkeypatch, actual, label):
    original = _history(actual=actual)
    _seed(monkeypatch, _observation())
    added, = service.attach_issuer_guidance(original, as_of=_CUTOFF)["quarters"]
    row = added["issuer_guidance"]["revenue"]
    assert row == {"low": 160_000_000_000, "high": 164_000_000_000, "currency": "USD", "basis": "reported",
                   "actual": actual, "outcome": label, "source_label": "Amazon quarterly earnings release",
                   "source_url": _GUIDANCE_URL, "known_by": "2025-07-31T20:05:00+00:00",
                   "actual_source_url": _ACTUAL_URL, "actual_known_by": "2025-10-29T20:03:00+00:00"}
    assert added["analyst_estimates"] == original["quarters"][0]["analyst_estimates"]
    assert added["expectations"] == original["quarters"][0]["expectations"]
    assert "issuer_guidance" not in original["quarters"][0]


def test_original_guidance_and_result_are_each_gated_by_known_time(monkeypatch):
    _seed(monkeypatch, _observation(
        issued_at="2025-08-01", source_url="https://ir.aboutamazon.com/press-releases/initial", filing_accession=None,
    ))
    after = service.attach_issuer_guidance(_history(), as_of=_CUTOFF)
    before_end_of_release_day = datetime.fromisoformat("2025-08-01T23:00:00-04:00")
    before_verification = datetime.fromisoformat("2025-10-29T20:02:59+00:00")
    early, = service.attach_issuer_guidance(after, as_of=before_end_of_release_day)["quarters"]
    assert "issuer_guidance" not in early
    awaiting_result, = service.attach_issuer_guidance(after, as_of=before_verification)["quarters"]
    forecast = awaiting_result["issuer_guidance"]["revenue"]
    assert forecast["known_by"] == "2025-08-02T03:59:59.999999+00:00"
    assert not {"actual", "actual_source_url", "outcome"} & forecast.keys()


@pytest.mark.parametrize("invalid", [
    {"period_end": "2025-06-30"}, {"fiscal_quarter": 2}, {"currency": "EUR"}, {"scope": "segment"},
    {"source_url": "https://analyst.example/research"},
    {"source_url": "https://www.sec.gov/Archives/edgar/data/111/000101872425000111/release.htm"},
    {"filing_accession": _ACTUAL_ACCESSION}, {"issued_at": "2025-10-01T04:00:00Z"}, {"issued_at": "2025-08-01T09:30:00"},
    {"high": float("nan")}, {"low": 165_000_000_000},
])
def test_invalid_period_unit_scope_issuer_disclosure_or_range_is_not_attached(monkeypatch, invalid):
    _seed(monkeypatch, _observation(**invalid))
    assert "issuer_guidance" not in service.attach_issuer_guidance(_history(), as_of=_CUTOFF)["quarters"][0]


def test_selects_latest_valid_guidance_update_but_refuses_same_time_conflict(monkeypatch):
    before = _observation()
    update = _observation(issued_at="2025-09-08T16:00:00-04:00", low=158_000_000_000,
                          source_url="https://ir.aboutamazon.com/news/update", filing_accession=None)
    after_end = _observation(issued_at="2025-10-01T16:00:00-04:00", low=162_000_000_000)
    _seed(monkeypatch, before, after_end, update)
    entry = service.attach_issuer_guidance(_history(), as_of=_CUTOFF)["quarters"][0]["issuer_guidance"]["revenue"]
    assert entry["low"] == 158_000_000_000 and entry["source_url"] == update["source_url"]

    _seed(monkeypatch, before, update, update | {"low": 159_000_000_000})
    assert "issuer_guidance" not in service.attach_issuer_guidance(_history(), as_of=_CUTOFF)["quarters"][0]


@pytest.mark.parametrize("basis", ["reported", "adjusted"])
def test_eps_uses_only_explicit_issuer_actual_with_matching_measure(monkeypatch, basis):
    measure_key = "adjustment_basis" if basis == "adjusted" else "share_basis"
    measure = "issuer adjusted EPS diluted after restructuring" if basis == "adjusted" else "GAAP diluted, pre-split share scale"
    matching = {"value": -0.05, "issued_at": "2025-10-29T20:03:00Z", "source_url": _ACTUAL_URL, measure_key: measure}
    forecast = _observation(metric="eps", low=-0.09, high=-0.04, basis=basis, **{measure_key: measure})
    for absent in (forecast, forecast | {"matching_actual": matching | {measure_key: "different measure"}},
                   forecast | {"matching_actual": matching | {"currency": "CAD"}},
                   forecast | {"matching_actual": matching | {"period_end": "2025-12-31"}}):
        _seed(monkeypatch, absent)
        eps = service.attach_issuer_guidance(_history(), as_of=_CUTOFF)["quarters"][0]["issuer_guidance"]["eps"]
        assert "actual" not in eps and "outcome" not in eps
    _seed(monkeypatch, forecast | {"matching_actual": matching})
    eps = service.attach_issuer_guidance(_history(), as_of=_CUTOFF)["quarters"][0]["issuer_guidance"]["eps"]
    assert eps["actual"] == -0.05 and eps["outcome"] == "within" and eps["actual_source_url"] == _ACTUAL_URL


def test_derived_quarter_revenue_requires_both_existing_official_source_legs(monkeypatch):
    history = _history()
    quarter = history["quarters"][0]
    quarter["metric_methods"]["revenue"] = "ytd_difference"
    _seed(monkeypatch, _observation())
    def read():
        return service.attach_issuer_guidance(history, as_of=_CUTOFF)["quarters"][0]["issuer_guidance"]["revenue"]

    assert "actual" not in read()
    quarter["metric_filings"]["revenue"].append({"url": _GUIDANCE_URL, "accession": _PRIOR_ACCESSION,
                                                 "form": "10-Q", "accepted_at": "2025-07-31T20:05:00Z"})
    assert read()["actual_source_url"] == _ACTUAL_URL


def test_bundled_seed_indexes_only_canonical_symbols(tmp_path, monkeypatch):
    seed = tmp_path / "guidance.json"
    seed.write_text(json.dumps({"version": 1, "guidance": [None, _observation(), _observation(symbol="amzn")]}), encoding="utf-8")
    monkeypatch.setattr(service, "_SEED", seed)
    service._guidance_by_symbol.cache_clear()
    try:
        assert service._guidance_by_symbol() == {"AMZN": (_observation(),)}
    finally:
        service._guidance_by_symbol.cache_clear()


def test_nebius_annual_outlook_is_separate_from_quarter_guidance_and_cutoff():
    issued = datetime.fromisoformat("2026-11-12T14:22:11+00:00")
    history = {"symbol": "NBIS", "cik": "0001513845", "quarters": [
        {"period_end": "2026-09-30", "fiscal_year": 2026, "fiscal_quarter": 3, "currency": "USD"},
        {"period_end": "2026-06-30", "fiscal_year": 2026, "fiscal_quarter": 2, "currency": "USD"},
        {"period_end": "2026-03-31", "fiscal_year": 2026, "fiscal_quarter": 1, "currency": "USD"},
    ]}
    latest, other, first = service.attach_issuer_guidance(history, as_of=issued)["quarters"]
    note, = latest["issuer_guidance_notes"]
    assert (note["metric"], note["target_year"], note["low"], note["high"]) == (
        "fiscal_year_revenue", 2027, 12_000_000_000, 13_000_000_000)
    assert note["source_url"].endswith("tm2629571d1_ex99-2.htm")
    assert "issuer_guidance" not in latest and "issuer_guidance_notes" not in other
    assert first["issuer_guidance_notes"][0]["metric"] == "year_end_arr"
    earlier, *_ = service.attach_issuer_guidance({"symbol": "NBIS", "quarters": [latest]},
                                                as_of=issued - timedelta(microseconds=1))["quarters"]
    assert "issuer_guidance_notes" not in earlier
