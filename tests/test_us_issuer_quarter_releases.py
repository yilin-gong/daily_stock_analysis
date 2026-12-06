from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from lxml import html

from src.services import us_issuer_quarter_releases as releases


def test_nvidia_uses_gaap_quarter_even_with_adjusted_values_and_ytd_columns():
    link = releases._Link(2027, 3, "https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-third-quarter-fiscal-2027")
    document = html.fromstring("""
        <html><h1>NVIDIA Announces Financial Results for Third Quarter Fiscal 2027</h1>
        <div class="article-date">November 17, 2026</div><div class="article-body">
        <p>NVIDIA (NASDAQ: NVDA) today reported results for the third quarter ended October 25, 2026.</p>
        <table><tr><td>Non-GAAP</td></tr><tr><td>($ in billions, except earnings per share)</td><td>Q3 FY27</td><td>Q3 FY26</td></tr>
        <tr><td>Diluted earnings per share</td><td>$9.00</td><td>$7.00</td></tr></table>
        <table><tr><td>GAAP</td></tr><tr><td>($ in billions, except earnings per share)</td><td>Q3 FY27</td><td>Q3 FY26</td></tr>
        <tr><td>Revenue</td><td>$115.8</td><td>$57</td></tr><tr><td>Diluted earnings per share*</td><td>$2.70</td><td>$1.30</td></tr></table>
        <table><tr><td>NVIDIA CORPORATION</td></tr><tr><td>CONDENSED CONSOLIDATED STATEMENTS OF INCOME</td></tr>
        <tr><td>(In millions, except per share data)</td></tr><tr><td>Three Months Ended</td><td>Nine Months Ended</td></tr>
        <tr><td>October 25,</td><td>October 26,</td><td>October 25,</td><td>October 26,</td></tr>
        <tr><td>2026</td><td>2025</td><td>2026</td><td>2025</td></tr>
        <tr><td>Revenue</td><td>$</td><td>115,844</td><td>$</td><td>57,006</td><td>$</td><td>293,681</td><td>$</td><td>147,811</td></tr>
        <tr><td>Net income per share:</td></tr><tr><td>Diluted</td><td>2.70</td><td>1.30</td><td>7.55</td><td>3.14</td></tr>
        <tr><td>Weighted average shares</td></tr><tr><td>Diluted</td><td>24186</td><td>24483</td><td>24287</td><td>24542</td></tr></table>
        </div></html>
    """)
    end, published, metrics, comparison = releases._nvda(document, link)
    assert (end.isoformat(), published.isoformat()) == ("2026-10-25", "2026-11-17")
    assert metrics == {"revenue": 115_844_000_000, "diluted_eps": 2.70}
    assert comparison == {"2025-10-26": 1.30}
    assert releases._nvda(document, releases._Link(2027, 2, link.url)) is None


def test_apple_uses_quarter_eps_and_does_not_derive_adjusted_or_annual_comparator():
    url = "https://www.apple.com/newsroom/2025/10/apple-reports-fourth-quarter-results/"
    template = """<html><h1>Apple reports fourth quarter results</h1><div class="category-eyebrow__date">October 30, 2025</div>
        <div class="pagebody-copy">Apple announced results for fiscal 2025 fourth quarter ended September 27, 2025.
        The Company posted quarterly revenue of $102.5 billion. {numbers}</div></html>"""
    for numbers in (
        "Diluted earnings per share was $1.85, up 13 percent year over year on an adjusted basis. 1",
        "Quarterly diluted earnings per share was $1.85. Excluding a charge, diluted earnings per share was $9.99. Annual diluted earnings per share was $11.00.",
        "Annual diluted earnings per share was $11.00. Quarterly diluted earnings per share was $1.85.",
        "Quarterly earnings per diluted share of $1.85, up 11 percent year over year.",
    ):
        document = html.fromstring(template.format(numbers=numbers))
        end, published, metrics, comparison = releases._apple(document, releases._Link(2025, 4, url))
        assert (end.isoformat(), published.isoformat()) == ("2025-09-27", "2025-10-30")
        assert metrics == {"revenue": 102_500_000_000, "diluted_eps": 1.85}
        assert comparison == {}
    bad = html.fromstring(template.format(numbers="Adjusted diluted earnings per share was $9.99."))
    assert releases._apple(bad, releases._Link(2025, 4, url))[2] == {"revenue": 102_500_000_000}


