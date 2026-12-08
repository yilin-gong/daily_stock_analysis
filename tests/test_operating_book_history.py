from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from src.services import operating_book_history as history
from src.services import operating_book_prices as price_service


CIK = "0000001234"
CUTOFF = datetime(2026, 12, 4, 22, tzinfo=timezone.utc)


def _source():
    filings, gaap, dei = [], {}, {}

    def fact(tags, tag, unit, value, filing, *, end=None, start=None):
        row = {"accn": filing["accession"], "form": filing["form"], "end": end or filing["report_date"], "val": value}
        if start:
            row.update(start=start, fp="FY" if quarter == 4 else f"Q{quarter}", fy=year)
        tags.setdefault(tag, {"units": {}})["units"].setdefault(unit, []).append(row)

    for year in range(2019, 2027):
        for quarter in range(1, 5):
            month = quarter * 3
            end = date(year, month, monthrange(year, month)[1])
            accepted = datetime.combine(end + timedelta(days=45), datetime.min.time(), timezone.utc)
            accession = f"{CIK}-{year % 100:02d}-{quarter:06d}"
            filing = {"accession": accession, "form": "10-K" if quarter == 4 else "10-Q", "report_date": end.isoformat(),
                      "accepted_at": accepted.isoformat(), "filed": accepted.date().isoformat(),
                      "url": f"https://www.sec.gov/Archives/edgar/data/1234/{accession.replace('-', '')}/report.htm"}
            filings.append(filing)
            if quarter == 4:
                fact(gaap, "RevenueFromContractWithCustomerExcludingAssessedTax", "USD", 1000, filing, start=f"{year}-01-01")
            else:
                fact(gaap, "RevenueFromContractWithCustomerExcludingAssessedTax", "USD", 100 * quarter, filing,
                     start=date(year, month - 2, 1).isoformat())
                if quarter == 3:
                    fact(gaap, "RevenueFromContractWithCustomerExcludingAssessedTax", "USD", 600, filing, start=f"{year}-01-01")
            for tag, value in (("StockholdersEquity", 100), ("CashAndCashEquivalentsAtCarryingValue", 20),
                               ("CommonStocksIncludingAdditionalPaidInCapital", 60),
                               ("RetainedEarningsAccumulatedDeficit", 42),
                               ("AccumulatedOtherComprehensiveIncomeLossNetOfTax", -2)):
                fact(gaap, tag, "USD", value, filing)
            fact(dei, "EntityCommonStockSharesOutstanding", "shares", 10, filing,
                 end=(accepted.date() - timedelta(days=5)).isoformat())
    return {"symbol": "XYZ", "cik": CIK, "tickers": ["XYZ"], "filings": filings,
            "facts": {"cik": int(CIK), "facts": {"us-gaap": gaap, "dei": dei}}}


def test_five_year_fiscal_cap_and_annual_revenue_less_same_basis_nine_months():
    reports, shares = history._eligible_reports(_source(), CIK, CUTOFF)
    assert len(reports) == 20
    assert reports[0][1]["fiscal_end"] == "2026-09-30"
    assert reports[-1][1]["fiscal_end"] == "2021-12-31"
    assert all(row["book_value"] == 100 and row["cash"] == 20 and row["revenue_ttm"] == 1000 for _, row in reports)
    assert max(key[1] for key in shares) <= CUTOFF


def test_ambiguous_preferred_cannot_become_zero_or_rely_on_total_equity():
    common = {"StockholdersEquity": 100, "CommonStocksIncludingAdditionalPaidInCapital": 56,
              "RetainedEarningsAccumulatedDeficit": 55, "AccumulatedOtherComprehensiveIncomeLossNetOfTax": -1,
              "TreasuryStockValue": 10}
    assert history._common_book({"StockholdersEquity": 100}) is None
    assert history._common_book(common) == 100
    assert history._common_book({**common, "PreferredStockSharesOutstanding": 1}) is None
    assert history._common_book({**common, "PreferredStockSharesOutstanding": 1, "PreferredStockCarryingValue": 15}) == 85
    assert history._common_book({"StockholdersEquity": 100, "PreferredStockSharesOutstanding": 0}) == 100
    assert history._common_book({"StockholdersEquity": 100, "PreferredStockSharesOutstanding": 1,
                                 "PreferredStockCarryingValue": 0}) is None


