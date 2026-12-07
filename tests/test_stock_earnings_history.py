"""Public company disclosures reaching charts and call scopes, independent of individual feed fixtures."""

import calendar
from copy import deepcopy
from datetime import datetime

from api.v1.schemas.stock_earnings import EarningsHistoryResponse
from src.services.stock_earnings_history import merge_issuer_quarters


def moment(text):
    return datetime.fromisoformat(text)


def release(year=2026, quarter=3, start="2025-07-28", end="2025-10-26", published="2025-11-19", **metrics):
    return dict(symbol="NVDA", fiscal_year=year, fiscal_quarter=quarter, period_start=start, period_end=end,
                published_date=published, published_at=None, known_by=published + "T22:00:00+00:00",
                source_url="https://investor.nvidia.com/financial-info/quarterly-results/", source_label="NVIDIA",
                currency="USD", accounting_basis="us_gaap", metrics=metrics)


def filing(from_release, *, eps=None):
    source = dict(accession="0001045810-25-000001", form="10-Q", url="https://www.sec.gov/Archives/example.htm",
                  filed=from_release["published_date"], accepted_at=from_release["known_by"])
    vals = {**from_release["metrics"], "diluted_eps": eps}
    return {**{k: from_release[k] for k in ("fiscal_year", "fiscal_quarter", "period_start", "period_end",
                                              "currency", "accounting_basis")},
            "filing": source, "metrics": vals, "metric_methods": {k: "reported" for k, v in vals.items() if v is not None},
            "metric_filings": {k: [source] for k, v in vals.items() if v is not None}, "comparisons": {"qoq": {}, "yoy": {}}}


def history(*quarters):
    return dict(symbol="NVDA", cik="0001045810", source="sec_edgar", status="partial", reason="limited_quarter_coverage",
                quarters=list(quarters), source_quality="fresh", source_fetched_at="2026-11-18T23:00:00Z",
                recent_announcements=[])


def merge(formal, *rows, until="2026-12-04T18:00:00Z", **changes):
    evidence = dict(symbol="NVDA", items=rows, source_quality="fresh", source_fetched_at="2026-11-18T23:01:00Z")
    return merge_issuer_quarters(formal, {**evidence, **changes}, symbol="NVDA", as_of=moment(until))


def test_new_quarter_reaches_view_only_after_evidenced_publication_and_preserves_provenance():
    prev = release(revenue=100, net_income=-10, diluted_eps=-.1, gross_profit=75)
    prior = filing(prev, eps=-.1)
    current = release(2027, 3, "2026-07-27", "2026-10-25", "2026-11-17", revenue=200, net_income=15, diluted_eps=.15, gross_profit=120)
    cutoff = "2026-11-17T21:59:59Z"
    assert merge(history(prior), current, until=cutoff)["quarters"] == [prior]
    result = merge(history(prior), current, until=current["known_by"])
    first = EarningsHistoryResponse.model_validate(result).quarters[0]
    assert first.filing.accepted_at is None and first.filing.source_kind == "issuer_release"
    assert first.filing.published_at is None and first.filing.known_by == moment(current["known_by"])
    assert first.comparisons.yoy["revenue"].change_pct == 100 and first.comparisons.yoy["net_income"].turn == "loss_to_profit"
    assert "diluted_eps" not in first.comparisons.yoy
    assert first.metrics["gross_margin_pct"] == 60 and first.metric_methods["gross_margin_pct"] == "derived_ratio"
    current["comparison_eps"] = {prev["period_end"]: -.1}
    assert merge(history(prior), current)["quarters"][0]["comparisons"]["yoy"]["diluted_eps"]["turn"] == "loss_to_profit"


def test_commensurate_issuer_values_fill_only_gaps_and_formal_filings_retain_precedence():
    item = release(revenue=100, net_income=17, diluted_eps=.3)
    source = history(filing(item))
    original = deepcopy(source)
    result = merge(source, item)
    quarter = result["quarters"][0]
    assert result["source"] == "sec_edgar_and_issuer_ir" and original == source
    assert quarter["filing"]["form"] == "10-Q" and quarter["metric_filings"]["revenue"][0]["form"] == "10-Q"
    assert quarter["metrics"]["diluted_eps"] == .3
    assert quarter["metric_filings"]["diluted_eps"][0]["source_kind"] == "issuer_release"
    assert merge(source, {**item, "metrics": {**item["metrics"], "revenue": 72}}) == source
    assert merge(source, {**item, "currency": "EUR"}) == source
    assert merge({**source, "cik": "0000000001"}, item)["quarters"] == original["quarters"]
    filled = history(filing(item, eps=.35))
    assert merge(filled, item) == filled


