"""Quarter, filing acceptance, and original-source financial regressions."""

from datetime import datetime, timezone

import pytest

from src.services import us_filing_source
from src.services.us_quarterly_earnings import load_quarterly_earnings, normalize_quarterly_earnings


CIK = "0000320193"
LATE = datetime(2026, 12, 1, 18, tzinfo=timezone.utc)


def _moment(value):
    return datetime.fromisoformat(value)


def _source():
    return {"symbol": "AAPL", "cik": CIK, "filings": [], "facts": {"cik": 320193, "facts": {}}}


def _filing(source, end, accepted, form="10-Q", items=None, *, filed=None):
    cik = source["cik"]
    accession = f"{cik}-{accepted[2:4]}-{len(source['filings']) + 1:06d}"
    record = {
        "accession": accession, "form": form, "filed": filed or accepted[:10], "accepted_at": accepted,
        "report_date": end, "items": items,
        "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/filing.htm",
    }
    source["filings"].append(record)
    return record


def _fact(source, filing, concept, start, value, year, quarter, *, end=None, unit="USD"):
    namespace, tag = concept.split(":") if ":" in concept else ("us-gaap", concept)
    table = source["facts"]["facts"].setdefault(namespace, {}).setdefault(tag, {"units": {}})
    table["units"].setdefault(unit, []).append({
        "start": start, "end": end or filing["report_date"], "val": value,
        "fy": year, "fp": quarter, "filed": filing["filed"], "form": filing["form"], "accn": filing["accession"],
    })


def _core(source, filing, start, year, quarter, revenue, income, eps=None):
    _fact(source, filing, "Revenues", start, revenue, year, quarter)
    _fact(source, filing, "NetIncomeLoss", start, income, year, quarter)
    if eps is not None:
        _fact(source, filing, "EarningsPerShareDiluted", start, eps, year, quarter, unit="USD/shares")


def _normalize(source, as_of=LATE):
    return normalize_quarterly_earnings("AAPL", source, as_of=as_of)


def test_gross_cost_uses_the_same_quarter_filing_and_currency_and_prefers_reported():
    source = {"symbol": "GOOGL", "cik": "0001652044", "filings": [], "facts": {"cik": 1652044, "facts": {}}}
    original = _filing(source, "2025-06-30", "2025-08-01T20:00:00Z")
    _core(source, original, "2025-04-01", 2025, "Q2", 100, 21, 2.1)
    _fact(source, original, "CostOfRevenue", "2025-01-01", 120, 2025, "Q2")
    _fact(source, original, "CostOfRevenue", "2025-04-01", 50, 2025, "Q2", unit="CAD")
    amended = _filing(source, "2025-06-30", "2025-08-02T20:00:00Z", "10-Q/A")
    _fact(source, amended, "CostOfRevenue", "2025-04-01", 42, 2025, "Q2")
    assert _normalize(source)["quarters"][0]["metrics"]["gross_profit"] is None

    _fact(source, original, "CostOfRevenue", "2025-04-01", 45, 2025, "Q2")
    row, = _normalize(source)["quarters"]
    assert row["metrics"]["gross_profit"] == 55
    assert row["metrics"]["gross_margin_pct"] == pytest.approx(55)
    assert row["metric_methods"]["gross_profit"] == "revenue_less_cost"
    assert row["metric_filings"]["gross_profit"][0]["accession"] == original["accession"]

    _fact(source, original, "GrossProfit", "2025-04-01", 54, 2025, "Q2")
    assert _normalize(source)["quarters"][0]["metric_methods"]["gross_profit"] == "reported"
    assert _normalize(source)["quarters"][0]["metrics"]["gross_profit"] == 54


