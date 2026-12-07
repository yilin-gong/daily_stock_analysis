import gzip
import json
from datetime import datetime, timedelta

import pytest

from src.services import us_periodic_inline, us_quarterly_earnings as earnings
from src.services.stock_earnings_history import load_stock_earnings_history


CIK = "0000753308"
TAG = "RegulatedAndUnregulatedOperatingRevenue"
AS_OF = datetime.fromisoformat("2026-12-04T20:00:00Z")


@pytest.fixture
def nee_snapshot():
    with gzip.open(earnings._FILING_SNAPSHOTS / "NEE.json.gz", "rt", encoding="utf-8") as source:
        return json.load(source)


def _rows(history):
    return {row["period_end"]: row for row in history["quarters"]}


def test_bundled_nee_revenue_is_complete_with_original_filing_cutoffs(nee_snapshot):
    history = earnings.normalize_quarterly_earnings("NEE", nee_snapshot, as_of=AS_OF)
    rows = _rows(history)
    assert {end: row["metrics"]["revenue"] for end, row in rows.items()} == {
        "2026-09-30": 8_090_000_000,
        "2026-06-30": 7_534_000_000,
        "2026-03-31": 6_701_000_000,
        "2025-12-31": 6_500_000_000,
        "2025-09-30": 7_966_000_000,
        "2025-06-30": 6_700_000_000,
        "2025-03-31": 6_247_000_000,
        "2024-12-31": 5_385_000_000,
        "2024-09-30": 7_567_000_000,
        "2024-06-30": 6_069_000_000,
        "2024-03-31": 5_731_000_000,
        "2023-12-31": 6_878_000_000,
    }
    assert rows["2026-03-31"]["metric_methods"]["revenue"] == "reported"
    for period, annual, interim in (
        ("2025-12-31", "0000753308-26-000015", "0000753308-25-000056"),
        ("2024-12-31", "0000753308-25-000011", "0000753308-24-000057"),
    ):
        quarter = rows[period]
        assert quarter["metric_methods"]["revenue"] == "annual_less_ytd"
        assert [filing["accession"] for filing in quarter["metric_filings"]["revenue"]] == [annual, interim]
    cutoff = datetime.fromisoformat("2026-02-13T21:19:13Z")
    earlier = _rows(earnings.normalize_quarterly_earnings("NEE", nee_snapshot, as_of=cutoff))
    assert "2025-12-31" not in earlier
    assert earlier["2025-09-30"]["metrics"]["revenue"] == 7_966_000_000


def test_nee_filing_uses_consolidated_operating_revenue_over_fpl_and_contract_notes(nee_snapshot):
    def context(key, cik, segment=""):
        return f"""<xbrli:context id="{key}"><xbrli:entity>
            <xbrli:identifier>{cik}</xbrli:identifier>{segment}</xbrli:entity>
            <xbrli:period><xbrli:startdate>2026-01-01</xbrli:startdate>
            <xbrli:enddate>2026-03-31</xbrli:enddate></xbrli:period></xbrli:context>"""

    statement_line = f'<ix:nonfraction name="us-gaap:{TAG}" contextref="nee" unitref="USD" scale="6">6,701</ix:nonfraction>'
    body = f"""<html><body>
      <xbrli:unit id="USD"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
      {context('nee', CIK)}
      {context('fpl', '0000037634')}
      {context('segment', CIK, '<xbrli:segment>Subsegment</xbrli:segment>')}
      <ix:nonnumeric name="dei:DocumentFiscalYearFocus" contextref="nee">2026</ix:nonnumeric>
      <ix:nonnumeric name="dei:DocumentFiscalPeriodFocus" contextref="nee">Q1</ix:nonnumeric>
      <ix:nonfraction name="us-gaap:{TAG}" contextref="fpl" unitref="USD" scale="6">4,271</ix:nonfraction>
      <ix:nonfraction name="us-gaap:{TAG}" contextref="segment" unitref="USD" scale="6">2,102</ix:nonfraction>
      <ix:nonfraction name="us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax"
          contextref="nee" unitref="USD" scale="6">6,100</ix:nonfraction>
      <ix:nonfraction name="us-gaap:NetIncomeLoss" contextref="nee" unitref="USD" scale="6">1,036</ix:nonfraction>
      {statement_line}
    </body></html>"""
    accession = "0000753308-26-000031"
    source = {"cik": CIK, "filings": [row for row in nee_snapshot["filings"] if row["accession"] == accession]}
    filing = earnings._filings(source["filings"], CIK, AS_OF)[accession]

    def normalize(document):
        source["facts"] = {"cik": int(CIK), "facts": us_periodic_inline.filing_facts(document.encode(), CIK, filing)}
        return earnings.normalize_quarterly_earnings("NEE", source, as_of=AS_OF)["quarters"][0]

    assert normalize(body)["metrics"]["revenue"] == 6_701_000_000
    assert normalize(body.replace(statement_line, ""))["metrics"]["revenue"] is None


