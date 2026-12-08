import json
from datetime import date, timedelta

import pytest

from src.services.operating_book_math import calculate_operating_book


CURRENT = {"book_value": 1000, "cash": 200, "revenue": 1200, "shares_outstanding": 100, "price": 15}
QUARTER_ENDS = ((3, 31), (6, 30), (9, 30), (12, 31))


def _samples(count=8):
    records = []
    for index in range(count):
        month, day = QUARTER_ENDS[index % 4]
        fiscal_end = date(2019 + index // 4, month, day)
        records.append({
            "fiscal_end": fiscal_end.isoformat(), "filed_at": (fiscal_end + timedelta(days=40)).isoformat(),
            "quote_date": (fiscal_end - timedelta(days=1)).isoformat(), "book_value": 1000,
            "cash": 200, "revenue_ttm": 1200, "shares_outstanding": 100,
            # 1.5 months leaves 50 of excess, half recognized. Ratios should be 1…count.
            "market_cap": 25 + 950 * (index + 1),
            "sec_url": "https://www.sec.gov/example", "price_url": "https://finance.yahoo.com/example",
        })
    return records


def _valuation(samples, **overrides):
    return calculate_operating_book(CURRENT, samples, reserve_months=1.5, cash_realization=0.5, **overrides)


def test_cash_bridge_and_interpolated_historical_valuation():
    result = _valuation(_samples())
    assert result["status"] == "available"
    assert result["reason"] is None
    current = result["valuation"]
    assert current["multiple_source"] == "historical"
    assert {key: value for key, value in current.items() if key != "multiple_source"} == pytest.approx({
        "operating_cash_reserve": 150, "excess_cash": 50, "recognized_cash": 25,
        "operating_book": 950, "operating_value": 4275, "selected_multiple": 4.5,
        "equity_value": 4300, "fair_value": 43, "upside_pct": (43 / 15 - 1) * 100,
        "low": 26.375, "high": 59.625,
    })
    history = result["history"]
    assert history["count"] == history["minimum"] == 8
    assert history["percentiles"] == {"p25": 2.75, "p50": 4.5, "p75": 6.25}
    assert [row["adjusted_pb"] for row in history["samples"]] == list(range(8, 0, -1))
    assert history["samples"][0]["adjusted_market_cap"] == 7600
    assert history["samples"][0]["operating_book"] == 950
    assert history["samples"][0]["sec_url"] == "https://www.sec.gov/example"


def test_same_editable_assumptions_recalculate_current_and_historical_cash():
    result = calculate_operating_book(CURRENT, _samples(), reserve_months=5, cash_realization=0.25, percentile=25)
    assert result["valuation"]["operating_cash_reserve"] == 200
    assert result["valuation"]["excess_cash"] == result["valuation"]["recognized_cash"] == 0
    assert result["valuation"]["operating_book"] == 1000
    assert result["history"]["samples"][0]["adjusted_pb"] == pytest.approx(7.625)
    assert result["valuation"]["fair_value"] == result["valuation"]["low"]
    assert result["valuation"]["selected_multiple"] == result["history"]["percentiles"]["p25"]


def test_manual_multiple_works_in_sparse_history_and_does_not_change_the_historical_range():
    stalled = _valuation(_samples(7))
    assert stalled["status"] == "partial"
    assert stalled["reason"] == "insufficient_history"
    assert stalled["valuation"]["fair_value"] is None
    assert stalled["history"]["percentiles"] == {"p25": None, "p50": None, "p75": None}

    manual = _valuation(_samples(7), manual_multiple=2)
    assert manual["status"] == "available"
    assert manual["valuation"]["multiple_source"] == "manual"
    assert manual["valuation"]["equity_value"] == 1925
    assert manual["valuation"]["fair_value"] == 19.25
    assert manual["valuation"]["low"] is manual["valuation"]["high"] is None

    full_manual = _valuation(_samples(), manual_multiple=2)
    assert full_manual["valuation"]["fair_value"] == 19.25
    assert (full_manual["valuation"]["low"], full_manual["valuation"]["high"]) == (26.375, 59.625)


def test_history_excludes_nonfinite_and_nonpositive_adjusted_balances_and_resolves_date_revisions():
    base = _samples(8)
    old = base[-1]
    newer = {**old, "filed_at": "2021-04-06T10:59:11+00:00", "market_cap": 25 + 950 * 10, "extra_source": "amended"}
    bad_rows = [
        {**old, "fiscal_end": "2021-03-31", "market_cap": 25},
        {**old, "fiscal_end": "2021-06-30", "book_value": 50},
        {**old, "fiscal_end": "2021-09-30", "cash": float("nan")},
        {**old, "fiscal_end": "2021-12-31", "revenue_ttm": -1},
        {**old, "fiscal_end": "2022-03-31", "market_cap": float("inf")},
        {**old, "fiscal_end": "2022-06-31"},
    ]
    result = _valuation([newer, *base, *bad_rows])
    assert result["history"]["count"] == 8
    assert result["history"]["samples"][0]["adjusted_pb"] == 10
    assert result["history"]["samples"][0]["extra_source"] == "amended"

    correction = {**newer, "filed_at": "2021-04-07T10:59:11+00:00", "book_value": 49}
    excluded = _valuation([*base, newer, correction])
    assert excluded["history"]["count"] == 7
    assert excluded["reason"] == "insufficient_history"


def test_only_latest_twenty_valid_fiscal_dates_are_included():
    records = _samples(24)
    result = _valuation(records)
    history = result["history"]
    assert history["count"] == 20
    assert history["samples"][0]["fiscal_end"] == records[-1]["fiscal_end"]
    assert history["samples"][-1]["fiscal_end"] == records[4]["fiscal_end"]
    assert history["percentiles"]["p50"] == 14.5


def test_missing_shares_preserve_aggregate_equity_without_fabricating_per_share_amounts():
    result = calculate_operating_book({**CURRENT, "shares_outstanding": None}, _samples())
    assert result["status"] == "partial"
    assert result["reason"] == "missing_shares"
    assert result["valuation"]["equity_value"] > 0
    assert result["valuation"]["fair_value"] is result["valuation"]["upside_pct"] is None
    assert result["valuation"]["low"] is result["valuation"]["high"] is None


def test_nonpositive_operating_book_preserves_cash_components_without_fair_value():
    result = calculate_operating_book({**CURRENT, "book_value": 50}, [], manual_multiple=2)
    assert result["status"] == "unavailable"
    assert result["reason"] == "nonpositive_operating_book"
    assert result["valuation"]["recognized_cash"] == 100
    assert result["valuation"]["operating_book"] == -50
    assert result["valuation"]["fair_value"] is None


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("cash", float("nan"), "missing_cash"), ("revenue", None, "missing_revenue"),
    ("book_value", False, "missing_book_value"),
])
def test_missing_current_financials_are_not_substituted(field, value, reason):
    result = calculate_operating_book({**CURRENT, field: value}, _samples(), manual_multiple=2)
    assert result["reason"] == reason
    assert result["valuation"]["fair_value"] is None
    assert result["history"]["count"] == 8


