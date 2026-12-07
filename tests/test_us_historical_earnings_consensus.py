from concurrent.futures import Future
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

from lxml import html

from src.services import us_historical_earnings_consensus as consensus

_PAGE = "https://www.marketbeat.com/stocks/NASDAQ/NVDA/earnings/"
_FIRST = datetime(2026, 12, 1, 18, tzinfo=timezone.utc)
_SECOND = datetime(2026, 12, 2, 18, tzinfo=timezone.utc)
_AS_OF = datetime(2026, 12, 1, 22, tzinfo=timezone.utc)
_PERIOD = {
    "fiscal_year": 2027, "fiscal_quarter": 3, "period_end": "2026-10-25", "currency": "USD",
    "filing": {"filed": "2026-11-17", "url": "https://nvidianews.nvidia.com/news/official-release"},
}


def _row(estimate="$109.28B", *, actual="$115.84B", eps_actual="$2.68"):
    return f"""<tr><td>11/17/2026</td><td>Q3 2027</td><td>$2.47</td><td>{eps_actual}</td><td>+$0.21</td><td>$2.70</td>
        <td>{estimate}</td><td>{actual}</td><td><a href='/earnings/reports/2026-11-17-nvidia-stock/'>Details</a></td></tr>"""


def _html(rows, *, canonical=_PAGE):
    columns = "".join(f"<th>{heading}</th>" for heading in consensus._HEADING)
    return html.fromstring(f"""<html><head><link rel='canonical' href='{canonical}'></head><body>
        <h1>NVIDIA (NVDA) Earnings Date, Estimates &amp; Call Transcripts</h1><table>
        <thead><tr>{columns}</tr></thead><tbody>{rows}</tbody></table></body></html>""")


def _parsed(estimate="$109.28B", observed=_FIRST, **options):
    return consensus._marketbeat_rows(_html(_row(estimate, **options)), "NVDA", "NASDAQ", observed)


def test_binds_exact_usd_quarter_and_keeps_reported_eps_distinct_from_gaap():
    rows = _parsed()
    bound = consensus._bind(rows, [_PERIOD])
    eps, revenue = bound
    assert (eps["metric"], eps["actual"], eps["estimate"], eps["basis"]) == ("eps", 2.68, 2.47, "provider_comparable")
    assert (revenue["metric"], revenue["actual"], revenue["estimate"], revenue["basis"]) == ("revenue", 115_840_000_000, 109_280_000_000, "reported")
    assert all(row["period_end"] == "2026-10-25" and row["report_date"] == "2026-11-17" for row in bound)
    assert all(row["source_url"] == _PAGE and row["period_source_url"] == _PERIOD["filing"]["url"] for row in bound)
    assert consensus._bind(rows, [{**_PERIOD, "currency": "EUR"}]) == []
    assert consensus._bind(rows, [_PERIOD, {**_PERIOD, "period_end": "2026-10-24"}]) == []
    assert consensus._bind(rows, [{**_PERIOD, "fiscal_quarter": 4}]) == []


def test_rejects_ambiguous_or_unofficial_report_urls_and_invalid_estimates():
    assert not consensus._marketbeat_rows(_html(_row() + _row("$108.97B")), "NVDA", "NASDAQ", _FIRST)
    assert not consensus._marketbeat_rows(_html(_row(), canonical="https://example.test/"), "NVDA", "NASDAQ", _FIRST)
    bad = _row().replace("/earnings/reports/2026-11-17-nvidia-stock/", "https://example.test/earnings/reports/2026-11-17-nvidia-stock/")
    assert not consensus._marketbeat_rows(_html(bad), "NVDA", "NASDAQ", _FIRST)
    for rows in (_parsed("-"), _parsed("$109.28", actual="-"), _parsed("$109.28B", actual="115.84B")):
        eps_only = consensus._bind(rows, [_PERIOD])
        assert len(eps_only) == 1 and eps_only[0]["metric"] == "eps"


def test_parses_explicit_missing_actual_without_using_other_columns_or_units():
    observations = consensus._bind(_parsed(actual="-", eps_actual="N/A"), [_PERIOD])
    assert [(row["metric"], row["actual"], row["estimate"]) for row in observations] == [
        ("eps", None, 2.47), ("revenue", None, 109_280_000_000)]
    assert all(row["known_by"] == _FIRST.isoformat() and row["currency"] == "USD" for row in observations)
    assert all(row["source_url"] == _PAGE and row["provider_report_url"].endswith("/2026-11-17-nvidia-stock/")
               for row in observations)


