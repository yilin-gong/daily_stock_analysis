from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

from src.services import us_valuation_inputs as valuation


NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)
CIK = "0000320193"


def inputs():
    filings, quarters, gaap = [], [], {}

    def append(name, *, accession, form, end, value, start=None, unit="USD"):
        row = {"accn": accession, "form": form, "end": end.isoformat(), "val": value}
        if start:
            row["start"] = start.isoformat()
        gaap.setdefault(name, {"units": {}})["units"].setdefault(unit, []).append(row)

    for year, fiscal in ((year, fiscal) for year in (2025, 2026) for fiscal in range(1, 5) if (year, fiscal) <= (2026, 3)):
        start, month = date(year, (fiscal - 1) * 3 + 1, 1), fiscal * 3
        end = date(year, month, monthrange(year, month)[1])
        accession = f"0000320193-{year % 100:02d}-{fiscal:06d}"
        form = "10-Q" if fiscal != 4 else "10-K"
        accepted = datetime.combine(end + timedelta(days=20), datetime.min.time(), tzinfo=timezone.utc)
        url = f"https://www.sec.gov/Archives/edgar/data/320193/{accession.replace('-', '')}/report.htm"
        filing = {"accession": accession, "form": form, "report_date": end.isoformat(),
                  "filed": accepted.date().isoformat(), "accepted_at": accepted.isoformat(), "url": url}
        filings.append(filing)
        metrics = {"revenue": 2_000 if year == 2026 else 1_000, "net_income": 300, "diluted_eps": 1, "operating_cash_flow": 360}
        quarters.append({"period_start": start.isoformat(), "period_end": end.isoformat(), "fiscal_year": year,
                         "fiscal_quarter": fiscal, "currency": "USD", "accounting_basis": "us_gaap", "metrics": metrics,
                         "metric_filings": {key: [filing] for key in metrics}, "filing": filing})
        for concept, amount in (("OperatingIncomeLoss", 400), ("DepreciationDepletionAndAmortization", 75)):
            append(concept, accession=accession, form=form, start=start, end=end, value=amount)
        for concept, amount in (("CashAndCashEquivalentsAtCarryingValue", 900), ("StockholdersEquity", 5_000),
                                ("DebtCurrent", 800), ("LongTermDebtNoncurrent", 1200)):
            append(concept, accession=accession, form=form, end=end, value=amount)
        append("PaymentsToAcquirePropertyPlantAndEquipment", accession=accession, form=form,
               start=date(year, 1, 1), end=end, value=100 * fiscal)
        append("WeightedAverageNumberOfDilutedSharesOutstanding", accession=accession, form=form, unit="shares",
               start=start, end=end, value=300)
    last = filings[-1]
    shares = {"units": {"shares": [{"accn": last["accession"], "form": last["form"], "end": last["filed"], "val": 300}]}}
    return {"cik": CIK, "facts": {"entityName": "Example Corporation", "facts": {"us-gaap": gaap,
            "dei": {"EntityCommonStockSharesOutstanding": shares}}}, "filings": filings}, {"quarters": quarters[::-1]}


def quote(**fields):
    return {"currency": "USD", "sector": "Technology", "quoteType": "EQUITY", "regularMarketPrice": 50,
            "regularMarketTime": int(datetime(2026, 12, 4, 21, 0, 1, tzinfo=timezone.utc).timestamp()),
            "regularMarketPreviousClose": 49, "marketCap": 15_000, "sharesOutstanding": 300,
            "impliedSharesOutstanding": 300, **fields}


def load(monkeypatch, source_data, quarters, *, quote_data=None, statements=None):
    monkeypatch.setattr(valuation, "_now", lambda: NOW)
    monkeypatch.setattr(valuation, "get_filing_source", lambda *args, **kwargs: source_data)
    monkeypatch.setattr(valuation, "load_quarterly_earnings", lambda *args, **kwargs: quarters)
    monkeypatch.setattr(valuation, "_cache_path", lambda *_: None)
    calls = []

    def cached(_path, key, _ttl, _loader, cutoff):
        calls.append(key)
        data = {"quote": quote() if quote_data is None else quote_data} if key.startswith("quote:") else statements or {}
        return data, cutoff, None

    monkeypatch.setattr(valuation, "_cached_at", cached)
    return calls


def test_flat_supported_valuation_from_four_verified_quarters(monkeypatch):
    source_data, quarters = inputs()
    load(monkeypatch, source_data, quarters)
    output = valuation.get_us_valuation_inputs("XYZ")
    metrics = output["metrics"]
    assert output["status"] == "available" and output["price_date"] == "2026-12-04"
    assert output["is_financial"] is False and output["company_name"] == "Example Corporation"
    assert {metric: metrics[metric]["value"] for metric in (
        "revenue", "net_income", "diluted_eps", "book_value", "cash", "debt", "ebit", "ebitda", "depreciation",
        "capex", "operating_cash_flow", "market_cap", "shares_outstanding",
    )} == {"revenue": 7000, "net_income": 1200, "diluted_eps": 4, "book_value": 5000, "cash": 900, "debt": 2000,
           "ebit": 1600, "ebitda": 1900, "depreciation": 300, "capex": 400, "operating_cash_flow": 1440,
           "market_cap": 15_000, "shares_outstanding": 300}
    assert len(metrics["capex"]["source_urls"]) >= 4
    assert set(metrics["shares_outstanding"]["source_urls"]) == {metrics["price"]["url"], quarters["quarters"][0]["filing"]["url"]}
    assert "preferred_equity" not in metrics and "minority_interest" not in metrics and "revenue_growth_yoy" not in metrics