def test_8k_exhibit_can_prove_an_announced_quarter_before_the_periodic_filing():
    from src.services.us_issuer_quarter_releases import _visible
    from src.services.us_filing_source import _Observation
    cutoff = moment("2026-11-17T21:20:51Z")
    candidate, = _visible("NVDA", _Observation(), cutoff)
    assert not merge(history(), candidate, until="2026-11-17T21:20:50Z")["quarters"]
    result = merge(history(), candidate, until=cutoff.isoformat())
    proof = EarningsHistoryResponse.model_validate(result).quarters[0].filing
    assert result["source"] == "sec_edgar"
    assert proof.form == "8-K" and proof.accepted_at == cutoff and proof.published_at is None
    assert proof.accession == candidate["accession"] and proof.url == candidate["source_url"]
    assert not merge(history(), {**candidate, "cik": "0000320193"})["quarters"]
    assert not merge(history(), {**candidate, "source_url": "https://www.sec.gov/foreign.htm"})["quarters"]


def test_rolling_twelve_fiscal_slots_excludes_future_and_does_not_fill_gaps_with_old_quarters():
    def point(year, quarter):
        month = quarter * 3
        end = f"{year}-{month:02}-{calendar.monthrange(year, month)[1]}"
        announced = f"{year + int(quarter == 4)}-{month % 12 + 1:02}-20"
        return release(year, quarter, f"{year}-{month - 2:02}-01", end, announced, revenue=year * 10 + quarter)

    omitted = (2024, 2)
    issued = [point(y, q) for y in range(2023, 2027) for q in range(1, 5) if (y, q) != omitted]
    periodic = [filing(point(y, q)) for y, q in ((2026, 2), (2025, 4), (2023, 4), (2023, 3))]
    result = merge(history(*periodic), *issued)
    rows = result["quarters"]
    assert result["coverage_reason"] == "limited_quarter_coverage"
    assert len(rows) == 11 and rows[0]["period_end"] == "2026-09-30" and rows[-1]["period_end"] == "2023-12-31"
    assert all((row["fiscal_year"], row["fiscal_quarter"]) != omitted for row in rows)
    assert next(row["filing"]["form"] for row in rows if row["period_end"] == "2025-12-31") == "10-Q"


def test_conflicts_and_wrong_symbol_are_excluded_and_only_used_sources_affect_freshness():
    raw = release(revenue=100)
    empty = {**history(), "source_quality": "unavailable"}
    assert merge(empty, {**raw, "symbol": "NOK"}, {**raw, "source_url": "http://insecure.invalid/"}) == empty
    assert merge(empty, raw, {**raw, "metrics": {"revenue": 800}}) == empty
    assert merge(empty, raw, {**raw, "period_end": "2025-10-25"}) == empty
    assert merge(empty, {**raw, "published_at": "2026-12-12T22:00:00Z"}) == empty
    result = merge(empty, raw, source_quality="stale")
    assert result["source"] == "issuer_ir" and result["reason"] == "stale_source"
    assert result["source_fetched_at"] == "2026-11-18T23:01:00+00:00"


def test_verified_issuer_resource_explains_unavailable_standalone_periods():
    stock = history()
    value = merge(stock, reason="no_standalone_issuer_quarters", issuer_url="https://investor.nvidia.com/")
    assert value["issuer_url"] == "https://investor.nvidia.com/" and not value["quarters"]
    assert merge(stock, reason="no_standalone_issuer_quarters", issuer_url="javascript:alert(1)") == stock


def test_pending_disclosure_rechecks_without_hiding_existing_periods():
    values = history()
    assert merge(values, status="pending")["reason"] == "source_pending"
    assert merge(values, status="pending")["status"] == "pending"
    row = filing(release(revenue=50))
    partial = merge(history(row), reason="source_pending")
    assert partial["quarters"] == [row] and partial["status"] == "partial"


def test_release_cannot_bind_prior_eps_to_a_conflicting_current_value_or_be_known_before_its_date():
    older = release(revenue=100, diluted_eps=.2)
    new = release(2027, 3, "2026-07-27", "2026-10-25", "2026-11-17", revenue=120, diluted_eps=.5)
    changed = {**new, "metrics": {"revenue": 999, "diluted_eps": 1.25}, "comparison_eps": {older["period_end"]: .2}}
    mixed = merge(history(filing(new, eps=.5)), older, changed)
    assert "diluted_eps" not in mixed["quarters"][0]["comparisons"]["yoy"]
    wrong_date = {**new, "published_date": "2026-11-23", "known_by": "2026-11-18T22:00:00Z"}
    assert not merge(history(), wrong_date, until="2026-11-19T22:00:00Z")["quarters"]


