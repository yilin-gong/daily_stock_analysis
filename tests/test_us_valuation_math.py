import json

import pytest

from src.services.us_valuation_math import compute_multiples, evaluate_dcf


METRICS = {
    "price": 100, "market_cap": 1_000, "shares_outstanding": 10,
    "revenue": 1_000, "net_income": 100, "diluted_eps": 4, "book_value": 200,
    "ebit": 150, "ebitda": 200, "cash": 50, "debt": 150, "preferred_equity": 20, "minority_interest": 30,
}
ASSUMPTIONS = {
    "revenue_growth": 0.1, "long_run_revenue_growth": 0.1, "ebitda_growth": 0.1, "long_run_ebitda_growth": 0.1,
    "target_ebitda_margin": 0.2, "depreciation_pct": 0.05, "capex_pct": 0.07, "nwc_pct": 0.1,
    "tax_rate": 0.25, "wacc": 0.1, "terminal_growth": 0.03,
    "exit_ebitda_multiple": 8, "exit_revenue_multiple": 2, "exit_net_debt": 80,
}


def test_six_multiples_use_matching_equity_or_enterprise_numerators():
    assert compute_multiples(METRICS) == pytest.approx({
        "price_to_sales": 1, "price_to_earnings": 25, "price_to_book": 5,
        "ev_to_ebit": 1150 / 150, "ev_to_ebitda": 1150 / 200, "ev_to_revenue": 1.15,
        "enterprise_value": 1150,
    })
    assert compute_multiples({**METRICS, "market_cap": None}) == compute_multiples(METRICS)


def test_quote_multiples_fill_only_missing_values_and_explicit_losses_remain_unavailable():
    fallback = {"pe_ratio": 22, "pb_ratio": 3}
    assert compute_multiples(fallback)["price_to_earnings"] == 22
    assert compute_multiples(fallback)["price_to_book"] == 3
    lost = compute_multiples({**METRICS, **fallback, "net_income": -10, "book_value": 0, "ebit": -20, "ebitda": 0})
    assert lost["price_to_earnings"] is lost["price_to_book"] is lost["ev_to_ebit"] is lost["ev_to_ebitda"] is None
    assert lost["ev_to_revenue"] == 1.15
    assert compute_multiples({**fallback, "market_cap": 0})["price_to_book"] is None
    assert compute_multiples({**fallback, "diluted_eps": float("nan")})["price_to_earnings"] is None


def test_missing_cash_or_debt_cannot_be_treated_as_zero_and_net_cash_can_make_ev_negative():
    missing = compute_multiples({**METRICS, "cash": None})
    assert missing["enterprise_value"] is missing["ev_to_revenue"] is None
    assert missing["price_to_sales"] == 1
    net_cash = compute_multiples({**METRICS, "cash": 1_300})
    assert net_cash["enterprise_value"] == -100
    assert net_cash["ev_to_revenue"] is None


@pytest.mark.parametrize("years", [5, 10])
@pytest.mark.parametrize("driver", ["revenue", "ebitda"])
@pytest.mark.parametrize("terminal_method", ["ev_ebitda", "ev_revenue", "perpetual_growth"])
def test_each_dcf_projection_term_discount_and_common_equity_bridges(years, driver, terminal_method):
    result = evaluate_dcf(METRICS, ASSUMPTIONS, years=years, driver=driver, terminal_method=terminal_method)
    assert result["status"] == "available"
    assert result["reason"] is None
    assert result["warnings"] == []
    first_fcff = 91.75
    pv_flows = first_fcff / 1.1 * years
    final_revenue = 1_000 * 1.1**years
    final_fcff = first_fcff * 1.1**(years - 1)
    terminal_by_method = {
        "ev_ebitda": final_revenue * 0.2 * 8,
        "ev_revenue": final_revenue * 2,
        "perpetual_growth": final_fcff * 1.03 / (0.1 - 0.03),
    }
    terminal_ev = terminal_by_method[terminal_method]
    present_ev = pv_flows + terminal_ev / (1.1**years)
    assert result["projections"][0] == pytest.approx({
        "year": 1, "revenue": 1100, "ebitda": 220, "depreciation": 55, "ebit": 165,
        "taxes": 41.25, "capex": 77, "change_in_nwc": 10, "fcff": first_fcff, "pv_fcff": first_fcff / 1.1,
    })
    assert result["projections"][-1]["year"] == years
    assert result["projections"][-1]["fcff"] == pytest.approx(final_fcff)
    assert result["enterprise_value"] == pytest.approx(present_ev)
    assert result["terminal_enterprise_value"] == pytest.approx(terminal_ev)
    assert result["fair_value"] == pytest.approx((present_ev - 150) / 10)
    assert result["exit_price"] == pytest.approx((terminal_ev - 130) / 10)
    assert result["implied_upside_pct"] == pytest.approx((result["fair_value"] / 100 - 1) * 100)
    assert result["sensitivity_low"] < result["fair_value"] < result["sensitivity_high"]


def test_separate_drivers_and_growth_fades():
    assumptions = {**ASSUMPTIONS, "revenue_growth": 0.2, "long_run_revenue_growth": 0.02,
                   "ebitda_growth": 0.30, "long_run_ebitda_growth": 0.0, "target_ebitda_margin": 0.25}
    revenue = evaluate_dcf(METRICS, assumptions, years=5, driver="revenue", terminal_method="ev_ebitda")["projections"]
    ebitda = evaluate_dcf(METRICS, assumptions, years=5, driver="ebitda", terminal_method="ev_ebitda")["projections"]
    assert revenue[0]["revenue"] == 1_200
    assert revenue[-1]["revenue"] / revenue[-2]["revenue"] == pytest.approx(1.02)
    assert revenue[0]["ebitda"] / revenue[0]["revenue"] == pytest.approx(0.21)
    assert revenue[-1]["ebitda"] / revenue[-1]["revenue"] == pytest.approx(0.25)
    assert ebitda[0]["ebitda"] == pytest.approx(260)
    assert ebitda[-1]["ebitda"] == ebitda[-2]["ebitda"]