def test_bundled_evidence_cuts_off_unconfirmed_publication_day_and_recovers_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(releases, "_collect", lambda *_: releases._Observation(reason="issuer_release_unavailable"))
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'analysis.db'}")
    before = datetime(2026, 11, 17, 21, 20, 50, tzinfo=timezone.utc)
    after = datetime(2026, 11, 18, 5, 0, tzinfo=timezone.utc)
    old = releases.get_issuer_quarter_releases("NVDA", as_of=before, db_manager=db)
    current = releases.get_issuer_quarter_releases("NVDA.US", as_of=after, db_manager=db)
    assert (old["items"][0]["fiscal_year"], old["items"][0]["fiscal_quarter"]) == (2027, 2)
    assert current["source_quality"] == "stale" and current["source_fetched_at"]
    assert current["items"][0]["period_start"] == "2026-07-27"
    assert current["items"][0]["period_end"] == "2026-10-25"
    assert current["items"][0]["published_at"] is None
    assert current["items"][0]["published_date"] == "2026-11-17"
    assert current["items"][0]["metrics"]["diluted_eps"] == 2.70
    apple = releases.get_issuer_quarter_releases("AAPL", as_of=after, db_manager=db)
    assert len(current["items"]) == len(apple["items"]) == 12
    assert current["items"][-1]["period_end"] == "2024-01-28"
    assert current["items"][-1]["metrics"]["diluted_eps"] == 4.93
    assert [(q["fiscal_year"], q["metrics"]["diluted_eps"]) for q in apple["items"] if q["fiscal_quarter"] == 4] == [(2026, 2.10), (2025, 1.85), (2024, .97)]
    old_apple = releases.get_issuer_quarter_releases("AAPL", as_of=datetime(2024, 11, 10, tzinfo=timezone.utc), db_manager=db)
    assert old_apple["items"][0]["metrics"]["diluted_eps"] == 0.97
    assert next(q["metrics"]["diluted_eps"] for q in old_apple["items"] if q["fiscal_year"] == 2023 and q["fiscal_quarter"] == 4) == 1.46
    assert all(q["accounting_basis"] == "us_gaap" for q in current["items"] + apple["items"])


def test_live_partial_archive_can_reuse_official_older_rows_in_same_window():
    as_of = datetime(2026, 12, 4, tzinfo=timezone.utc)
    archive = releases._bundled_releases()["NVDA"]
    sample = archive.data["items"][:5]
    limited = releases._Observation({"items": sample}, observed_at=as_of.timestamp())
    combined = releases._with_archived_rows("NVDA", limited, archive, as_of)
    rows = releases._visible("NVDA", combined, as_of)
    assert rows[:5] == sample
    assert len(rows) == 12 and [r["period_end"] for r in rows[-2:]] == ["2024-04-28", "2024-01-28"]


@pytest.mark.parametrize("symbol, accepted, quarter, end, accession, url, metrics, prior_end, prior_eps", [
    ("NVDA", "2026-11-17T21:20:51+00:00", (2027, 3), "2026-10-25", "0001045810-26-000088",
     "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000088/q3fy27pr.htm",
     {"revenue": 115_844_000_000, "net_income": 65_287_000_000, "diluted_eps": 2.70}, "2025-10-26", 1.30),
    ("AAPL", "2026-11-02T21:30:23+00:00", (2026, 4), "2026-09-26", "0000320193-26-000024",
     "https://www.sec.gov/Archives/edgar/data/320193/000032019326000024/a8-kex991q4202609262026.htm",
     {"revenue": 114_477_000_000, "net_income": 30_711_000_000, "diluted_eps": 2.10}, "2025-09-27", 1.85),
])
def test_exact_original_exhibit_is_available_on_sec_acceptance_without_advancing_issuer_publication(
    tmp_path, monkeypatch, symbol, accepted, quarter, end, accession, url, metrics, prior_end, prior_eps,
):
    monkeypatch.setattr(releases, "_collect", lambda *_: releases._Observation(reason="issuer_release_unavailable"))
    db = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'analysis.db'}")
    timestamp = datetime.fromisoformat(accepted)

    def selected(cutoff):
        result = releases.get_issuer_quarter_releases(symbol, as_of=cutoff, db_manager=db)
        return [row for row in result["items"] if (row["fiscal_year"], row["fiscal_quarter"]) == quarter]

    assert selected(timestamp - timedelta(seconds=1)) == []
    [exhibit] = selected(timestamp)
    assert exhibit["source_url"] == url and exhibit["source_kind"] == "sec_filing"
    assert exhibit["form"] == "8-K" and exhibit["accession"] == accession
    assert exhibit["period_end"] == end and exhibit["published_at"] is None
    assert exhibit["accepted_at"] == exhibit["known_by"] == accepted
    assert exhibit["metrics"] == metrics and exhibit["comparison_eps"] == {prior_end: prior_eps}

    [release] = selected(timestamp + timedelta(days=1))
    assert release["published_at"] is None and datetime.fromisoformat(release["known_by"]) > timestamp
    assert release["source_url"] != url


def test_directory_paths_bind_year_quarter_and_official_issuer():
    valid = "https://www.apple.com/newsroom/2026/11/apple-reports-fourth-quarter-results/"
    assert releases._url(valid, "AAPL", 4, 2026) == valid
    assert releases._url(valid, "AAPL", 3, 2026) is None
    assert releases._url(valid.replace("www.apple.com", "www.apple.com.example.test"), "AAPL", 4, 2026) is None
    assert releases._url(valid, "NVDA", 4, 2026) is None
