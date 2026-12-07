from copy import deepcopy
from datetime import date, datetime, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

from lxml import html

from api.v1.schemas.stock_earnings import EarningsHistoryResponse
from src.services import us_earnings_exhibit_eps as exhibits
from src.services.us_filing_source import _Observation
from src.services.us_quarterly_earnings import _verified_snapshot, normalize_quarterly_earnings

_CIK = "0000789019"
_ANNUAL = "0001193125-26-323660"
_8K = "0001193125-26-323632"
_PERIOD = "2026-06-30"
_CUTOFF = datetime(2026, 8, 1, tzinfo=timezone.utc)
_BASE = "https://www.sec.gov/Archives/edgar/data/789019/000119312526323632/"


def _history():
    return {"symbol": "MSFT", "cik": _CIK, "status": "partial", "reason": "limited_quarter_coverage",
            "coverage_reason": "limited_quarter_coverage", "quarters": [{
                "period_start": "2026-04-01", "period_end": _PERIOD, "fiscal_year": 2026, "fiscal_quarter": 4,
                "currency": "USD", "accounting_basis": "us_gaap", "filing": {
                    "accession": _ANNUAL, "form": "10-K", "filed": "2026-07-29", "accepted_at": "2026-07-29T20:15:00+00:00",
                    "url": "https://www.sec.gov/Archives/edgar/data/789019/000119312526323660/msft-20260630.htm",
                }, "metrics": {"revenue": 90_007_000_000, "diluted_eps": None}, "metric_methods": {"revenue": "reported"},
                "metric_filings": {}, "comparisons": {"yoy": {}, "qoq": {}},
            }]}


def _statement(heading="CONDENSED CONSOLIDATED STATEMENTS OF INCOME", quarter="Three Months Ended June 30,", currency="$"):
    return f"""<html><body><table>
        <tr><td colspan="9">{heading}</td></tr>
        <tr><td colspan="2"></td><td colspan="3">{quarter}</td><td></td><td colspan="3">Twelve Months Ended June 30,</td></tr>
        <tr><td colspan="2"></td><td>2025</td><td></td><td>2026</td><td></td><td>2025</td><td></td><td>2026</td></tr>
        <tr><td colspan="2">Earnings per share:</td></tr>
        <tr><td colspan="2">Diluted</td><td>{currency}3.65</td><td></td><td>{currency}4.81</td><td></td><td>{currency}13.64</td><td></td><td>{currency}17.95</td></tr>
        <tr><td colspan="2">Weighted-average shares used to compute earnings per share:</td></tr>
        <tr><td colspan="2">Diluted</td><td>7461</td><td></td><td>7443</td><td></td><td>7465</td><td></td><td>7453</td></tr>
    </table></body></html>"""


def test_gaap_exact_quarter_column_distinguishes_annual_and_other_currency():
    cutoff = date(2026, 6, 30)
    assert exhibits._gaap_eps(html.fromstring(_statement()), cutoff) == 4.81
    assert exhibits._gaap_eps(html.fromstring(_statement()), date(2025, 6, 30)) == 3.65
    assert exhibits._gaap_eps(html.fromstring(_statement(quarter="Twelve Months Ended June 30,")), cutoff) is None
    assert exhibits._gaap_eps(html.fromstring(_statement(currency="EUR ")), cutoff) is None
    assert exhibits._gaap_eps(html.fromstring(_statement(heading="Adjusted income statements")), cutoff) is None
    assert exhibits._gaap_eps(html.fromstring(_statement()), date(2026, 6, 29)) is None


def test_split_calendar_header_and_separate_accounting_parenthesis_use_quarter_only():
    document = """<p>Consolidated statements of loss</p><table>
      <tr><td></td><td colspan="3">Three months ended</td><td colspan="3">Year ended</td></tr>
      <tr><td></td><td colspan="3">December 31,</td><td colspan="3">December 31,</td></tr>
      <tr><td>U.S. dollars in thousands</td><td colspan="2">2025</td><td></td><td colspan="2">2025</td><td></td></tr>
      <tr><td>Basic and diluted net loss per share</td><td>$</td><td>(0.04</td><td>)</td><td>$</td><td>(0.44</td><td>)</td></tr>
    </table>"""
    end = date(2025, 12, 31)
    assert exhibits._gaap_eps(html.fromstring(document), end) == -.04
    assert exhibits._gaap_eps(html.fromstring(document.replace("Basic and diluted", "Basic")), end) is None
    assert exhibits._gaap_eps(html.fromstring(document.replace("U.S. dollars", "Canadian dollars")), end) is None
    assert exhibits._gaap_eps(html.fromstring(document.replace("Consolidated statements", "Adjusted Consolidated statements")), end) is None


