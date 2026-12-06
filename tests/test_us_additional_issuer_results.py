from datetime import date, datetime
from types import SimpleNamespace

import httpx
import pytest
from lxml import html

from src.services import us_additional_issuer_results as additional
from src.services.us_filing_source import _Observation


GFS_RELEASE = """
<h1>GlobalFoundries Reports Third Quarter 2026 Financial Results</h1>
<p>GlobalFoundries Inc. (Nasdaq: GFS) reported for September 30, 2026 (in USD millions).</p>
<table>
  <tr><th></th><th>Q3 2026</th><th>Q2 2026</th><th>Q3 2025</th></tr>
  <tr><td>Net revenue</td><td>$</td><td>1,899</td><td>1,786</td></tr>
  <tr><td>Gross profit</td><td>571</td><td>505</td></tr>
  <tr><td>Gross margin</td><td>30.1</td><td>%</td><td>28.3</td></tr>
  <tr><td>Non-IFRS gross margin</td><td>31.4</td><td>29.9</td></tr>
  <tr><td>Net income (loss)</td><td>(270)</td><td>167</td></tr>
  <tr><td>Non-IFRS net income</td><td>298</td><td>256</td></tr>
  <tr><td>Diluted earnings (loss) per share ("EPS")</td><td>(0.49)</td><td>0.30</td></tr>
  <tr><td>Cash from operating activities</td><td>341</td><td>405</td></tr>
</table>
"""
NBIS_RELEASE = """
<h1>Nebius reports third quarter 2026 financial results</h1>
<p>Nebius Group N.V. (NASDAQ: NBIS) reported for the three and nine months ended September 30, 2026.</p>
<p>All amounts are shown in USD millions except per-share amounts.</p>
<table>
  <tr><th></th><th colspan="2">Three months ended September 30,</th><th colspan="2">Nine months ended September 30,</th></tr>
  <tr><th></th><th>2025</th><th>2026</th><th>2025</th><th>2026</th></tr>
  <tr><td>Revenues</td><td>146.1</td><td>980.8</td><td>302.1</td><td>1,962.1</td></tr>
  <tr><td>Net income / (loss) from continuing operations</td><td>(119.6</td><td>)</td><td>(33.5</td><td>)</td><td>278.6</td><td>393.3</td></tr>
  <tr><td>Net income / (loss)</td><td>(119.6</td><td>)</td><td>(37.5</td><td>)</td><td>351.3</td><td>393.3</td></tr>
  <tr><td>Net income / (loss) from continuing operations per Class A and Class B share:</td></tr>
  <tr><td>Basic</td><td>(0.50)</td><td>(0.12)</td><td>1.16</td><td>1.40</td></tr>
  <tr><td>Diluted</td><td>(0.50)</td><td>(0.12)</td><td>1.15</td><td>1.39</td></tr>
  <tr><td>Net income / (loss) per Class A and Class B share:</td></tr>
  <tr><td>Basic</td><td>(0.50)</td><td>(0.13)</td><td>1.46</td><td>1.40</td></tr>
  <tr><td>Diluted</td><td>(0.50)</td><td>(0.13)</td><td>1.44</td><td>1.39</td></tr>
</table>
<table>
  <tr><th></th><th colspan="2">Three months ended September 30,</th><th colspan="2">Nine months ended September 30,</th></tr>
  <tr><th></th><th>2025</th><th>2026</th><th>2025</th><th>2026</th></tr>
  <tr><td>Net cash provided by / (used in) operating activities</td><td>(80.6)</td><td>(273.0)</td><td>(449.5)</td><td>4,231.1</td></tr>
</table>
"""


def instant(value):
    return datetime.fromisoformat(value)