def test_fresh_nee_response_can_recover_verified_older_revenue(nee_snapshot, monkeypatch):
    monkeypatch.setattr(earnings, "_verified_snapshot", lambda *_args: nee_snapshot)
    live = json.loads(json.dumps(nee_snapshot))
    points = live["facts"]["facts"]["us-gaap"][TAG]["units"]["USD"]
    points[:] = [row for row in points if row["end"] >= "2026-06-30"]

    def no_fetch(*_args, **_kwargs):
        pytest.fail("An older NEE gap should use verified original evidence without a new filing call")

    monkeypatch.setattr(us_periodic_inline, "read_periodic_filing_facts", no_fetch)
    current = earnings.load_quarterly_earnings("NEE", as_of=AS_OF, filing_source=live)
    assert current["source_quality"] == "fresh"
    assert _rows(current)["2026-03-31"]["metrics"]["revenue"] == 6_701_000_000
    assert _rows(current)["2024-12-31"]["metrics"]["revenue"] == 5_385_000_000


@pytest.mark.parametrize(("year", "accepted", "annual", "revenue", "eps", "accession"), (
    (2024, "2025-01-24T12:34:21Z", "2025-02-14T19:23:43Z", 5_385_000_000, 0.58, "0000753308-25-000003"),
    (2025, "2026-01-27T12:39:36Z", "2026-02-13T21:19:14Z", 6_500_000_000, 0.73, "0000753308-26-000007"),
))
def test_nee_q4_becomes_visible_at_the_original_earnings_release(
    nee_snapshot, monkeypatch, year, accepted, annual, revenue, eps, accession,
):
    from src.services import us_earnings_exhibit_eps, us_filing_source, us_issuer_quarter_releases

    monkeypatch.setattr(us_filing_source, "get_filing_source", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(earnings, "_verified_snapshot", lambda *_args: {**nee_snapshot, "source_quality": "stale"})
    monkeypatch.setattr(us_earnings_exhibit_eps, "supplement_filed_quarter_eps", lambda history, **_kwargs: history)

    def no_network(*_args, **_kwargs):
        pytest.fail("Verified NEE Exhibit 99 evidence should be available without an issuer lookup")

    monkeypatch.setattr(us_issuer_quarter_releases, "_collect", no_network)
    start = datetime.fromisoformat(accepted)
    annual_filing = datetime.fromisoformat(annual)
    period = f"{year}-12-31"

    before = _rows(load_stock_earnings_history("NEE.US", as_of=start - timedelta(seconds=1)))
    assert period not in before
    if year == 2025:
        assert before["2024-12-31"]["metrics"]["diluted_eps"] == 0.58
    for instant in (start, annual_filing - timedelta(seconds=1), annual_filing, AS_OF):
        quarter = _rows(load_stock_earnings_history("NEE.US", as_of=instant))[period]
        assert (quarter["fiscal_year"], quarter["fiscal_quarter"], quarter["period_start"]) == (year, 4, f"{year}-10-01")
        assert (quarter["metrics"]["revenue"], quarter["metrics"]["diluted_eps"]) == (revenue, eps)
        evidence, = quarter["metric_filings"]["diluted_eps"]
        assert evidence["accession"] == accession
        assert evidence["accepted_at"] == start.isoformat()
        assert evidence["url"].endswith(f"/{accession.replace('-', '')}/neeq4{year}exhibit99.htm")
        if instant < annual_filing:
            assert quarter["filing"]["form"] == "8-K"
            assert quarter["metric_methods"]["revenue"] == "reported"
        else:
            assert quarter["filing"]["form"] == "10-K"
            assert quarter["metric_methods"]["revenue"] == "annual_less_ytd"