def test_q4_cost_and_sales_use_matching_full_year_and_nine_month_inputs():
    source = {"symbol": "GOOGL", "cik": "0001652044", "filings": [], "facts": {"cik": 1652044, "facts": {}}}
    ytd = _filing(source, "2025-09-30", "2025-10-30T20:00:00Z")
    annual = _filing(source, "2025-12-31", "2026-02-01T20:00:00Z", "10-K")
    for filing, focus, revenue, cost in ((ytd, "Q3", 240, 150), (annual, "FY", 400, 270)):
        _fact(source, filing, "Revenues", "2025-01-01", revenue, 2025, focus)
        _fact(source, filing, "CostOfRevenue", "2025-01-01", cost, 2025, focus)
    quarter = _normalize(source)["quarters"][0]
    assert quarter["metrics"]["revenue"] == 160
    assert quarter["metrics"]["gross_profit"] == 40 and quarter["metrics"]["gross_margin_pct"] == 25
    assert [filing["accession"] for filing in quarter["metric_filings"]["gross_profit"]] == [annual["accession"], ytd["accession"]]


def test_product_only_unitedhealth_cost_does_not_establish_insurer_gross_profit():
    source = {"symbol": "UNH", "cik": "0000731766", "filings": [], "facts": {"cik": 731766, "facts": {}}}
    filing = _filing(source, "2025-09-30", "2025-10-30T20:00:00Z")
    _core(source, filing, "2025-07-01", 2025, "Q3", 100, 21, 2.1)
    _fact(source, filing, "CostOfGoodsAndServicesSold", "2025-07-01", 14, 2025, "Q3")
    row, = _normalize(source)["quarters"]
    assert row["metrics"]["gross_profit"] is None and row["metrics"]["gross_margin_pct"] is None


def test_quantinuum_original_group_results_keep_net_income_across_scope_transition():
    from src.services.us_quarterly_earnings import _verified_snapshot

    snapshot = _verified_snapshot("QNT", {}, datetime.now(timezone.utc))
    result = normalize_quarterly_earnings("QNT", snapshot, as_of=LATE)
    current, previous = result["quarters"]
    assert current["metrics"]["net_income"] == -117_851_000
    assert previous["metrics"]["net_income"] == -596_520_000
    assert "net_income" not in current["comparisons"]["qoq"]
    assert current["metrics"]["gross_profit"] == 5_856_000
    assert previous["metrics"]["gross_profit"] == -2_314_000
    assert "before separately reported acquired-intangible amortization" in current["metric_filings"]["gross_profit"][0]["source_label"]


def test_original_acceptance_blocks_lookahead_and_amendments_keep_exact_filing_links():
    source = _source()
    old = _filing(source, "2025-03-31", "2025-04-30T20:00:00Z")
    _core(source, old, "2025-01-01", 2025, "Q1", 80, 10, .10)
    amended = _filing(source, "2025-03-31", "2025-05-02T20:00:00Z", "10-Q/A")
    _core(source, amended, "2025-01-01", 2025, "Q1", 82, 13, .13)
    comparison = _filing(source, "2025-06-30", "2025-07-31T20:00:00Z")
    _fact(source, comparison, "Revenues", "2025-01-01", 999, 2025, "Q2", end="2025-03-31")
    unverified = _filing(source, "2025-09-30", "2025-10-31T20:00:00Z")
    unverified["accepted_at"] = "2025-10-31T20:00:00"
    _core(source, unverified, "2025-07-01", 2025, "Q3", 999, 4)

    assert _normalize(source, _moment("2025-04-30T19:59:59Z"))["quarters"] == []
    known = _normalize(source, _moment("2025-04-30T16:00:00-04:00"))["quarters"][0]
    assert known["metrics"]["revenue"] == 80 and known["filing"]["url"] == old["url"]
    latest = _normalize(source)["quarters"]
    assert len(latest) == 1
    assert latest[0]["metrics"]["revenue"] == 82 and latest[0]["filing"]["url"] == amended["url"]
    assert latest[0]["metric_filings"]["revenue"][0]["accepted_at"] == "2025-05-02T20:00:00+00:00"