@pytest.mark.parametrize("code,document,accepted,basis,expected", [
    ("GFS", GFS_RELEASE, "2026-11-04T12:09:30+00:00", "ifrs", (1_899_000_000, -270_000_000, -.49, 341_000_000)),
    ("NBIS", NBIS_RELEASE, "2026-11-12T14:22:11+00:00", "us_gaap", (980_800_000, -37_500_000, -.13, -273_000_000)),
])
def test_release_matches_quarter_and_reported_currency_and_basis(code, document, accepted, basis, expected):
    parsed = additional._release(code, html.fromstring(document), date(2026, 9, 30), instant(accepted), "https://www.sec.gov/example.htm")
    assert (parsed["period_start"], parsed["period_end"], parsed["known_by"]) == ("2026-07-01", "2026-09-30", accepted)
    assert parsed["published_at"] is None
    assert (parsed["currency"], parsed["accounting_basis"], parsed["source_kind"]) == ("USD", basis, "issuer_release")
    assert tuple(parsed["metrics"][key] for key in ("revenue", "net_income", "diluted_eps", "operating_cash_flow")) == expected
    assert additional._release(code, html.fromstring(document.replace(f"Nasdaq: {code}", "Nasdaq: OTHER").replace(f"NASDAQ: {code}", "NASDAQ: OTHER")),
                               date(2026, 9, 30), instant(accepted), "https://www.sec.gov/example.htm") is None


def test_fiscal_cutoff_keeps_acceptance_evidence_separate_from_retrieval(monkeypatch, tmp_path):
    url = "https://www.sec.gov/Archives/edgar/data/1709048/000170904826000259/globalfoundries3q2026earni.htm"
    before = instant("2026-11-04T12:09:29+00:00")
    accepted = instant("2026-11-04T12:09:30+00:00")
    parsed = additional._release("GFS", html.fromstring(GFS_RELEASE), date(2026, 9, 30), accepted, url)
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'edgar.db'}")
    monkeypatch.setattr(additional.edgar, "get_filing_source", lambda *args, **kwargs: {"cik": "0001709048"})
    monkeypatch.setattr(additional, "_snapshot", lambda *_args: [])
    checks = []
    def pull(*_args):
        checks.append("transport")
        return _Observation({"items": [parsed]})
    monkeypatch.setattr(additional, "_pull", pull)
    early = additional.get_additional_issuer_results("GFS.US", as_of=before, db_manager=db)
    assert early["reason"] == "no_verified_quarters" and not early["items"]
    later = additional.get_additional_issuer_results("GFS", as_of=accepted, db_manager=db)
    assert later["status"] == "partial" and later["source_quality"] == "fresh"
    assert later["reason"] == "limited_quarter_coverage"
    assert later["items"][0]["known_by"] == accepted.isoformat()
    assert instant(later["source_fetched_at"]) > accepted
    assert checks == ["transport"]


def test_verified_latest_snapshot_reports_stale_on_provider_failure(monkeypatch, tmp_path):
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'edgar.db'}")
    monkeypatch.setattr(additional.edgar, "get_filing_source", lambda *args, **kwargs: {"reason": "provider_unavailable"})
    observed = additional.get_additional_issuer_results("NBIS", as_of=instant("2026-12-06T02:00:00+00:00"), db_manager=db)
    assert observed["source_quality"] == "stale" and observed["reason"] == "stale_source"
    assert observed["source_fetched_at"] == additional._SNAPSHOT_CHECKED_AT
    selected = observed["items"][0]
    assert len(observed["items"]) == 9
    assert selected["period_end"] == "2026-09-30" and selected["metrics"]["revenue"] == 980_800_000
    past = additional.get_additional_issuer_results("NBIS", as_of=instant("2026-11-12T14:22:10+00:00"), db_manager=db)
    assert past["items"][0]["period_end"] == "2026-06-30"
    first = past["items"][-1]
    assert first["period_end"] == "2024-09-30" and first["metrics"]["diluted_eps"] is None
    before_first = additional.get_additional_issuer_results("NBIS", as_of=instant("2024-10-31T12:29:55+00:00"), db_manager=db)
    assert before_first["reason"] == "no_verified_quarters" and not before_first["items"]
    foundries = additional.get_additional_issuer_results("GFS", as_of=instant("2026-12-06T02:00:00+00:00"), db_manager=db)
    assert len(foundries["items"]) == 12
    oldest = foundries["items"][-1]
    assert oldest["period_end"] == "2023-12-31"
    assert (oldest["metrics"]["revenue"], oldest["metrics"]["diluted_eps"]) == (1_854_000_000, 0.5)
    assert [row["metrics"]["operating_cash_flow"] for row in foundries["items"][-3:]] == [402_000_000, 488_000_000, 684_000_000]