def test_sensitivity_uses_absolute_wacc_points_and_relative_exit_multiples():
    result = evaluate_dcf(METRICS, ASSUMPTIONS, years=5, driver="revenue", terminal_method="ev_ebitda")

    def expected(wacc, multiple):
        pv_flows = sum(91.75 * 1.1**(year - 1) / (1 + wacc)**year for year in range(1, 6))
        pv_terminal = 200 * 1.1**5 * multiple / (1 + wacc)**5
        return (pv_flows + pv_terminal - 150) / 10

    assert result["sensitivity_low"] == pytest.approx(expected(0.12, 6.4))
    assert result["sensitivity_high"] == pytest.approx(expected(0.08, 9.6))


@pytest.mark.parametrize("field,reason", [
    ("revenue", "missing_positive_revenue"),
    ("ebitda", "missing_positive_ebitda"),
    ("shares_outstanding", "missing_positive_shares"),
    ("cash", "missing_equity_bridge"),
    ("debt", "missing_equity_bridge"),
])
def test_missing_financials_do_not_generate_per_share_prices(field, reason):
    result = evaluate_dcf({**METRICS, field: None}, ASSUMPTIONS, years=5, driver="ebitda", terminal_method="ev_ebitda")
    assert result["status"] == "unavailable"
    assert result["reason"] == reason
    assert result["fair_value"] is result["exit_price"] is None


def test_modeling_fallbacks_use_explicit_warning_and_absent_quote_has_no_implied_upside():
    metrics = {**METRICS, "price": None, "ebitda": None, "preferred_equity": None, "minority_interest": None}
    result = evaluate_dcf(metrics, {**ASSUMPTIONS, "exit_net_debt": None}, years=5,
                          driver="revenue", terminal_method="ev_revenue")
    assert result["status"] == "available"
    assert result["implied_upside_pct"] is None
    assert result["exit_net_debt"] == result["net_debt"] == 100
    assert set(result["warnings"]) == {
        "preferred_equity_assumed_zero", "minority_interest_assumed_zero",
        "target_margin_used_as_start", "exit_net_debt_assumed_constant",
    }


def test_gordon_requires_positive_terminal_fcff_and_a_valid_discount_spread():
    criteria = {"years": 5, "driver": "revenue", "terminal_method": "perpetual_growth"}
    equal_rates = {**ASSUMPTIONS, "terminal_growth": 0.10}
    assert evaluate_dcf(METRICS, equal_rates, **criteria)["reason"] == "invalid_terminal_spread"
    high_growth = {**ASSUMPTIONS, "terminal_growth": 0.099}
    result = evaluate_dcf(METRICS, high_growth, **criteria)
    assert result["status"] == "available"
    assert result["sensitivity_low"] < result["fair_value"] <= result["sensitivity_high"]
    loss_metrics = {**METRICS, "ebitda": -100}
    loss = {**ASSUMPTIONS, "target_ebitda_margin": -0.1}
    assert evaluate_dcf(loss_metrics, loss, **criteria)["reason"] == "nonpositive_terminal_fcff"
    ev_ebitda = {**criteria, "terminal_method": "ev_ebitda"}
    assert evaluate_dcf(loss_metrics, loss, **ev_ebitda)["reason"] == "nonpositive_terminal_ebitda"
    ev_revenue = {**criteria, "terminal_method": "ev_revenue"}
    loss_dcf = evaluate_dcf(loss_metrics, loss, **ev_revenue)
    assert loss_dcf["projections"][0]["taxes"] == 0
    assert loss_dcf["status"] == "available"


def test_gordon_sensitivity_excludes_mathematically_equal_shocked_rates():
    result = evaluate_dcf(METRICS, {**ASSUMPTIONS, "wacc": 0.07, "terminal_growth": 0.06}, years=5,
                          driver="revenue", terminal_method="perpetual_growth")
    # The 5% WACC row has no legal cells. The base rate/6% cell is the high,
    # with the alternative 7%/7% cell also inadmissible.
    assert result["sensitivity_high"] == pytest.approx(result["fair_value"])


def test_negative_equity_bridge_is_visible_but_per_share_values_are_floored():
    metrics = {**METRICS, "cash": 0, "debt": 1_000_000}
    result = evaluate_dcf(metrics, {**ASSUMPTIONS, "exit_net_debt": None}, years=5,
                          driver="revenue", terminal_method="ev_revenue")
    assert result["common_equity_value"] < 0
    assert result["terminal_common_equity_value"] < 0
    assert result["fair_value"] == result["exit_price"] == result["sensitivity_low"] == result["sensitivity_high"] == 0
    assert result["implied_upside_pct"] == -100
    assert "nonpositive_present_equity" in result["warnings"]
    assert "nonpositive_exit_equity" in result["warnings"]


def test_no_nonfinite_values_leak_to_json():
    huge = evaluate_dcf(METRICS, {**ASSUMPTIONS, "revenue_growth": 1e308}, years=10,
                        driver="ebitda", terminal_method="ev_revenue")
    assert huge["reason"] == "nonfinite_model"
    assert compute_multiples({"market_cap": 1e308, "book_value": 1e-300})["price_to_book"] is None
    json.dumps(huge, allow_nan=False)
