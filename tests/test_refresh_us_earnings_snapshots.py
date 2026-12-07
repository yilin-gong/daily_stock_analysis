"""Regressions for the public SEC snapshot collector, without provider requests."""

from datetime import datetime, timezone

from scripts.refresh_us_earnings_snapshots import compact_snapshot
from src.services.us_quarterly_earnings import normalize_quarterly_earnings


def _filing(sequence, period_end, accepted_at, *, form="10-Q", items=""):
    accession = f"0000320193-26-{sequence:06d}"
    return {
        "accession": accession, "form": form, "report_date": period_end, "items": items,
        "filed": accepted_at[:10], "accepted_at": accepted_at,
        "url": f"https://www.sec.gov/Archives/edgar/data/320193/{accession.replace('-', '')}/filing.htm",
    }


def _revenue(filing, start, value, *, quarter="Q1"):
    return {"start": start, "end": filing["report_date"], "val": value, "fy": 2026, "fp": quarter,
            "filed": filing["filed"], "form": filing["form"], "accn": filing["accession"]}


def test_compact_snapshot_keeps_original_period_facts_and_announcement_cutoff():
    now = datetime(2026, 5, 6, tzinfo=timezone.utc)
    reported = _filing(1, "2026-03-31", "2026-04-30T20:03:05Z")
    announcement = _filing(2, "2026-05-01", "2026-05-01T20:01:00Z", form="8-K", items="2.02,9.01")
    other_event = _filing(3, "2026-05-02", "2026-05-02T20:01:00Z", form="8-K", items="5.02")
    future = _filing(4, "2026-06-30", "2026-07-30T20:03:05Z")
    revenue = _revenue(reported, "2026-01-01", 120)
    future_revenue = _revenue(future, "2026-04-01", 9999, quarter="Q2")
    source = {
        "symbol": "AAPL", "cik": "0000320193", "source": "sec_edgar", "source_quality": "fresh",
        "source_fetched_at": "2026-05-05T20:00:00.1234Z", "status": "available", "reason": None,
        "filings": [future, other_event, announcement, reported], "archive_limited": True,
        "facts": {"cik": 320193, "entityName": "Apple Inc.", "facts": {"us-gaap": {
            "Revenues": {"units": {"USD": [revenue, future_revenue]}},
            "Assets": {"units": {"USD": [{"val": 300}]}},
        }}},
    }

    snapshot = compact_snapshot(source, now=now)
    assert snapshot is not None
    assert snapshot["source_fetched_at"] == "2026-05-05T20:00:00.123400+00:00"
    assert snapshot["filings"] == [announcement, reported]
    assert snapshot["facts"]["facts"] == {"us-gaap": {"Revenues": {"units": {"USD": [revenue]}}}}
    assert snapshot["archive_limited"] is True
    expected = normalize_quarterly_earnings("AAPL", source, as_of=now)
    result = normalize_quarterly_earnings("AAPL", snapshot, as_of=now)
    assert result == expected
    assert result["quarters"][0]["metrics"]["revenue"] == 120
    before = datetime.fromisoformat("2026-04-30T20:03:04+00:00")
    historical = normalize_quarterly_earnings("AAPL", snapshot, as_of=before)
    assert historical["quarters"] == []
    assert historical["recent_announcements"] == []


def test_compact_snapshot_rejects_mismatched_issuer_and_unobserved_snapshot_time():
    now = datetime(2026, 5, 6, tzinfo=timezone.utc)
    source = {
        "symbol": "AAPL", "cik": "0000320193", "source": "sec_edgar", "source_quality": "fresh",
        "source_fetched_at": "2026-05-05T20:00:00Z", "status": "available", "reason": None,
        "filings": [_filing(1, "2026-03-31", "2026-04-30T20:03:05Z")],
        "facts": {"cik": 666, "facts": {}},
    }
    assert compact_snapshot(source, now=now) is None
    assert compact_snapshot({**source, "source_fetched_at": "2026-05-07T20:00:00Z"}, now=now) is None
    assert compact_snapshot({**source, "source_quality": "stale"}, now=now) is None
