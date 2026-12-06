from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from threading import Event
from time import monotonic, sleep

from lxml import html
from openpyxl import Workbook

from src.services import us_foreign_issuer_results as foreign


def _nok_document(*, continuing=False):
    scope = "from continuing operations" if continuing else "for the period"
    return f"""
        <html><head><meta property="article:published_time" content="2026-10-22T03:00:00Z"></head>
        <body><h1>Nokia Corporation Interim Report for Q3 2026</h1>
        <p>Nokia Corporation<br>Interim report<br>22 October 2026 at 08:00 EEST</p>
        <table>
          <tr><td>EUR million (except for EPS in EUR)</td><td>Q3'26</td><td>Q3'25</td><td>Q1-Q3'26</td></tr>
          <tr><td>Reported results</td><td></td><td></td><td></td></tr>
          <tr><td>Net sales</td><td>5 154</td><td>4 700</td><td>14 402</td></tr>
          <tr><td>Profit/(loss) for the period</td><td>(156)</td><td>80</td><td>248</td></tr>
          <tr><td>Gross margin %</td><td>42.2%</td><td>44.4%</td><td>50.0%</td></tr>
          <tr><td>EPS {scope}, diluted</td><td>0.00</td><td>0.01</td><td>0.05</td></tr>
          <tr><td>Comparable results</td><td></td><td></td><td></td></tr>
          <tr><td>Net sales</td><td>5 162</td><td>4 705</td><td>14 405</td></tr>
          <tr><td>Net cash from operating activities</td><td>605</td><td>448</td><td>1 747</td></tr>
          <tr><td>EPS {scope}, diluted</td><td>0.09</td><td>0.06</td><td>0.21</td></tr>
        </table></body></html>
    """.encode()


NOK_CANDIDATE = (
    2026, 3, date(2026, 12, 4),
    ("https://www.nokia.com/newsroom/nokia-corporation-interim-report-for-q3-2026/",),
)
ARM_PUBLISHED = date(2026, 5, 6)
ARM_CANDIDATE = (2026, 4, ARM_PUBLISHED, "https://investors.arm.com/static-files/arm-demo")


def test_nokia_reads_the_reported_quarter_and_actual_helsinki_release_clock(monkeypatch):
    monkeypatch.setattr(foreign, "_download", lambda url: _nok_document())
    row = foreign._nok_item(NOK_CANDIDATE)
    assert row["period_start"] == "2026-07-01"
    assert row["period_end"] == "2026-09-30"
    assert row["published_date"] == "2026-10-22"
    assert row["published_at"] == "2026-10-22T08:00:00+03:00"
    assert row["known_by"] == "2026-10-22T05:00:00+00:00"
    assert row["currency"] == "EUR" and row["accounting_basis"] == "ifrs"
    assert row["metrics"] == {"revenue": 5_154_000_000, "net_income": -156_000_000, "gross_margin_pct": 42.2, "diluted_eps": 0.0}
    assert row["comparison_eps"] == {"2025-09-30": 0.01}
    assert row["comparison_metrics"]["2025-09-30"] == {
        "revenue": 4_700_000_000, "gross_margin_pct": 44.4, "net_income": 80_000_000, "diluted_eps": 0.01,
    }


def test_nokia_rejects_wrong_period_and_does_not_promote_continuing_eps_to_total(monkeypatch):
    document = _nok_document(continuing=True)
    monkeypatch.setattr(foreign, "_download", lambda url: document)
    assert not foreign._nok_item((2025, *NOK_CANDIDATE[1:]))
    row = foreign._nok_item(NOK_CANDIDATE)
    assert "diluted_eps" not in row["metrics"] and not row["comparison_eps"]
    assert row["comparison_metrics"]["2025-09-30"]["revenue"] == 4_700_000_000
    unrelated_table = html.fromstring(document.replace(b"Q3'26", b"Q1-Q3'26"))
    assert foreign._nok_reported_metrics(unrelated_table, 2026, 3) == ({}, {})


