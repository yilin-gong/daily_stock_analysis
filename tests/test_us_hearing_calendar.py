"""Issuer hearings require a dated official notice and explicit named evidence."""

from datetime import date, datetime
from threading import Event
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from src.services import us_hearing_calendar as hearings


ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 5, 10, tzinfo=ET)
END = date(2026, 12, 20)
HOUSE_URL = f"{hearings._HOUSE_EVENT}?EventID=119632"
HOUSE_PAGE = b"""<div id="previewPanel">
  <h1>Hearing: Foreign CI Threats to Advanced U.S. Technology Companies (CLOSED)
    <small><blockquote><p>Permanent Select Committee on Intelligence</p></blockquote></small></h1>
  <div class="meeting-date"><p class="meetingTime">Thursday, December 10, 2026 (2:00 PM)</p>
    <strong class="status-alert">Meeting was rescheduled to the time and date listed above.</strong></div>
  <div class="witnessPanel"><p><strong>Mr. Jensen Huang</strong><br>
    <small>Corporation President, Chief Executive Officer and Board Director, NVIDIA</small></p>
    <p><strong>Policy witness</strong><small>Independent analyst who studies Apple and Nvidia</small></p>
    <p><strong>Prior executive</strong><small>Former CEO, Apple Inc.</small></p></div></div>"""

SENATE_INDEX = next(iter(hearings._SENATE))
SENATE_LINK = SENATE_INDEX + "/protecting-americas-ai-advantage-oversight-of-us-export-controls"


def test_updated_house_record_matches_explicit_witness_and_uses_exact_time():
    notice = hearings._house_notice(HOUSE_PAGE, HOUSE_URL)
    matches = hearings._match(notice, hearings._companies(["NVDA.US", "AAPL", "MSFT"], None), stale=False)
    assert [row.symbol for row in matches] == ["NVDA"]
    [event] = matches
    assert event.status == "scheduled" and event.closed
    assert event.report_date == date(2026, 12, 10)
    assert event.scheduled_at == datetime(2026, 12, 10, 14, tzinfo=ET)
    assert event.source == "us_house" and event.source_url == HOUSE_URL
    assert event.witness == "Mr. Jensen Huang" and "foreign counterintelligence" in event.summary
    assert "未披露" in event.summary_zh


def test_cancelled_or_tentative_house_details_cannot_produce_an_event():
    cancelled = HOUSE_PAGE.replace(b"Meeting was rescheduled to the time and date listed above.", b"This meeting was cancelled.")
    assert hearings._house_notice(cancelled, HOUSE_URL) is None
    undated = HOUSE_PAGE.replace(b"Thursday, December 10, 2026 (2:00 PM)", b"Date TBD")
    assert hearings._house_notice(undated, HOUSE_URL) is None
    escaped = b"""<span id="MainContent_LabelCalendar">Calendar</span>
        <a href="https://other.gov/Committee/Calendar/ByEvent.aspx?EventID=1">unsafe</a>
        <a href="ByEvent.aspx?EventID=119632">committee</a>"""
    assert hearings._house_refs(escaped) == [HOUSE_URL]


def test_exact_company_affiliation_can_match_other_issuers_without_title_inference():
    notice = hearings._house_notice(
        HOUSE_PAGE.replace(b"Corporation President, Chief Executive Officer and Board Director, NVIDIA", b"Chief Compliance Officer, ACME Dynamics, Inc.")
        .replace(b"Mr. Jensen Huang", b"Executive Witness"), HOUSE_URL,
    )
    [event] = hearings._match(notice, hearings._companies(["ACME", "NVDA", "MSFT"], {"ACME": "Acme Dynamics Inc"}), stale=False)
    assert event.symbol == "ACME" and event.witness == "Executive Witness"
    assert "NVIDIA" not in event.summary


def _intel_item(title, public_date, text, suffix):
    return f"""<item><title>{title}</title><pubDate>{public_date}</pubDate>
      <link>https://intelligence.house.gov/{suffix}/</link>
      <content:encoded><![CDATA[<p>{text}</p>]]></content:encoded></item>"""


def _feed(*items):
    return ('<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>' + ''.join(items) + '</channel></rss>').encode()