def test_missing_quarter_and_unproven_debt_do_not_become_zero(monkeypatch):
    source_data, quarters = inputs()
    source_data["facts"]["facts"]["us-gaap"].pop("DebtCurrent")
    del quarters["quarters"][1]
    load(monkeypatch, source_data, quarters)
    output = valuation.get_us_valuation_inputs("XYZ")
    assert output["status"] == "partial" and "four_contiguous_quarters_required" in output["warnings"]
    assert "revenue" not in output["metrics"] and "ebitda" not in output["metrics"] and "debt" not in output["metrics"]
    assert output["metrics"]["book_value"]["value"] == 5000


def test_nvidia_exhibit_requires_exact_fiscal_period_and_accepted_time():
    period = (2027 * 4 + 3, date(2026, 7, 27), date(2026, 10, 25), {})
    before = valuation._NVDA_EXHIBIT_AT - timedelta(seconds=1)
    assert not valuation._nvda_exhibit_matches("NVDA", period, before)
    assert not valuation._nvda_exhibit_matches("XYZ", period, NOW)
    assert not valuation._nvda_exhibit_matches("NVDA", (*period[:2], date(2026, 10, 26), {}), NOW)
    assert valuation._nvda_exhibit_matches("NVDA", period, valuation._NVDA_EXHIBIT_AT)
    balance = {"book_value": {"value": 1, "source": "later formal report"}}
    valuation._add_nvda_exhibit(balance, valuation._NVDA_EXHIBIT_BALANCE, period[2])
    assert balance["book_value"]["value"] == 1
    assert balance["debt"]["value"] == 32_371_000_000
    assert balance["debt"]["url"] == valuation._NVDA_EXHIBIT_URL
    assert balance["debt"]["known_by"] == valuation._NVDA_EXHIBIT_AT.isoformat()


def test_wrong_diluted_share_basis_cannot_be_used_for_eps_or_equity_per_share(monkeypatch):
    source_data, quarters = inputs()
    facts = source_data["facts"]["facts"]["us-gaap"]
    facts["WeightedAverageNumberOfDilutedSharesOutstanding"]["units"]["shares"][-1]["val"] = 600
    load(monkeypatch, source_data, quarters, quote_data=quote(sharesOutstanding=300, impliedSharesOutstanding=600))
    output = valuation.get_us_valuation_inputs("XYZ")
    assert "diluted_eps_share_basis_unverified" in output["warnings"]
    assert "diluted_eps" not in output["metrics"] and "shares_outstanding" not in output["metrics"]
    assert output["metrics"]["market_cap"]["value"] == 15_000


def test_us_fund_and_non_usd_issuer_stay_out_of_equity_valuation(monkeypatch):
    source_data, quarters = inputs()
    load(monkeypatch, source_data, quarters, quote_data=quote(quoteType="ETF"))
    assert valuation.get_us_valuation_inputs("XYZ")["status"] == "unsupported"
    quarters["quarters"][0]["currency"] = "EUR"
    load(monkeypatch, source_data, quarters)
    assert valuation.get_us_valuation_inputs("XYZ")["reason"] == "unsupported_reporting_currency_or_basis"


def test_dated_yahoo_alias_requires_matching_official_revenue_and_currency():
    exact_end = date(2026, 9, 26)
    table = {"2026-09-30": {"revenue": 1_000_000, "debt": 5_000}}
    assert valuation._yahoo_for_period(table, exact_end, 1_000_500)["debt"] == 5_000
    assert valuation._yahoo_for_period(table, exact_end, 2_000_000) == {}
    assert valuation._yahoo_for_period(table, exact_end, None) == {}


def test_closed_quote_uses_previous_regular_close_and_rejects_future_or_fake_weekend_ticks():
    cutoff = datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc)
    intraday = quote(regularMarketTime=int((cutoff - timedelta(minutes=1)).timestamp()), regularMarketPrice=51)
    metrics, end = valuation._quote_values(intraday, {}, cutoff, cutoff, "XYZ")
    assert end.isoformat() == "2026-12-04"
    assert metrics["price"]["value"] == 49 and "market_cap" not in metrics
    weekend = quote(regularMarketTime=int((NOW - timedelta(hours=3)).timestamp()))
    assert valuation._quote_values(weekend, {}, cutoff, cutoff, "XYZ") == ({}, None)
    assert valuation._quote_values(intraday, {}, cutoff, cutoff + timedelta(seconds=1), "XYZ") == ({}, None)