def test_tesla_only_uses_its_current_explicit_gaap_quarter_and_never_a_recast_comparative():
    document = html.fromstring("""<div><font>F I N A N C I A L S U M M A R Y (Unaudited)
        ($ in millions, except percentages and per share data) Q4-2024 Q1-2025 Q2-2025 Q3-2025 Q4-2025 YoY
        Revenue 55 60 65 70 75 5% EPS attributable to common stockholders, diluted (GAAP) (1)
        0.60 0.12 0.33 0.39 0.24 -60% EPS attributable to common stockholders, diluted (non-GAAP)
        0.60 0.27 0.40 0.50 0.50 -17%</font></div>""")
    cik = "0001318605"
    assert exhibits._gaap_eps(document, date(2025, 12, 31), cik=cik) == .24
    assert exhibits._gaap_eps(document, date(2024, 12, 31), cik=cik) is None
    assert exhibits._gaap_eps(document, date(2025, 12, 31), cik="0000320193") is None


def test_index_picks_only_exact_original_exhibit_bound_to_issuer_and_accession():
    def index(url, kind="EX-99.1"):
        return html.fromstring(f"<table><tr><td>2</td><td>Release</td><td><a href='{url}'>Document</a></td><td>{kind}</td></tr></table>")

    assert exhibits._exhibit(index("press.htm"), _BASE + f"{_8K}-index.htm", _CIK, _8K) == _BASE + "press.htm"
    assert exhibits._exhibit(index("press.htm", "EX-99.2"), _BASE + f"{_8K}-index.htm", _CIK, _8K) is None
    assert exhibits._exhibit(index("https://external.test/press.htm"), _BASE + f"{_8K}-index.htm", _CIK, _8K) is None
    assert exhibits._exhibit(index("../other/press.htm"), _BASE + f"{_8K}-index.htm", _CIK, _8K) is None


def test_bundled_verified_real_filing_fills_only_missing_eps_and_keeps_provenance(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("bundled matched filing must not fetch from SEC")

    monkeypatch.setattr(exhibits, "_collect", unexpected)
    original = _history()
    response = exhibits.supplement_filed_quarter_eps(original, symbol="MSFT", as_of=_CUTOFF)
    validated = EarningsHistoryResponse.model_validate(response)
    current = validated.quarters[0]
    assert original["quarters"][0]["metrics"]["diluted_eps"] is None
    assert current.metrics == {"revenue": 90_007_000_000, "diluted_eps": 4.81}
    assert current.metric_methods["diluted_eps"] == "reported"
    assert current.metric_filings["diluted_eps"][0].url == _BASE + "msft-ex99_1.htm"
    assert current.metric_filings["diluted_eps"][0].form == "8-K"
    assert current.comparisons.yoy == {} and current.comparisons.qoq == {}
    assert validated.coverage_reason == "limited_quarter_coverage"
    assert exhibits.supplement_filed_quarter_eps(original, symbol="GOOGL", as_of=_CUTOFF) == original


def test_cached_collection_does_not_mix_dates_and_uses_stable_annual_key(tmp_path, monkeypatch):
    original = _history()
    first = datetime(2026, 7, 29, 20, 16, tzinfo=timezone.utc)
    second = datetime(2026, 7, 29, 23, 0, tzinfo=timezone.utc)
    item = deepcopy(exhibits._bundled()[_CIK][0])
    item["filing"]["accepted_at"] = "2026-07-29T21:30:00+00:00"
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'app.sqlite'}")
    calls = []

    def collect(symbol, cik, actual_targets, cutoff, db_manager):
        calls.append((symbol, cutoff))
        assert cutoff > second
        return _Observation({"items": [item]})

    monkeypatch.setattr(exhibits, "_bundled", lambda: {})
    monkeypatch.setattr(exhibits, "_collect", collect)
    assert exhibits.supplement_filed_quarter_eps(original, symbol="MSFT", as_of=first, db_manager=db) == original
    shown = exhibits.supplement_filed_quarter_eps(original, symbol="MSFT", as_of=second, db_manager=db)
    assert shown["quarters"][0]["metrics"]["diluted_eps"] == 4.81
    assert len(calls) == 1