def test_invitation_remains_requested_and_newer_official_confirmation_supersedes_it():
    original = _intel_item(
        "Crawford Requests NVIDIA’s Jensen Huang Appear for Classified Hearing Before House Intel Committee",
        "Wed, 02 Dec 2026 22:18:00 +0000", "The chairman requests he testify on December 9, 2026. "
        '<a href="https://intelligence.house.gov/wp-content/uploads/2026/12/invitation.pdf">Read the full letter</a>',
        "2026/12/02/invitation",
    )
    current = _intel_item(
        "NVIDIA’s Jensen Huang Set to Appear for Classified Hearing Before House Intel Committee on December 10",
        "Fri, 04 Dec 2026 22:11:29 +0000", "The chairman announced that Jensen Huang is set to testify on December 10.",
        "2026/12/04/confirmation",
    )
    invitation, withdrawn = hearings._intel_notice(_feed(original), NOW)
    assert not withdrawn and invitation.status == "requested"
    assert invitation.day == "2026-12-09" and invitation.link.endswith("invitation.pdf")
    confirmation, withdrawn = hearings._intel_notice(_feed(original, current), NOW)
    assert not withdrawn and confirmation.status == "scheduled"
    assert confirmation.day == "2026-12-10" and confirmation.scheduled_at is None
    cancelled = _intel_item(
        "Jensen Huang Classified Hearing Before House Intel Committee cancelled", "Sat, 05 Dec 2026 14:00:00 +0000",
        "The appearance is cancelled.", "2026/12/05/cancelled",
    )
    assert hearings._intel_notice(_feed(original, current, cancelled), NOW) == (None, True)


def test_senate_uses_official_witness_affiliation_and_preserves_recent_event():
    index = f'<tr><td><a href="{SENATE_LINK}">Export controls</a></td><td><time datetime="2026-12-03T10:00"></time></td></tr>'.encode()
    [ref] = hearings._senate_refs(index, SENATE_INDEX, date(2026, 11, 29), END)
    notice = hearings._senate_notice(b"""<main id='hearingcontent'>
      <h1>Protecting the AI Industry: Oversight of U.S. Export Controls</h1>
      <p class='hearing-meta'>Date: Thursday, December 3, 2026 Time: 10:00 AM</p>
      <ol><li class='vcard'><span class='fn'>Mr. Jensen Huang</span><div class='org'>NVIDIA</div>
        <a href='/imo/media/doc/testimony.pdf'>Download testimony</a></li></ol></main>""", *ref)
    [event] = hearings._match(notice, hearings._companies(["NVDA"], None), stale=False)
    assert event.source == "us_senate" and event.scheduled_at == datetime(2026, 12, 3, 10, tzinfo=ET)
    assert "published his written testimony" in event.summary


def test_background_snapshot_is_shared_by_symbol_and_cache_only_never_fetches(tmp_path, monkeypatch):
    config = SimpleNamespace(database_path=str(tmp_path / "isolated.db"))
    started, release = Event(), Event()
    calls = []

    def official_scan(today, now):
        calls.append((today, now))
        started.set()
        assert release.wait(2)
        return [hearings._house_notice(HOUSE_PAGE, HOUSE_URL)], "ready"

    monkeypatch.setattr(hearings, "_scan", official_scan)
    initial = hearings.get_us_hearing_calendar(["NVDA"], config=config, now=NOW, end=END, cache_only=True)
    assert not initial.events and not initial.refresh_pending and list(tmp_path.iterdir()) == []
    try:
        request = hearings.get_us_hearing_calendar(["NVDA"], config=config, now=NOW, end=END)
        assert request.refresh_pending and not request.events and started.wait(1)
    finally:
        release.set()
    with hearings._LOCK:
        jobs = list(hearings._JOBS.values())
    for job in jobs:
        job.result(timeout=3)
    monkeypatch.setattr(hearings, "_JOBS", {})
    saved = hearings.get_us_hearing_calendar(["NVDA", "MSFT"], config=config, now=NOW, end=END)
    assert saved.status == "ready" and not saved.refresh_pending
    assert [event.symbol for event in saved.events] == ["NVDA"]
    assert len(calls) == 1
    assert not hearings.get_us_hearing_calendar(["MSFT"], config=config, now=NOW, end=END).events


def test_full_scan_uses_revised_official_notice_instead_of_old_calendar_date(monkeypatch):
    old = HOUSE_PAGE.replace(b"Thursday, December 10, 2026 (2:00 PM)", b"Wednesday, December 9, 2026 (10:00 AM)")
    revised = _intel_item(
        "NVIDIA’s Jensen Huang Set to Appear for Classified Hearing Before House Intel Committee on December 10",
        "Fri, 04 Dec 2026 22:11:29 +0000", "The chair said Jensen Huang is set to testify on December 10.",
        "2026/12/04/confirmation",
    )

    def public_fixture(url):
        if url == HOUSE_URL:
            return old
        if url.startswith(hearings._HOUSE_WEEK):
            return b'<span id="MainContent_LabelCalendar">Week</span><a href="ByEvent.aspx?EventID=119632">Hearing</a>'
        if url == hearings._INTEL_FEED:
            return _feed(revised)
        return b'<time datetime="2026-01-01T12:00"></time>'

    monkeypatch.setattr(hearings, "_fetch", public_fixture)
    [notice], status = hearings._scan(NOW.date(), NOW)
    assert status == "ready" and notice.day == "2026-12-10" and notice.scheduled_at is None
    assert notice.link.startswith("https://intelligence.house.gov/")