def test_represented_sales_use_disclosed_comparable_and_preserve_original_amount():
    a = {**release(revenue=4828, net_income=90), "symbol": "NOK", "currency": "EUR", "accounting_basis": "ifrs"}
    b = {**release(2027, 3, "2026-07-27", "2026-10-25", "2026-11-17", revenue=5154, net_income=156),
         "symbol": "NOK", "currency": "EUR", "accounting_basis": "ifrs", "comparison_metrics": {a["period_end"]: {"revenue": 4700}}}
    rows = merge_issuer_quarters({**history(), "symbol": "NOK", "cik": "0000924613"},
                                 {"symbol": "NOK", "items": [a, b]}, symbol="NOK", as_of=moment("2026-12-05T05:00:00Z"))
    compare = rows["quarters"][0]["comparisons"]["yoy"]
    assert compare["revenue"]["previous"] == 4700 and compare["revenue"]["original_previous"] == 4828
    assert compare["revenue"]["delta"] == 454 and compare["revenue"]["comparison_source_url"] == b["source_url"]
    assert rows["quarters"][1]["metrics"]["revenue"] == 4828 and "net_income" not in compare


def test_additional_metric_source_obeys_its_own_publication_time():
    item = release(revenue=100, diluted_eps=1.23)
    item["metric_evidence"] = {"diluted_eps": {
        "source_url": "https://www.sec.gov/Archives/edgar/data/1/attached.htm", "source_label": "SEC exhibit",
        "published_date": "2025-11-21", "published_at": None, "known_by": "2025-11-21T18:30:00Z",
    }}
    early = merge(history(), item, until="2025-11-21T18:29:59Z")["quarters"][0]
    assert early["metrics"]["revenue"] == 100 and early["metrics"]["diluted_eps"] is None
    later = merge(history(), item, until="2025-11-21T18:30:00Z")["quarters"][0]
    assert later["metrics"]["diluted_eps"] == 1.23 and later["metric_filings"]["diluted_eps"][0]["source_label"] == "SEC exhibit"


def test_attached_filing_proves_prior_eps_even_when_prior_standalone_row_lacks_it():
    old = release(revenue=100)
    new = release(2027, 3, "2026-07-27", "2026-10-25", "2026-11-17", revenue=110, diluted_eps=.4)
    url = "https://www.sec.gov/Archives/earnings-exhibit.htm"
    prior = {old["period_end"]: {"diluted_eps": .25}}
    new.update(comparison_metrics=prior, metric_evidence={"diluted_eps": {
        "source_url": url, "source_label": "SEC exhibit", "published_date": "2026-11-18",
        "known_by": "2026-11-18T16:30:00Z", "comparison_metrics": prior,
    }})
    before = merge(history(), old, new, until="2026-11-18T16:29:59Z")
    assert "diluted_eps" not in before["quarters"][0]["comparisons"]["yoy"]
    after = merge(history(), old, new)
    comparison = after["quarters"][0]["comparisons"]["yoy"]["diluted_eps"]
    assert comparison["original_previous"] is None and comparison["previous"] == .25 and comparison["comparison_source_url"] == url
    assert after["quarters"][1]["metrics"]["diluted_eps"] is None


def test_revenue_less_cost_provenance_and_net_income_scope_are_independent():
    prior = release(revenue=100, net_income=-10, gross_profit=70)
    prior.update(metric_scopes={"net_income": "issuer_attributable"},
                 metric_methods={"gross_profit": "revenue_less_cost"})
    current = release(2027, 3, "2026-07-27", "2026-10-25", "2026-11-17",
                      revenue=200, net_income=15, gross_profit=120)
    newer, older = EarningsHistoryResponse.model_validate(merge(history(), prior, current)).quarters
    assert older.metric_scopes == {"net_income": "issuer_attributable"}
    assert older.metric_methods["gross_profit"] == "revenue_less_cost"
    assert older.metric_methods["gross_margin_pct"] == "derived_ratio"
    assert older.metrics["gross_margin_pct"] == 70
    assert newer.comparisons.yoy["revenue"].change_pct == 100
    assert "net_income" not in newer.comparisons.yoy