def test_observations_keep_earlier_version_for_archived_cutoff(monkeypatch):
    old = _parsed("$108.97B", _FIRST)
    latest = _parsed("$109.28B", _SECOND)
    editions = consensus._retain_editions(old, latest)
    same_value_next_day = deepcopy(latest)
    same_value_next_day[0]["known_by"] = datetime(2026, 12, 3, 18, tzinfo=timezone.utc).isoformat()
    assert consensus._retain_editions(editions, same_value_next_day) == editions
    monkeypatch.setattr(consensus, "_bundled", lambda: {})
    monkeypatch.setattr(consensus, "_cached_rows", lambda *args, **kwargs: (editions, False))
    before = consensus.get_historical_earnings_consensus("NVDA", as_of=_AS_OF, quarters=[_PERIOD])
    after = consensus.get_historical_earnings_consensus("NVDA.US", as_of=_SECOND, quarters=[_PERIOD])
    assert next(row["estimate"] for row in before if row["metric"] == "revenue") == 108_970_000_000
    assert next(row["estimate"] for row in after if row["metric"] == "revenue") == 109_280_000_000
    assert all(row["known_by"] == _FIRST.isoformat() for row in before)
    assert next(row["known_by"] for row in after if row["metric"] == "revenue") == _SECOND.isoformat()
    assert next(row["known_by"] for row in after if row["metric"] == "eps") == _FIRST.isoformat()


def test_standalone_revisions_never_displace_a_pair_or_rewrite_old_cutoffs(monkeypatch):
    initial = _parsed("$108.97B", _FIRST, actual="-")
    completed = _parsed("$109.28B", _SECOND)
    editions = consensus._retain_editions(initial, completed)
    last = _SECOND
    for hour in range(13, 19):
        last = datetime(2026, 12, 5, hour, tzinfo=timezone.utc)
        editions = consensus._retain_editions(editions, _parsed(f"${hour + 110}.0B", last, actual="-"))
    monkeypatch.setattr(consensus, "_bundled", lambda: {})
    monkeypatch.setattr(consensus, "_cached_rows", lambda *args, **kwargs: (editions, False))
    archived, _ = consensus.read_historical_earnings_consensus("NVDA", as_of=_FIRST, quarters=[_PERIOD])
    first = next(row for row in archived if row["metric"] == "revenue")
    assert (first["actual"], first["estimate"], first["known_by"]) == (None, 108_970_000_000, _FIRST.isoformat())

    latest, _ = consensus.read_historical_earnings_consensus("NVDA", as_of=last, quarters=[_PERIOD])
    [estimate] = [row for row in latest if row["metric"] == "revenue" and row["actual"] is None]
    assert (estimate["estimate"], estimate["known_by"]) == (128_000_000_000, last.isoformat())
    pair = next(row for row in consensus.get_historical_earnings_consensus("NVDA", as_of=last, quarters=[_PERIOD])
                if row["metric"] == "revenue")
    assert (pair["actual"], pair["estimate"], pair["known_by"]) == (115_840_000_000, 109_280_000_000, _SECOND.isoformat())


def test_live_yes_archived_no_for_observation_after_request_started(monkeypatch):
    monkeypatch.setattr(consensus, "_bundled", lambda: {})
    actions = []

    def read(*args, refresh, **kwargs):
        actions.append(refresh)
        return _parsed(observed=_SECOND), False

    monkeypatch.setattr(consensus, "_cached_rows", read)
    assert not consensus.get_historical_earnings_consensus("NVDA", as_of=_AS_OF, quarters=[_PERIOD])
    assert consensus.get_historical_earnings_consensus("NVDA", as_of=_AS_OF, quarters=[_PERIOD], live=True)
    assert actions == [False, True]


def test_pending_requires_an_active_job_and_a_verified_usd_period(tmp_path, monkeypatch):
    manager = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'dsa.sqlite3'}")
    task = Future()
    assert task.set_running_or_notify_cancel()
    calls = []
    cache = None
    monkeypatch.setattr(consensus, "_bundled", lambda: {})
    monkeypatch.setattr(consensus, "_read_cache", lambda *_: cache)
    monkeypatch.setattr(consensus, "_JOBS", {})
    monkeypatch.setattr(consensus, "_POOL", SimpleNamespace(submit=lambda *args: calls.append(args) or task))

    def read(quarters=None, *, live=True):
        return consensus.read_historical_earnings_consensus(
            "NVDA", as_of=_AS_OF, quarters=quarters or [_PERIOD], db_manager=manager, live=live)

    assert read(live=False) == ([], set())
    assert read([{**_PERIOD, "currency": "EUR"}]) == ([], set())
    assert not calls
    assert read() == ([], {_PERIOD["period_end"]})
    assert len(calls) == 1
    failure = consensus._Observation(reason="no_verified_pairs")
    task.set_result(failure)
    cache = SimpleNamespace(observation=failure, expires=consensus.time() + 60)
    assert read() == ([], set())
    assert read() == ([], set())
    assert len(calls) == 1