def test_inflight_exhibit_lookup_preserves_current_rows_until_terminal_gap(tmp_path, monkeypatch):
    original = _history()
    started = Event()
    complete = Event()
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'app.sqlite'}")

    def collect(*args):
        started.set()
        assert complete.wait(3)
        return _Observation({"items": []})

    monkeypatch.setattr(exhibits, "_bundled", lambda: {})
    monkeypatch.setattr(exhibits, "_collect", collect)
    monkeypatch.setattr(exhibits, "_WAIT", 0.01)
    try:
        result = exhibits.supplement_filed_quarter_eps(original, symbol="MSFT", as_of=_CUTOFF, db_manager=db)
        assert started.wait(2)
        assert result["status"] == "partial" and result["reason"] == "source_pending"
        assert result["quarters"] == original["quarters"] and result["coverage_reason"] == original["coverage_reason"]
    finally:
        complete.set()
    with exhibits._LOCK:
        future, = exhibits._JOBS.values()
    future.result(timeout=2)
    assert exhibits.supplement_filed_quarter_eps(original, symbol="MSFT", as_of=_CUTOFF, db_manager=db) == original


def test_provider_can_check_three_annual_filings_in_twelve_quarter_span(tmp_path, monkeypatch):
    original = _history()
    for year, accession in ((2025, "0001193125-25-323660"), (2024, "0001193125-24-323660")):
        row = deepcopy(original["quarters"][0])
        row.update(period_start=f"{year}-04-01", period_end=f"{year}-06-30", fiscal_year=year)
        row["filing"].update(
            accession=accession, accepted_at=f"{year}-07-29T20:15:00+00:00",
            url=f"https://www.sec.gov/Archives/edgar/data/789019/{accession.replace('-', '')}/msft-{year}0630.htm",
        )
        original["quarters"].append(row)
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'app.sqlite'}")
    collect = Mock(return_value=_Observation({"items": []}))
    monkeypatch.setattr(exhibits, "_bundled", lambda: {})
    monkeypatch.setattr(exhibits, "_collect", collect)
    assert exhibits.supplement_filed_quarter_eps(original, symbol="MSFT", as_of=_CUTOFF, db_manager=db) == original
    collect.assert_called_once()
    assert [row["period_end"] for row in collect.call_args.args[2]] == ["2026-06-30", "2025-06-30", "2024-06-30"]


def test_tesla_archive_keeps_original_diluted_eps_across_twelve_quarters(monkeypatch):
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc)
    snapshot = _verified_snapshot("TSLA", {}, datetime.now(timezone.utc))
    assert snapshot is not None
    history = normalize_quarterly_earnings("TSLA", snapshot, as_of=cutoff)
    collect = Mock(side_effect=AssertionError("The verified bundle covers all three quarters"))
    monkeypatch.setattr(exhibits, "_collect", collect)
    filled = exhibits.supplement_filed_quarter_eps(history, symbol="TSLA", as_of=cutoff)

    quarters = filled["quarters"]
    assert len(quarters) == 12
    assert all(row["metrics"]["revenue"] is not None and row["metrics"]["diluted_eps"] is not None for row in quarters)
    assert quarters[7]["period_end"] == "2024-12-31" and quarters[7]["metrics"]["diluted_eps"] == 0.66
    original = quarters[-1]
    assert original["period_end"] == "2023-12-31" and original["metrics"]["diluted_eps"] == 2.27
    evidence, = original["metric_filings"]["diluted_eps"]
    assert evidence["accepted_at"] == "2024-01-24T22:24:27+00:00"
    assert evidence["url"].endswith("/000095017024007073/tsla-ex99_1.htm")
    collect.assert_not_called()