def test_release_comparative_enriches_fully_filed_values_with_its_source():
    prev = release(revenue=100, net_income=12)
    current = release(2027, 3, "2026-07-27", "2026-10-25", "2026-11-17", revenue=150, net_income=17)
    prior = filing(prev)
    prior["metric_scopes"] = {"net_income": "issuer_attributable"}
    official = history(prior, filing(current))
    source_original = deepcopy(official)
    current["comparison_metrics"] = {prev["period_end"]: {"revenue": 100, "net_income": 10}}
    quarter = merge(official, current)["quarters"][0]

    assert official == source_original
    assert quarter["metrics"]["net_income"] == 17
    yoy = quarter["comparisons"]["yoy"]
    assert yoy["net_income"]["previous"] == 10
    assert yoy["net_income"]["original_previous"] == 12
    assert yoy["net_income"]["comparison_source_url"] == current["source_url"]
    assert yoy["revenue"]["comparison_source_url"] == current["source_url"]


def test_nebius_restatement_remains_a_comparison_and_keeps_its_point_in_time():
    from src.services.us_additional_issuer_results import _snapshot
    from src.services.stock_earnings_history import merge_issuer_quarters

    october = moment("2026-11-12T14:22:10Z")
    accepted = moment("2026-11-12T14:22:11Z")
    prior_context = dict(symbol="NBIS", cik="0001513845", source="sec_edgar", status="unavailable", quarters=[])
    def load(cutoff):
        filings = {"symbol": "NBIS", "items": _snapshot("NBIS", cutoff)}
        return merge_issuer_quarters(prior_context, filings, symbol="NBIS", as_of=cutoff)["quarters"]

    before = load(october)
    assert before[0]["period_end"] == "2026-06-30"
    rows = load(accepted)
    latest, first = rows[0], next(q for q in rows if q["period_end"] == "2026-03-31")
    assert latest["period_end"] == "2026-09-30"
    yoy = latest["comparisons"]["yoy"]
    assert yoy["net_income"]["delta"] == 82_100_000
    assert yoy["net_income"]["change_pct"] is None
    assert yoy["revenue"]["previous"] == 146_100_000
    assert len(yoy) == 6
    sequential = latest["comparisons"]["qoq"]["revenue"]
    assert sequential["previous"] == 582_300_000
    assert sequential["current"] == 980_800_000
    assert round(sequential["change_pct"]) == 68
    assert sequential["comparison_source_url"].endswith("tm2629571d1_ex99-2.htm")
    assert "diluted_eps" not in latest["comparisons"]["qoq"]
    for row in rows[:5]:
        assert "revenue" in row["comparisons"]["qoq"]
    # The company's Q2 2025 sequential claim used a later Toloka reporting basis.
    assert "revenue" not in rows[5]["comparisons"]["qoq"]
    assert first["comparisons"]["yoy"]["revenue"]["previous"] == 50_900_000
    assert first["comparisons"]["yoy"]["revenue"]["original_previous"] == 55_300_000
    assert next(row for row in rows if row["period_end"] == "2025-03-31")["metrics"]["revenue"] == 55_300_000


def test_credo_preliminary_quarter_and_exact_eps_comparison_are_known_at_original_8k():
    from src.services.us_issuer_quarter_releases import get_issuer_quarter_releases
    code = "CRDO"
    released = moment("2026-12-01T21:11:31Z")
    ending = moment("2026-12-01T21:11:30Z")
    earlier = get_issuer_quarter_releases(code, as_of=ending)
    assert not earlier["items"]
    latest = get_issuer_quarter_releases(code, as_of=released)
    historical = release(2027, 1, "2026-05-03", "2026-08-01", "2026-09-01",
                         revenue=479_003_000, net_income=129_425_000, gross_profit=309_080_000)
    base = {**history(filing(historical, eps=.67)), "symbol": code, "cik": "0001807794"}
    new = merge_issuer_quarters(base, latest, symbol=code, as_of=released)
    quarter = EarningsHistoryResponse.model_validate(new).quarters[0]
    assert quarter.period_end.isoformat() == "2026-10-31"
    assert quarter.filing.url.endswith("credoq22027ex-991.htm") and quarter.filing.accepted_at == released
    assert quarter.metrics["operating_cash_flow"] is None
    eps = quarter.comparisons.qoq["diluted_eps"]
    assert (eps.current, eps.previous) == (.8, .67)
    assert eps.comparison_source_url == quarter.filing.url