def test_cumulative_flows_require_matching_fiscal_start_currency_concept_and_historical_filing():
    source = _source()
    first = _filing(source, "2025-03-31", "2025-04-30T20:00:00Z")
    second = _filing(source, "2025-06-30", "2025-07-31T20:00:00Z")
    third = _filing(source, "2025-09-30", "2025-10-31T20:00:00Z")
    annual = _filing(source, "2025-12-31", "2026-02-01T20:00:00Z", "10-K")
    for filing, start, quarter in ((first, "2025-01-01", "Q1"), (second, "2025-04-01", "Q2"), (third, "2025-07-01", "Q3")):
        _core(source, filing, start, 2025, quarter, 100, 20, .4)
    for filing, quarter, total in ((first, "Q1", 40), (second, "Q2", 75), (third, "Q3", 105), (annual, "FY", 150)):
        _fact(source, filing, "NetCashProvidedByUsedInOperatingActivities", "2025-01-01", total, 2025, quarter)
    for filing, quarter, amounts in ((third, "Q3", (310, 62, 140)), (annual, "FY", (435, 90, 200))):
        for concept, amount in zip(("Revenues", "NetIncomeLoss", "GrossProfit"), amounts, strict=True):
            _fact(source, filing, concept, "2025-01-01", amount, 2025, quarter)
        _fact(source, filing, "EarningsPerShareDiluted", "2025-01-01", 2.45, 2025, quarter, unit="USD/shares")
    later_q3 = _filing(source, "2025-09-30", "2026-02-02T20:00:00Z", "10-Q/A")
    _fact(source, later_q3, "Revenues", "2025-01-01", 390, 2025, "Q3")
    _fact(source, annual, "ProfitLoss", "2025-01-01", 999, 2025, "FY", unit="EUR")

    fourth, third_view, second_view, _ = _normalize(source)["quarters"]
    assert (fourth["period_start"], fourth["period_end"], fourth["fiscal_quarter"]) == ("2025-10-01", "2025-12-31", 4)
    assert fourth["currency"] == "USD"
    assert fourth["metrics"] == {"revenue": 125, "net_income": 28, "diluted_eps": None,
                                 "gross_profit": 60, "operating_cash_flow": 45, "gross_margin_pct": 48}
    assert fourth["metric_methods"]["revenue"] == "annual_less_ytd"
    assert [row["accession"] for row in fourth["metric_filings"]["revenue"]] == [annual["accession"], third["accession"]]
    assert third_view["metrics"]["operating_cash_flow"] == 30
    assert second_view["metrics"]["operating_cash_flow"] == 35
    assert third_view["metric_methods"]["operating_cash_flow"] == "ytd_difference"