def _arm_book(*, wrong_day=False, raw_currency=False):
    book = Workbook()
    income = book.active
    income.title = "IS"
    cash = book.create_sheet("CF")
    for sheet in (income, cash):
        sheet["A4"] = "Arm Holdings plc"
        sheet["A5"] = "Published on May 6, 2026"
        sheet["B9"] = "(in millions, except per share amounts)"
        sheet["D8"] = "Q4"
        sheet["D9"] = datetime(2025 if wrong_day else 2026, 3, 31)
        sheet["D10"] = "FYE26"
        sheet["E8"] = "FY"
        sheet["E9"] = datetime(2026, 3, 31)
        sheet["E10"] = "FYE26"
        sheet["E14"] = 9_999
    income["B12"] = "Condensed Consolidated Income Statements (Unaudited)"
    for row, label, value in (
        (14, "Total revenue", 1_490),
        (16, "Gross profit", 1_458),
        (28, "Net income from continuing operations", 315),
        (33, "Net income (loss)", 313),
        (35, "Net income (loss) per share attributable to ordinary shareholders", None),
        (37, "Diluted", 0.29),
        (42, "Diluted", 2000),
    ):
        income[f"B{row}"] = label
        income[f"D{row}"] = value
    income["D33"].number_format = '"$"#,##0'
    cash["B30"] = "Net cash provided by (used for) operating activities"
    cash["D30"] = 260
    if raw_currency:
        for sheet, rows in ((income, (14, 16, 33)), (cash, (30,))):
            for row in rows:
                sheet[f"D{row}"].value *= 1_000_000
                sheet[f"D{row}"].number_format = '"$"#,##0,,'
    target = BytesIO()
    book.save(target)
    return target.getvalue()


def test_arm_workbook_keeps_the_quarter_with_the_same_annual_end_and_preserves_currency(monkeypatch):
    for raw_currency in (False, True):
        corpus = _arm_book(raw_currency=raw_currency)
        monkeypatch.setattr(foreign, "_download", lambda *_args, **_kwargs: corpus)
        row = foreign._arm_item(ARM_CANDIDATE)
        assert row["period_start"] == "2026-01-01"
        assert row["period_end"] == "2026-03-31"
        assert row["known_by"] == "2026-05-07T04:00:00+00:00"
        assert row["published_at"] is None and row["currency"] == "USD" and row["accounting_basis"] == "us_gaap"
        assert row["metrics"]["revenue"] == 1_490_000_000 and row["metrics"]["operating_cash_flow"] == 260_000_000
        assert row["metrics"]["gross_profit"] == 1_458_000_000
        assert row["metrics"]["net_income"] == 313_000_000
        assert row["metrics"]["diluted_eps"] == 0.29
        assert row["metric_methods"] == {"gross_margin_pct": "derived_ratio"}


def test_arm_rejects_mislabeled_workbook_instead_of_reassigning_financial_totals(monkeypatch):
    monkeypatch.setattr(foreign, "_download", lambda *_args, **_kwargs: _arm_book(wrong_day=True))
    assert foreign._arm_item(ARM_CANDIDATE) is None


def test_bundled_issuer_result_is_immediate_and_filtered_by_publication(monkeypatch, tmp_path):
    monkeypatch.setattr(foreign, "_cache_path", lambda db: tmp_path / "test.sqlite")
    monkeypatch.setattr(foreign, "_JOBS", {(tmp_path / "test.sqlite", "issuer-quarter-v2:NOK:2026")})
    early = datetime(2026, 10, 22, 4, 59, 59, tzinfo=timezone.utc)
    late = datetime(2026, 10, 22, 5, 0, tzinfo=timezone.utc)
    before = foreign.get_us_foreign_issuer_results("NOK", as_of=early)
    after = foreign.get_us_foreign_issuer_results("NOK", as_of=late)
    assert before["items"] and after["source_quality"] == "stale"
    assert before["items"][0]["period_end"] == "2026-06-30"
    assert after["items"][0]["period_end"] == "2026-09-30"
    filing_acceptance = datetime(2026, 10, 22, 11, 51, 3, tzinfo=timezone.utc)
    assert "diluted_eps" not in after["items"][0]["metrics"]
    evidence = foreign.get_us_foreign_issuer_results("NOK", as_of=filing_acceptance)["items"][0]
    assert evidence["metrics"]["diluted_eps"] == 0.03
    assert evidence["metrics"]["gross_profit"] == 2_176_000_000
    assert evidence["metrics"]["operating_cash_flow"] == 95_000_000
    assert evidence["comparison_eps"] == {"2025-09-30": 0.01}
    assert evidence["comparison_metrics"]["2025-09-30"]["revenue"] == 4_700_000_000
    assert evidence["metric_evidence"]["diluted_eps"]["known_by"] == filing_acceptance.isoformat()
    assert "924613/000110465926117972/" in evidence["metric_evidence"]["diluted_eps"]["source_url"]