def test_ant_keeps_only_explicit_prospectus_revenue_and_original_acceptance(monkeypatch):
    from api.v1.schemas.stock_earnings import EarningsHistoryResponse
    from src.services.stock_earnings_history import load_stock_earnings_history

    source = {"cik": "0002130357", "source_quality": "fresh",
              "filings": [{"form": "8-K", "items": "2.02,9.01", "accepted_at": "2026-11-25T21:10:29+00:00"}]}
    monkeypatch.setattr(additional.edgar, "get_filing_source", lambda *args, **kwargs: source)
    early = instant("2026-11-19T11:05:49+00:00")
    assert not additional.get_additional_issuer_results("ANT", as_of=early)["items"]
    assert not load_stock_earnings_history("ANT", as_of=early)["quarters"]

    accepted = instant("2026-11-19T11:05:50+00:00")
    for cutoff in (accepted, instant("2026-11-25T22:05:50+00:00")):
        published = load_stock_earnings_history("ANT.US", as_of=cutoff)
        quarter, = EarningsHistoryResponse.model_validate(published).quarters
        assert (quarter.fiscal_year, quarter.fiscal_quarter) == (2026, 3)
        assert (quarter.period_start, quarter.period_end) == (date(2026, 7, 1), date(2026, 9, 30))
        assert quarter.metrics["revenue"] == 17_000_000_000
        for name in ("diluted_eps", "net_income", "operating_cash_flow"):
            assert quarter.metrics[name] is None
        assert quarter.metric_methods == {"revenue": "reported"}
        proof, = quarter.metric_filings["revenue"]
        assert proof.form == "424B4" and proof.accepted_at == proof.known_by == accepted
        assert proof.accession == "0001628280-26-074944" and proof.url == additional._ANT_PROSPECTUS
        assert "$17.0 billion" in proof.source_label

    offline = additional.get_additional_issuer_results("ANT", as_of=accepted, filing_source={})
    assert offline["source_quality"] == "stale" and len(offline["items"]) == 1
    wrong_issuer = additional.get_additional_issuer_results("ANT", as_of=accepted, filing_source={"cik": "0000320193"})
    assert wrong_issuer["reason"] == "issuer_mismatch" and not wrong_issuer["items"]
    assert load_stock_earnings_history("SOXX", as_of=accepted)["reason"] == "fund_not_applicable"


def test_sec_contact_header_does_not_leave_sec(monkeypatch):
    received = []
    sec_requests = []
    monkeypatch.setenv("DSA_SEC_USER_AGENT", "Synthetic testing contact qa@example.invalid")
    def transport(req):
        received.append((req.url.host, req.headers["User-Agent"]))
        return httpx.Response(200, text="<p>quarter</p>")
    def edgar_fetch(url, deadline, *, max_bytes, parser):
        sec_requests.append((url, max_bytes))
        return _Observation(parser(b"<p>quarter</p>"))
    monkeypatch.setattr(additional.edgar, "_request", edgar_fetch)
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        assert additional._download(client, additional._NEBIUS_FINANCIALS, float("inf")) is not None
        assert additional._download(client, "https://www.sec.gov/Archives/example.htm", float("inf")) is not None
        assert additional._download(client, "https://elsewhere.invalid/", float("inf")) is None
    assert received == [("nebius.com", "DailyStockAnalysis public results")]
    assert sec_requests == [("https://www.sec.gov/Archives/example.htm", additional._MAX_BODY)]


def test_existing_edgar_response_is_reused_even_if_unavailable(monkeypatch, tmp_path):
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'edgar.db'}")
    def unexpected(*args, **kwargs):
        pytest.fail("the initial SEC response was already available to the caller")
    monkeypatch.setattr(additional.edgar, "get_filing_source", unexpected)
    observed = additional.get_additional_issuer_results("GFS", as_of=instant("2026-12-06T02:00:00+00:00"),
                                                        db_manager=db, filing_source={})
    assert observed["source_quality"] == "stale"
    assert observed["items"][0]["metrics"]["net_income"] == -270_000_000


def test_formats_of_previous_release_tables():
    period = date(2026, 9, 30)
    gfs = html.fromstring(GFS_RELEASE.replace("Q3 2026", "Q3’26").replace("Cash from operating activities", "Cash from operations"))
    nbis = html.fromstring(NBIS_RELEASE.replace("Class A and Class B", "ClassA and ClassB"))
    assert additional._gfs_values(gfs, period)["diluted_eps"] == -0.49
    assert additional._gfs_values(gfs, period)["operating_cash_flow"] == 341_000_000
    assert additional._nbis_values(nbis, period)["diluted_eps"] == -0.13