def test_later_filing_and_conflicting_share_scale_do_not_change_old_close(monkeypatch):
    dates = [date(2026, 11, 27), date(2026, 11, 30)]
    early_close = datetime(2026, 11, 27, 18, tzinfo=timezone.utc)
    next_close = datetime(2026, 11, 30, 21, tzinfo=timezone.utc)
    monkeypatch.setattr(history, "get_trading_session_close", lambda _market, day: dict(zip(dates, (early_close, next_close))).get(day))
    assert history._first_quote(early_close, dates, CUTOFF) == (dates[1], next_close)
    assert history._first_quote(early_close - timedelta(seconds=1), dates, CUTOFF) == (dates[0], early_close)
    old_day = date(2026, 11, 25)
    shares = {(old_day, early_close - timedelta(hours=1)): {(10, "old")},
              (dates[0], early_close + timedelta(seconds=1)): {(30, "late")}}
    price = SimpleNamespace(session_date=dates[0], closed_at=early_close, close=50, source_url="price")
    prices = SimpleNamespace(prices={dates[0]: price}, shares_multiplier=lambda **_: Decimal(2))
    filing = SimpleNamespace(accepted_at=early_close - timedelta(seconds=1))
    result = history._sample({}, filing, prices, shares, dates, CUTOFF)
    assert result["market_cap"] == 1000 and result["shares_outstanding"] == 20
    assert result["share_url"] == "old" and result["share_date"] == old_day.isoformat()
    shares[old_day, early_close - timedelta(hours=1)].add((11, "conflicting"))
    assert history._sample({}, filing, prices, shares, dates, CUTOFF) is None
    prices.prices = {dates[1]: price}
    assert history._sample({}, filing, prices, shares, dates, CUTOFF) is None


def test_mixed_fiscal_currency_or_concept_breaks_ttm():
    source = _source()
    points = source["facts"]["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]["units"]["USD"]
    points[:] = [item for item in points if item["end"] != "2026-06-30"]
    reports, _ = history._eligible_reports(source, CIK, CUTOFF)
    assert all(row["fiscal_end"] not in {"2026-06-30", "2026-09-30"} for _, row in reports)


def test_loader_rejects_listed_share_class_ambiguity_before_price_request(monkeypatch):
    source = _source()
    monkeypatch.setattr(history, "get_filing_source", lambda *args, **kwargs: source)

    def prices(*args, **kwargs):
        raise AssertionError("ambiguous share scope must fail before the price lookup")

    monkeypatch.setattr(price_service, "load_operating_book_prices", prices)
    source["tickers"].append("XYZC")
    result = history.load_operating_book_history("XYZ", as_of=CUTOFF)
    assert result == {"samples": [], "latest": None, "reason": "unverified_share_scope"}


def test_loader_keeps_dated_latest_book_even_if_prices_have_no_evidence(monkeypatch):
    monkeypatch.setattr(history, "get_filing_source", lambda *args, **kwargs: _source())
    monkeypatch.setattr(price_service, "load_operating_book_prices", lambda *args, **kwargs:
                        price_service.OperatingBookPriceHistory(reason="prices_unavailable"))
    result = history.load_operating_book_history("XYZ", as_of=CUTOFF)
    assert result["samples"] == [] and result["reason"] == "prices_unavailable"
    latest = result["latest"]
    assert latest["book_value"] == 100 and latest["cash"] == 20 and latest["revenue_ttm"] == 1000
    assert "shares_outstanding" not in latest  # No split-verified reference close.