def test_bundled_arm_eps_retains_separate_exact_filing_evidence(monkeypatch, tmp_path):
    database = tmp_path / "test.sqlite"
    monkeypatch.setattr(foreign, "_cache_path", lambda db: database)
    monkeypatch.setattr(foreign, "_JOBS", {(database, "issuer-quarter-v2:ARM:2026")})
    latest = foreign.get_us_foreign_issuer_results("ARM", as_of=datetime(2026, 12, 4, tzinfo=timezone.utc))["items"][0]
    eps_source = latest["metric_evidence"]["diluted_eps"]
    assert latest["metrics"]["diluted_eps"] == 0.12
    assert latest["comparison_eps"] == {"2025-09-30": 0.22}
    assert eps_source["known_by"] == "2026-11-04T21:02:18+00:00"
    assert "exhibit992" in eps_source["source_url"]
    assert latest["source_url"] != eps_source["source_url"]


def test_arm_covers_twelve_quarters_with_own_gaap_diluted_eps_evidence(monkeypatch, tmp_path):
    database = tmp_path / "test.sqlite"
    monkeypatch.setattr(foreign, "_cache_path", lambda db: database)
    monkeypatch.setattr(foreign, "_JOBS", {(database, "issuer-quarter-v2:ARM:2026")})
    result = foreign.get_us_foreign_issuer_results("ARM", as_of=datetime(2026, 12, 4, tzinfo=timezone.utc))
    rows = result["items"]
    assert [(row["period_end"], row["metrics"]["diluted_eps"]) for row in rows] == [
        ("2026-09-30", 0.12), ("2026-06-30", 0.25), ("2026-03-31", 0.29), ("2025-12-31", 0.21),
        ("2025-09-30", 0.22), ("2025-06-30", 0.12), ("2025-03-31", 0.20), ("2024-12-31", 0.24),
        ("2024-09-30", 0.10), ("2024-06-30", 0.21), ("2024-03-31", 0.21), ("2023-12-31", 0.08),
    ]
    evidence = [row.get("metric_evidence", {}).get("diluted_eps", row) for row in rows]
    assert len({proof["source_url"] for proof in evidence}) == 12
    assert all(proof["source_label"] == "Arm Form 6-K, Exhibit 99.2" for proof in evidence)


def test_nokia_quarters_are_complete_and_new_arm_rows_respect_2024_cutoff(monkeypatch, tmp_path):
    database = tmp_path / "test.sqlite"
    monkeypatch.setattr(foreign, "_cache_path", lambda db: database)
    monkeypatch.setattr(foreign, "_JOBS", {(database, "issuer-quarter-v2:NOK:2026"), (database, "issuer-quarter-v2:ARM:2024")})
    nokia = foreign.get_us_foreign_issuer_results("NOK", as_of=datetime(2026, 12, 4, tzinfo=timezone.utc))["items"]
    assert len(nokia) == 12 and nokia[-1]["period_end"] == "2023-12-31"
    assert all(row["currency"] == "EUR" and "diluted_eps" in row["metrics"] for row in nokia)
    assert all(all(key in row["metrics"] for key in ("gross_profit", "operating_cash_flow")) for row in nokia)
    assert (nokia[-1]["metrics"]["gross_profit"], nokia[-1]["metrics"]["operating_cash_flow"]) == (2_385_000_000, 1_870_000_000)

    accepted = datetime.fromisoformat("2024-11-06T21:02:39+00:00")
    before = foreign.get_us_foreign_issuer_results("ARM", as_of=accepted - timedelta(seconds=1))["items"]
    after = foreign.get_us_foreign_issuer_results("ARM", as_of=accepted)["items"]
    assert before[0]["period_end"] == "2024-06-30"
    assert before[0]["metrics"]["operating_cash_flow"] == -290_000_000
    assert after[0]["period_end"] == "2024-09-30" and after[0]["metrics"]["revenue"] == 844_000_000
    assert after[0]["metrics"]["operating_cash_flow"] == 6_000_000
    assert after[0]["metric_evidence"]["operating_cash_flow"]["known_by"] == accepted.isoformat()
    assert after[0]["known_by"] == accepted.isoformat()