def test_nebius_uses_current_column_when_prior_year_has_a_footnote():
    document = html.fromstring(NBIS_RELEASE.replace("<th>2025</th>", "<th>2025*</th>"))
    values = additional._nbis_values(document, date(2026, 9, 30))
    assert values["revenue"] == 980_800_000
    assert values["net_income"] == -37_500_000
    assert values["operating_cash_flow"] == -273_000_000


def test_nebius_original_quarter_summary_keeps_its_reported_revenue_only():
    document = html.fromstring("""
      <h1>Nebius Group N.V. announces third quarter 2024 financial results</h1>
      <p>Nebius Group N.V. (NASDAQ: NBIS) provides results for the quarter ended September 30, 2024.</p>
      <table><tr><th></th><th colspan="3">Three months ended September 30</th>
      <th colspan="3">Nine months ended September 30</th></tr>
      <tr><th>In USD millions</th><th>2023</th><th>2024</th><th>Change</th><th>2023</th><th>2024</th><th>Change</th></tr>
      <tr><td>Revenues</td><td>5.0</td><td>43.3</td><td>766</td><td>14.2</td><td>79.6</td><td>461</td></tr>
      <tr><td>Net loss from continuing operations</td><td>(96.8)</td><td>(51.8)</td></tr>
      </table>
    """)
    at = instant("2024-10-31T12:00:00+00:00")
    url = "https://www.sec.gov/Archives/edgar/data/1513845/example.htm"
    row = additional._release("NBIS", document, date(2024, 9, 30), at, url)
    assert row["metrics"]["revenue"] == 43_300_000
    assert row["metrics"]["net_income"] is None and row["metrics"]["diluted_eps"] is None
    assert additional._release("NBIS", document, date(2024, 6, 30), at, url) is None


def test_nebius_reads_original_total_income_and_gross_inputs_without_eps():
    document = html.fromstring("""
      <h1>Nebius Group N.V. announces third quarter 2024 financial results</h1>
      <p>Nebius Group N.V. (NASDAQ: NBIS) provides results for the quarter ended September 30, 2024.</p>
      <p>Unaudited condensed consolidated statements of operations (in USD millions)</p>
      """ + "<table><tr><td>Earlier presentation block</td></tr></table>" * 40 + """
      <table><tr><th></th><th colspan="2">Three months ended September 30,</th>
      <th colspan="2">Nine months ended September 30,</th></tr>
      <tr><th></th><th>2023*</th><th>2024</th><th>2023*</th><th>2024</th></tr>
      <tr><td>Revenues</td><td>5.0</td><td>43.3</td><td>14.2</td><td>79.6</td></tr>
      <tr><td>Cost of revenues(1)</td><td>7.5</td><td>18.9</td><td>22.1</td><td>45.9</td></tr>
      <tr><td>Net loss from continuing operations</td><td>(96.8)</td><td>(51.8)</td><td>(248.3)</td><td>(259.4)</td></tr>
      <tr><td>Net income / (loss) attributable to Nebius Group N.V.</td>
      <td>84.3</td><td>(94.2)</td><td>319.1</td><td>(508.2)</td></tr></table>
      <p>(1) These balances exclude depreciation and amortization expenses, which are presented separately.</p>
      <table><tr><th colSpan="2">Nine months ended September 30,</th><th colspan="2">Three months ended September 30,</th></tr>
      <tr><th>2023</th><th>2024</th><th>2023</th><th>2024</th></tr>
      <tr><td>Net cash used in operating activities</td><td>(100.0)</td><td>(200.0)</td><td>(20.0)</td><td>(41.0)</td></tr></table>
      <table><tr><th></th><th colspan="2">Three months ended September 30,</th></tr>
      <tr><th></th><th>2023</th><th>2024</th></tr>
      <tr><td>Net cash used in operating activities – continuing operations</td><td>(20.0)</td><td>(34.8)</td></tr></table>
    """)
    accepted = instant("2024-10-31T12:29:56+00:00")
    url = "https://www.sec.gov/Archives/edgar/data/1513845/000110465924112875/tm2427209d1_ex99-1.htm"
    item = additional._release("NBIS", document, date(2024, 9, 30), accepted, url)
    assert item["metrics"] == {
        "revenue": 43_300_000, "net_income": -94_200_000, "diluted_eps": None, "gross_profit": 24_400_000,
        "gross_margin_pct": pytest.approx(56.35103926), "operating_cash_flow": None,
    }
    assert item["metric_scopes"] == {"net_income": "issuer_attributable"}
    assert item["metric_methods"] == {"gross_profit": "revenue_less_cost", "gross_margin_pct": "derived_ratio"}
    assert "before separately reported depreciation and amortization" in item["metric_evidence"]["gross_margin_pct"]["source_label"]
    assert item["metric_evidence"]["net_income"]["source_url"] == url


