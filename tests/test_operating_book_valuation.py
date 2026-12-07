import pytest

from src.services import operating_book_valuation as service


ASSUMPTIONS = {"reserve_months": 1, "cash_realization": 1, "percentile": 50, "manual_multiple": 2}
FILING_URL = "https://www.sec.gov/Archives/edgar/data/example.htm"


def _metric(value, period="2025-03-31"):
    return {"source": "SEC EDGAR", "url": FILING_URL, "period_end": period, "value": value}


def _inputs(**changes):
    return {"status": "available", "currency": "USD", "price_date": "2025-07-01", "metrics": {
        "price": _metric(100), "cash": _metric(80), "revenue": _metric(120), "book_value": _metric(500),
        "preferred_equity": _metric(0),
    }, **changes}


def _latest(**changes):
    return {"fiscal_end": "2025-06-30", "filed_at": "2025-07-01T14:00:00+00:00", "sec_url": FILING_URL,
            "cash": 80, "revenue_ttm": 120, "book_value": 600, "shares_outstanding": 10,
            "share_url": FILING_URL, "share_date": "2025-06-30", "shares_session": "2025-07-01", **changes}


def _run(monkeypatch, data, history):
    monkeypatch.setattr(service, "get_us_valuation_inputs", lambda *args, **kwargs: data)
    monkeypatch.setattr(service, "load_operating_book_history", lambda *args, **kwargs: history)
    return service.build_operating_book_valuation("XYZ.US", assumptions=ASSUMPTIONS)


def test_uses_newer_verified_book_and_close_aligned_split_basis(monkeypatch):
    result = _run(monkeypatch, _inputs(), {"latest": _latest(), "samples": []})
    assert result["symbol"] == "XYZ"
    assert result["metrics"]["book_value"]["value"] == 600
    assert result["metrics"]["shares_outstanding"]["period_end"].isoformat() == "2025-06-30"
    assert result["valuation"]["fair_value"] == 113


def test_does_not_apply_share_count_from_a_different_reference_close(monkeypatch):
    result = _run(monkeypatch, _inputs(), {"latest": _latest(shares_session="2025-06-30"), "samples": []})
    assert result["reason"] == "missing_shares"
    assert result["valuation"]["equity_value"] == 1_130
    assert result["valuation"].get("fair_value") is None


def test_unverified_share_scope_stays_without_a_per_share_value_even_with_manual_multiple(monkeypatch):
    data = _inputs()
    data["metrics"]["shares_outstanding"] = _metric(10)
    result = _run(monkeypatch, data, {"reason": "unverified_share_scope", "samples": []})
    assert result["reason"] == "missing_shares"
    assert "share_basis_unverified" in result["warnings"]
    assert "shares_outstanding" not in result["metrics"]
    assert result["valuation"].get("fair_value") is None


@pytest.mark.parametrize(("data", "reason"), [
    (_inputs(asset_type="ETF"), "unsupported_instrument"),
    (_inputs(sector="Financial Services"), "financial_company_book_unsupported"),
    (_inputs(currency="EUR"), "financial_currency_unverified"),
])
def test_ineligible_instrument_never_requests_historical_prices(monkeypatch, data, reason):
    monkeypatch.setattr(service, "get_us_valuation_inputs", lambda *args, **kwargs: data)

    def unexpected(*args, **kwargs):
        pytest.fail("A known ineligible issuer should not request operating-book history")

    monkeypatch.setattr(service, "load_operating_book_history", unexpected)
    result = service.build_operating_book_valuation("XYZ", assumptions=ASSUMPTIONS)
    assert result["status"] == "unsupported"
    assert result["reason"] == reason