def test_nokia_financial_statements_obey_the_exact_filing_or_dated_report_cutoff(monkeypatch, tmp_path):
    database = tmp_path / "test.sqlite"
    monkeypatch.setattr(foreign, "_cache_path", lambda db: database)
    monkeypatch.setattr(foreign, "_JOBS", {(database, "issuer-quarter-v2:NOK:2026")})
    for known, period, gross, cash, suffix in (
        ("2026-07-23T11:50:42+00:00", "2026-06-30", 2_146_000_000, -620_000_000, "tm2621179d1_6k.htm"),
        ("2026-04-23T21:00:00+00:00", "2026-03-31", 1_988_000_000, 783_000_000, "nokia_results_2026_q1.pdf"),
    ):
        at = datetime.fromisoformat(known)
        before = foreign.get_us_foreign_issuer_results("NOK", as_of=at - timedelta(seconds=1))["items"][0]
        after = foreign.get_us_foreign_issuer_results("NOK", as_of=at)["items"][0]
        assert before["period_end"] == after["period_end"] == period
        assert before["metrics"].get("operating_cash_flow") is None and before["metrics"].get("gross_profit") is None
        assert (after["metrics"]["gross_profit"], after["metrics"]["operating_cash_flow"]) == (gross, cash)
        proof = after["metric_evidence"]["gross_profit"]
        assert proof["source_url"].endswith(suffix) and proof["known_by"] == known
        if suffix.endswith(".pdf"):
            assert proof["published_at"] is None  # The issuer copy has a date, without a verifiable time.


def test_arm_exact_acceptance_reveals_only_fields_verified_in_that_release(monkeypatch, tmp_path):
    database = tmp_path / "test.sqlite"
    monkeypatch.setattr(foreign, "_cache_path", lambda db: database)
    monkeypatch.setattr(foreign, "_JOBS", {(database, "issuer-quarter-v2:ARM:2026")})
    accepted = datetime.fromisoformat("2026-07-29T20:02:28+00:00")
    early = foreign.get_us_foreign_issuer_results("ARM", as_of=accepted - timedelta(seconds=1))["items"][0]
    exact = foreign.get_us_foreign_issuer_results("ARM", as_of=accepted)["items"][0]
    later = foreign.get_us_foreign_issuer_results("ARM", as_of=datetime(2026, 7, 30, 4, tzinfo=timezone.utc))["items"][0]
    assert early["period_end"] == "2026-03-31"
    assert exact["period_end"] == later["period_end"] == "2026-06-30"
    assert exact["known_by"] == accepted.isoformat()
    assert exact["metrics"] == {"revenue": 1_289_000_000, "diluted_eps": 0.25}
    assert exact["comparison_eps"] == {"2025-06-30": 0.12}
    assert later["metrics"]["operating_cash_flow"] is not None
    assert later["metric_evidence"]["diluted_eps"]["source_url"] == exact["source_url"]


def test_foreign_issuer_refresh_persists_deduplicated_known_rows_without_blocking_read(monkeypatch, tmp_path):
    database = tmp_path / "observation.sqlite"
    monkeypatch.setattr(foreign, "_cache_path", lambda db: database)
    monkeypatch.setattr(foreign, "_seed", lambda: {})
    monkeypatch.setattr(foreign, "_JOBS", set())
    started = Event()
    finish = Event()
    writes = []
    monkeypatch.setattr(foreign, "_download", lambda url: _nok_document())
    item = foreign._nok_item(NOK_CANDIDATE)

    def fetch(symbol, reference):
        writes.append(symbol)
        started.set()
        assert finish.wait(2)
        return [item]

    monkeypatch.setattr(foreign, "_fetch", fetch)
    as_of = datetime(2026, 11, 1, tzinfo=timezone.utc)
    key = "issuer-quarter-v2:NOK:2026"
    pending = foreign.get_us_foreign_issuer_results("NOK", as_of=as_of)
    try:
        assert pending["status"] == "pending" and started.wait(1)
        assert foreign.get_us_foreign_issuer_results("NOK", as_of=as_of)["status"] == "pending"
        assert writes == ["NOK"]
    finally:
        finish.set()
    deadline = monotonic() + 2
    while not foreign.read_earnings_observations(database, [key]) and monotonic() < deadline:
        sleep(0.01)
    fresh = foreign.get_us_foreign_issuer_results("NOK", as_of=as_of)
    assert fresh["source_quality"] == "fresh" and fresh["items"] == [item]
    assert writes == ["NOK"]