def test_nebius_later_comparative_only_fills_matching_originals_after_its_filing(monkeypatch, tmp_path):
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'edgar.db'}")
    monkeypatch.setattr(additional.edgar, "get_filing_source", lambda *args, **kwargs: {"reason": "provider_unavailable"})

    def by_period(cutoff):
        result = additional.get_additional_issuer_results("NBIS", as_of=instant(cutoff), db_manager=db)
        return {row["period_end"]: row for row in result["items"]}

    early = by_period("2026-08-12T13:15:22+00:00")["2025-06-30"]
    assert early["metrics"]["net_income"] == 584_400_000
    assert early["metrics"]["diluted_eps"] is None and early["metrics"]["operating_cash_flow"] is None
    known = by_period("2026-08-12T13:15:23+00:00")["2025-06-30"]
    assert (known["metrics"]["diluted_eps"], known["metrics"]["operating_cash_flow"]) == (2.38, -171_600_000)
    assert known["source_url"] == early["source_url"]
    proof = known["metric_evidence"]["diluted_eps"]
    assert "000110465926094568" in proof["source_url"] and proof["known_by"] == "2026-08-12T13:15:23+00:00"

    prior = by_period("2025-11-13T12:01:48+00:00")
    assert prior["2025-09-30"]["metrics"]["diluted_eps"] is None
    current = by_period("2025-11-13T12:01:49+00:00")
    assert current["2025-09-30"]["metrics"]["diluted_eps"] == -0.50
    assert current["2025-09-30"]["metric_evidence"]["diluted_eps"]["source_url"].endswith("tm2531034d1_ex99-2.htm")
    assert current["2025-03-31"]["metrics"]["diluted_eps"] is None  # Later Q1 has different revenue and income.
    other_basis = {**early, "metrics": {**early["metrics"], "revenue": 104_000_000}}
    assert additional._fill_nbis_later_disclosures(other_basis, instant(proof["known_by"])) == other_basis


def test_globalfoundries_older_sec_filenames_are_candidates_by_exact_quarter_end():
    original = {"form": "6-K", "primary_document": "form6-kq325erxconformed.htm", "report_date": "2025-09-30",
                "accepted_at": "2025-11-12T12:07:56+00:00"}
    unrelated = {**original, "report_date": "2025-09-29"}
    archive = additional._candidate_quarters("GFS", [unrelated, original], {})
    assert archive == [(date(2025, 9, 30), [original])]


def test_nebius_live_summary_cannot_replace_verified_as_filed_metrics(monkeypatch):
    cutoff = instant("2026-12-06T02:00:00+00:00")
    archive = {row["period_end"]: row for row in additional._snapshot("NBIS", cutoff)}
    older, latest = archive["2025-12-31"], archive["2026-09-30"]
    live_summary = {**older, "metrics": {"revenue": older["metrics"]["revenue"]}}
    monkeypatch.setattr(additional, "_snapshot", lambda *args: [older])
    monkeypatch.setattr(additional.edgar, "_cached", lambda *args: SimpleNamespace(
        data={"items": [live_summary, latest]}, reason=None, observed_at=cutoff.timestamp()))

    rows = additional.get_additional_issuer_results("NBIS", as_of=cutoff)["items"]
    assert [row["period_end"] for row in rows] == ["2026-09-30", "2025-12-31"]
    assert rows[1]["metrics"]["net_income"] == -249_600_000
    assert rows[1]["metrics"]["operating_cash_flow"] == 834_300_000
    assert rows[1]["metric_methods"]["gross_profit"] == "revenue_less_cost"