def test_zero_assumptions_and_zero_revenue_are_supported_and_unverified_price_omits_upside():
    result = calculate_operating_book({**CURRENT, "revenue": 0, "price": None}, [], reserve_months=0,
                                      cash_realization=0, manual_multiple=2)
    info = result["valuation"]
    assert result["status"] == "available"
    assert info["operating_cash_reserve"] == 0
    assert info["recognized_cash"] == 0
    assert info["operating_book"] == 800
    assert info["fair_value"] == 16
    assert info["upside_pct"] is None


@pytest.mark.parametrize("assumptions", [
    {"manual_multiple": 0}, {"manual_multiple": float("inf")}, {"reserve_months": -1},
    {"cash_realization": 1.01}, {"percentile": 30},
])
def test_invalid_assumptions_never_silently_fall_back(assumptions):
    result = calculate_operating_book(CURRENT, _samples(), **assumptions)
    assert result["status"] == "unavailable"
    assert result["valuation"]["fair_value"] is None


def test_preserved_provenance_cannot_leak_nonfinite_numbers_into_the_response():
    records = _samples()
    records[0]["extra"] = {"raw_date_confidence": float("nan")}
    result = _valuation(records)
    assert result["history"]["samples"][-1]["extra"] == {"raw_date_confidence": None}
    json.dumps(result, allow_nan=False)