def test_yoy_profit_turn_and_eps_require_same_scale_comparative_evidence():
    source = _source()
    before = _filing(source, "2024-03-31", "2024-05-01T20:00:00Z")
    after = _filing(source, "2025-03-31", "2025-05-01T20:00:00Z")
    _core(source, before, "2024-01-01", 2024, "Q1", 100, -10, -.1)
    _core(source, after, "2025-01-01", 2025, "Q1", 125, 5, .05)
    _fact(source, after, "EarningsPerShareDiluted", "2024-01-01", -.1, 2025, "Q1", end="2024-03-31", unit="USD/shares")
    compared = _normalize(source)["quarters"][0]["comparisons"]
    assert compared["qoq"] == {}
    assert compared["yoy"]["revenue"]["change_pct"] == 25
    assert compared["yoy"]["net_income"]["turn"] == "loss_to_profit"
    assert compared["yoy"]["net_income"]["change_pct"] is None
    assert compared["yoy"]["diluted_eps"]["previous_period_end"] == "2024-03-31"

    rows = source["facts"]["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]
    rows[-1]["val"] = -.05  # Later filing retrospectively changed the per-share scale.
    current = _normalize(source)["quarters"][0]
    assert current["metrics"]["diluted_eps"] == .05
    assert "diluted_eps" not in current["comparisons"]["yoy"]


def test_cumulative_cash_is_not_subtracted_over_different_fiscal_starts_or_currencies():
    source = _source()
    first = _filing(source, "2025-03-31", "2025-04-29T20:00:00Z")
    second = _filing(source, "2025-06-30", "2025-07-30T20:00:00Z")
    _core(source, first, "2025-01-01", 2025, "Q1", 30, 0)
    _core(source, second, "2025-04-01", 2025, "Q2", 40, -10)
    _fact(source, first, "NetCashProvidedByUsedInOperatingActivities", "2025-01-01", 50, 2025, "Q1")
    _fact(source, second, "NetCashProvidedByUsedInOperatingActivities", "2025-01-05", 90, 2025, "Q2")
    _fact(source, second, "NetCashProvidedByUsedInOperatingActivities", "2025-01-01", 150, 2025, "Q2", unit="EUR")
    current = _normalize(source)["quarters"][0]
    assert current["metrics"]["operating_cash_flow"] is None
    assert current["comparisons"]["qoq"]["net_income"] == {
        "previous": 0, "current": -10, "delta": -10, "change_pct": None, "turn": None, "previous_period_end": "2025-03-31",
    }


def test_recent_results_announcements_are_independent_and_respect_as_of():
    source = _source()
    original = _filing(source, "2025-03-31", "2025-04-25T20:00:00Z", "8-K", "2.02,9.01")
    periodic = _filing(source, "2025-03-31", "2025-04-30T20:00:00Z")
    _core(source, periodic, "2025-01-01", 2025, "Q1", 100, 20, .2)
    _filing(source, "2025-06-01", "2025-06-24T20:00:00Z", "8-K", "2.01,2.020")
    recent = _filing(source, "2025-07-15", "2025-07-15T20:00:00Z", "8-K", "2.02,9.01")
    update = _filing(source, "2025-07-15", "2025-07-17T20:00:00Z", "8-K/A", ["2.02"])
    _filing(source, "2025-08-01", "2025-08-01T20:00:00Z", "8-K", "2.02")
    early = _normalize(source, _moment("2025-04-26T16:00:00Z"))
    assert not early["quarters"]
    assert [item["accession"] for item in early["recent_announcements"]] == [original["accession"]]

    as_of = _normalize(source, _moment("2025-07-16T16:00:00Z"))
    assert [item["accession"] for item in as_of["recent_announcements"]] == [recent["accession"]]
    assert len(as_of["quarters"]) == 1
    later = _normalize(source, _moment("2025-07-18T16:00:00Z"))
    assert [item["accession"] for item in later["recent_announcements"]] == [update["accession"], recent["accession"]]
    assert len(later["quarters"]) == 1


def test_service_preserves_stale_source_date_and_separate_metrics_coverage(monkeypatch):
    source = _source()
    filing = _filing(source, "2025-03-31", "2025-04-30T20:00:00Z")
    _core(source, filing, "2025-01-01", 2025, "Q1", 80, 10, .10)
    source.update(source_quality="stale", source_fetched_at="2025-05-01T15:00:00Z", reason="stale_source")
    monkeypatch.setattr(us_filing_source, "get_filing_source", lambda code, **_: source)
    payload = load_quarterly_earnings("AAPL.US", as_of=_moment("2025-05-02T16:00:00Z"))
    assert payload["symbol"] == "AAPL"
    assert payload["status"] == "partial" and payload["reason"] == "stale_source"
    assert payload["coverage_reason"] == "limited_quarter_coverage"
    assert payload["source_fetched_at"] == "2025-05-01T15:00:00+00:00"
    assert payload["quarters"][0]["filing"]["accepted_at"] == "2025-04-30T20:00:00+00:00"


@pytest.mark.parametrize("gap", [False, True])
def test_returns_last_twelve_fiscal_slots_with_older_comparison(gap):
    source = _source()
    for year in (2022, 2023, 2024, 2025):
        for quarter, start, end, accepted in (
            (1, "01-01", "03-31", "04-30"), (2, "04-01", "06-30", "07-30"),
            (3, "07-01", "09-30", "10-30"), (4, "10-01", "12-31", "02-02"),
        ):
            if gap and (year, quarter) == (2024, 2):
                continue
            filing = _filing(source, f"{year}-{end}", f"{year + (quarter == 4)}-{accepted}T20:00:00Z", "10-K" if quarter == 4 else "10-Q")
            _core(source, filing, f"{year}-{start}", year, "FY" if quarter == 4 else f"Q{quarter}", year + quarter, 10, .2)
    result = _normalize(source)
    quarters = result["quarters"]
    assert result["status"] == ("partial" if gap else "available")
    assert result["coverage_reason"] == ("limited_quarter_coverage" if gap else None)
    assert len(quarters) == (11 if gap else 12)
    assert quarters[0]["period_end"] == "2025-12-31" and quarters[-1]["period_end"] == "2023-03-31"
    assert quarters[-1]["comparisons"]["yoy"]["revenue"]["previous_period_end"] == "2022-03-31"
    assert quarters[0]["comparisons"]["qoq"]["revenue"]["delta"] == 1


@pytest.mark.parametrize("shape", ["mismatched_cik", "bad_filing_link", "not_yet_filed"])
def test_reject_wrong_issuer_wrong_link_and_future_official_filing_dates(shape):
    source = _source()
    filing = _filing(source, "2025-03-31", "2025-04-30T20:00:00Z")
    _core(source, filing, "2025-01-01", 2025, "Q1", 80, 10, .10)
    if shape == "mismatched_cik":
        source["facts"]["cik"] = 1045810
    elif shape == "bad_filing_link":
        filing["url"] = filing["url"].replace("www.sec.gov", "example.com")
    else:
        filing["filed"] = "2025-05-02"
    assert not _normalize(source, _moment("2025-05-01T18:00:00Z"))["quarters"]


def test_source_outage_uses_dated_evidence_and_filters_each_filing_by_report_time(tmp_path, monkeypatch):
    import gzip
    import json
    from src.services import us_quarterly_earnings as service

    evidence = _source()
    first = _filing(evidence, "2025-03-31", "2025-04-30T20:00:00Z")
    second = _filing(evidence, "2025-06-30", "2025-07-31T20:00:00Z")
    _core(evidence, first, "2025-01-01", 2025, "Q1", 80, 10, .1)
    _core(evidence, second, "2025-04-01", 2025, "Q2", 95, 11, .12)
    observed = "2025-08-05T11:00:01+00:00"
    evidence.update(source="sec_edgar", snapshot_schema_version=1, source_fetched_at=observed)
    (tmp_path / "AAPL.json.gz").write_bytes(gzip.compress(json.dumps(evidence).encode()))
    monkeypatch.setattr(service, "_FILING_SNAPSHOTS", tmp_path)
    offline = {"cik": CIK, "reason": "filings_unavailable", "source_quality": "unavailable"}
    monkeypatch.setattr(us_filing_source, "get_filing_source", lambda *_args, **_kwargs: offline)
    before = service.load_quarterly_earnings("AAPL", as_of=_moment("2025-07-31T19:59:59Z"))
    assert before["source_quality"] == "stale" and before["source_fetched_at"] == observed
    assert [row["metrics"]["revenue"] for row in before["quarters"]] == [80]
    received = service.load_quarterly_earnings("AAPL", as_of=_moment("2025-07-31T20:00:00Z"))
    assert received["reason"] == "stale_source" and received["quarters"][0]["metrics"]["revenue"] == 95

    offline.update(filings=[])
    notice = _filing(offline, "2025-08-03", "2025-08-04T20:30:00Z", "8-K", items="2.02")
    combined = service.load_quarterly_earnings("AAPL", as_of=_moment("2025-08-05T16:00:00Z"))
    assert combined["quarters"][0]["metrics"]["revenue"] == 95
    assert [row["url"] for row in combined["recent_announcements"]] == [notice["url"]]
    offline.update(cik="0000000001")
    assert service.load_quarterly_earnings("AAPL")["quarters"] == []
    offline.update(cik=None, reason="issuer_mismatch")
    assert service.load_quarterly_earnings("AAPL")["quarters"] == []
    offline.update(reason="symbol_not_found")
    assert service.load_quarterly_earnings("AAPL")["quarters"] == []
    offline.update(reason="ticker_unavailable")
    assert len(service.load_quarterly_earnings("AAPL")["quarters"]) == 2
    (tmp_path / "AAPL.json.gz").write_bytes(b"invalid gzip")
    assert service.load_quarterly_earnings("AAPL")["reason"] == "source_unavailable"


def test_reused_off_calendar_fiscal_label_requires_an_adjacent_completed_annual_anchor():
    source = _source()
    older = _filing(source, "2025-09-30", "2025-11-01T20:00:00Z")
    annual = _filing(source, "2026-06-30", "2026-08-10T20:00:00Z", "10-K")
    latest = _filing(source, "2026-09-30", "2026-11-03T20:00:00Z")
    _core(source, older, "2025-07-01", 2026, "Q1", 150, 22, 1.19)
    _core(source, annual, "2025-07-01", 2026, "FY", 720, 80, 4.12)
    _core(source, latest, "2026-07-01", 2026, "Q1", 237, 38, 1.90)
    _fact(source, latest, "EarningsPerShareDiluted", "2025-07-01", 1.19, 2026, "Q1", end="2025-09-30", unit="USD/shares")

    current = _normalize(source)["quarters"]
    assert [(q["fiscal_year"], q["fiscal_quarter"]) for q in current] == [(2027, 1), (2026, 1)]
    assert current[0]["filing"]["accession"] == latest["accession"]
    assert current[0]["accounting_basis"] == "us_gaap"
    assert current[0]["comparisons"]["yoy"]["diluted_eps"]["previous"] == 1.19
    historical = _normalize(source, _moment("2026-11-03T19:59:59Z"))
    assert [q["fiscal_year"] for q in historical["quarters"]] == [2026]
    source["filings"].remove(annual)
    assert _normalize(source)["quarters"] == []  # A repeated tag alone cannot identify two fiscal years.


def test_lagging_companyfacts_uses_exact_periodic_inline_values_with_cutoff(monkeypatch):
    from src.services import us_periodic_inline

    source = _source()
    source.update(source_quality="fresh", source="sec_edgar")
    first = _filing(source, "2026-03-31", "2026-04-22T20:00:00Z")
    later = _filing(source, "2026-06-30", "2026-07-22T20:00:00Z")
    _core(source, first, "2026-01-01", 2026, "Q1", 150, 30, .10)
    html = b"""<html><body>
      <xbrli:unit id="D"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
      <xbrli:unit id="EPS"><xbrli:divide><xbrli:unitnumerator><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unitnumerator>
        <xbrli:unitdenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitdenominator></xbrli:divide></xbrli:unit>
      <xbrli:context id="current"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">0000320193</xbrli:identifier></xbrli:entity>
        <xbrli:period><xbrli:startdate>2026-04-01</xbrli:startdate><xbrli:enddate>2026-06-30</xbrli:enddate></xbrli:period></xbrli:context>
      <xbrli:context id="segment"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">0000320193</xbrli:identifier>
        <xbrli:segment><xbrldi:explicitmember>segment</xbrldi:explicitmember></xbrli:segment></xbrli:entity>
        <xbrli:period><xbrli:startdate>2026-04-01</xbrli:startdate><xbrli:enddate>2026-06-30</xbrli:enddate></xbrli:period></xbrli:context>
      <ix:nonnumeric name="dei:DocumentFiscalYearFocus" contextref="current">2026</ix:nonnumeric>
      <ix:nonnumeric name="dei:DocumentFiscalPeriodFocus" contextref="current">Q2</ix:nonnumeric>
      <ix:nonfraction name="us-gaap:Revenues" contextref="current" unitref="D" scale="6">105</ix:nonfraction>
      <ix:nonfraction name="us-gaap:NetIncomeLoss" contextref="current" unitref="D" scale="6" sign="-">1</ix:nonfraction>
      <ix:nonfraction name="us-gaap:EarningsPerShareDiluted" contextref="current" unitref="EPS">0.24</ix:nonfraction>
      <ix:nonfraction name="us-gaap:Revenues" contextref="segment" unitref="D" scale="6">999</ix:nonfraction>
      <ix:nonfraction name="us-gaap:EarningsPerShareBasic" contextref="current" unitref="EPS">0.27</ix:nonfraction>
    </body></html>"""
    calls = []

    def fake_read(cik, filing, **kwargs):
        calls.append(filing.accession)
        return {"cik": cik, "facts": us_periodic_inline.filing_facts(html, cik, filing)}

    monkeypatch.setattr(us_filing_source, "get_filing_source", lambda *_args, **_kwargs: source)
    monkeypatch.setattr(us_periodic_inline, "read_periodic_filing_facts", fake_read)
    before = load_quarterly_earnings("AAPL", as_of=_moment("2026-07-22T19:59:59Z"))
    assert before["quarters"][0]["period_end"] == "2026-03-31"
    assert not before["newer_periodic_filing"] and not calls
    pending_facts = _normalize(source)["newer_periodic_filing"]
    assert pending_facts["period_end"] == "2026-06-30" and pending_facts["url"] == later["url"]
    restored = load_quarterly_earnings("AAPL", as_of=_moment("2026-07-22T20:00:00Z"))
    newest = restored["quarters"][0]
    assert newest["period_end"] == "2026-06-30" and calls == [later["accession"]]
    assert newest["metrics"]["revenue"] == 105_000_000
    assert newest["metrics"]["net_income"] == -1_000_000
    assert newest["metrics"]["diluted_eps"] == .24
    assert newest["metric_methods"]["diluted_eps"] == "reported"
    assert newest["metric_filings"]["diluted_eps"][0]["url"] == later["url"]
    assert restored["newer_periodic_filing"] is None


def test_official_fund_class_is_explicit_without_marking_adr_or_reused_stock_ticker(monkeypatch):
    calls = []

    def source(code, **kwargs):
        calls.append(code)
        return {"symbol": code, "reason": "symbol_not_found"}

    monkeypatch.setattr(us_filing_source, "get_filing_source", source)
    assert load_quarterly_earnings("SOXX.US")["reason"] == "fund_not_applicable"
    assert load_quarterly_earnings("JEPQ")["reason"] == "fund_not_applicable"
    assert calls == []
    assert load_quarterly_earnings("TSM")["reason"] == "source_unavailable"
    assert load_quarterly_earnings("SPCX")["reason"] == "source_unavailable"
    assert calls == ["TSM", "SPCX"]


def test_existing_partial_quarter_recovers_inclusive_revenue_and_explicit_dual_label_eps(monkeypatch):
    from src.services import us_periodic_inline

    source = _source()
    source.update(source_quality="fresh", source="sec_edgar")
    filing = _filing(source, "2026-09-30", "2026-11-03T20:00:00Z")
    _fact(source, filing, "NetIncomeLoss", "2026-07-01", -2_301_000, 2026, "Q3")
    template = b"""<html><body>
      <xbrli:unit id="USD"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
      <xbrli:unit id="USD-share"><xbrli:divide><xbrli:unitnumerator><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unitnumerator>
        <xbrli:unitdenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitdenominator></xbrli:divide></xbrli:unit>
      <xbrli:context id="q"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">0000320193</xbrli:identifier></xbrli:entity>
        <xbrli:period><xbrli:startdate>2026-07-01</xbrli:startdate><xbrli:enddate>2026-09-30</xbrli:enddate></xbrli:period></xbrli:context>
      <ix:nonnumeric name="dei:DocumentFiscalYearFocus" contextref="q">2026</ix:nonnumeric>
      <ix:nonnumeric name="dei:DocumentFiscalPeriodFocus" contextref="q">Q3</ix:nonnumeric>
      <table>
       <tr><td>Revenue</td><td><ix:nonfraction name="us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax"
            contextref="q" unitref="USD" scale="3">29,063</ix:nonfraction></td></tr>
       <tr><td>EPS-LABEL</td><td><ix:nonfraction name="us-gaap:EarningsPerShareBasic" contextref="q"
            unitref="USD-share" sign="-">0.08</ix:nonfraction></td></tr>
      </table>
    </body></html>"""
    label = b"Basic and diluted net loss per share"

    def read(cik, original, **kwargs):
        assert original.accession == filing["accession"]
        return {"cik": cik, "facts": us_periodic_inline.filing_facts(template.replace(b"EPS-LABEL", label), cik, original)}

    monkeypatch.setattr(us_filing_source, "get_filing_source", lambda *_args, **_kwargs: source)
    monkeypatch.setattr(us_periodic_inline, "read_periodic_filing_facts", read)
    result = load_quarterly_earnings("AAPL", as_of=LATE)
    assert result["newer_periodic_filing"] is None
    before = _normalize(source)["quarters"][0]
    assert before["metrics"]["revenue"] is None and before["metrics"]["diluted_eps"] is None
    newest = result["quarters"][0]
    assert newest["metrics"]["revenue"] == 29_063_000
    assert newest["metrics"]["diluted_eps"] == -.08
    assert newest["metric_filings"]["diluted_eps"][0]["url"] == filing["url"]

    label = b"Basic net loss per share"
    basic = load_quarterly_earnings("AAPL", as_of=LATE)["quarters"][0]
    assert basic["metrics"]["revenue"] == 29_063_000
    assert basic["metrics"]["diluted_eps"] is None


def test_live_history_keeps_verified_older_original_filing_eps(monkeypatch):
    from copy import deepcopy
    from src.services import us_quarterly_earnings as service

    source = _source()
    source.update(source_quality="fresh", source="sec_edgar")
    q4 = _filing(source, "2025-12-31", "2026-02-25T20:00:00Z", "10-K")
    q1 = _filing(source, "2026-03-31", "2026-05-02T20:00:00Z")
    _core(source, q4, "2025-10-01", 2025, "FY", 40, 10)
    _core(source, q1, "2026-01-01", 2026, "Q1", 50, 20, .20)
    archive = deepcopy(source)
    _fact(archive, q4, "EarningsPerShareDiluted", "2025-10-01", .03, 2025, "FY", unit="USD/shares")
    archive["collector"] = {"periodic_sources": [{"url": q4["url"], "accepted_at": q4["accepted_at"], "sha256": "a" * 64}]}
    monkeypatch.setattr(service, "_verified_snapshot", lambda *_args: archive)

    history = service.load_quarterly_earnings("AAPL", as_of=LATE, filing_source=source)
    assert history["source_quality"] == "fresh"
    assert [q["metrics"]["diluted_eps"] for q in history["quarters"]] == [.20, .03]
    assert history["quarters"][1]["metric_filings"]["diluted_eps"][0]["url"] == q4["url"]

    archive["collector"]["periodic_sources"][0]["accepted_at"] = "2026-02-25T20:00:01Z"
    mismatched = service.load_quarterly_earnings("AAPL", as_of=LATE, filing_source=source)
    assert mismatched["quarters"][1]["metrics"]["diluted_eps"] is None
