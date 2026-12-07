import json
from datetime import date, datetime, timezone
from io import BytesIO
from subprocess import CalledProcessError

import pytest

from src.services import us_public_call_materials as calls


def instant(text):
    return datetime.fromisoformat(text)


NOW = instant("2026-12-04T21:00:00+00:00")
MS_URL = "https://www.microsoft.com/en-us/investor/events/fy-2027/earnings-fy-2027-q1"
MS_TITLE = "Microsoft Fiscal Year 2027 First Quarter Earnings Conference Call"
GOOGLE_FEED = "https://abc.xyz/feed/Event.svc/GetEventList"
GOOGLE_URL = "https://abc.xyz/investor/events/event-details/2026/2026-Q3-Earnings-Call-fixture/default.aspx"
NVDA_EVENTS = "https://investor.nvidia.com/feed/Event.svc/GetEventList"
NVDA_REPORTS = "https://investor.nvidia.com/feed/FinancialReport.svc/GetFinancialReportList"
NVDA_PDF = "https://s201.q4cdn.com/141608511/files/content_files/NVDA-fixture.pdf"
ARM_QUARTERS = "https://investors.arm.com/financials/quarterly-annual-results"
ARM_PDF_PATH = "/static-files/00000000-1111-2222-3333-444444444444"
ARM_PDF = f"https://investors.arm.com{ARM_PDF_PATH}"
BODY = [
    "Investor Relations: This transcript covers the quarterly earnings call.",
    "Chief Executive Officer: Sales increased in the example segment.",
    "Chief Financial Officer: We expect the example segment to be stable.",
    "Chief Financial Officer: These are fictional numbers for an offline test.",
    "Analyst: This paragraph is included to test speaker-turn preservation.",
    "Chief Financial Officer: No data in this test represents an issuer.",
    *["Fictional supporting detail for investor-relations parsing."] * 8,
    "Operator: Your first question comes from the next analyst.",
    "Analyst: Could you describe the main investment driver?",
    "Management: We discussed the example segment in our opening remarks.",
]


class _Response:
    def __init__(self, content, content_type, status=200, size=None):
        self.content = content
        self.headers = {"Content-Type": content_type}
        if size is not None:
            self.headers["Content-Length"] = str(size)
        self.status_code = status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size):
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i:i + chunk_size]


def _routes(routes):
    requested = []

    def get(url, **options):
        requested.append((url, options))
        assert options["stream"] and not options["allow_redirects"]
        assert options["timeout"] == (2.5, 4)
        response = routes[url]
        if isinstance(response, dict):
            return _Response(json.dumps(response).encode(), "application/json")
        if isinstance(response, str):
            return _Response(response.encode(), "text/html; charset=utf-8")
        return response

    return get, requested


def _paragraphs(blocks):
    return "".join(f"<p>{x}</p>" for x in blocks)


def _ms_page(blocks=BODY):
    return (
        f"<html><h1>{MS_TITLE}</h1><div class='cmp-text'><p><em>Wednesday, October 28, 2026</em></p></div>"
        '<cascade-browse-events-blade eventsdata=\''
        + json.dumps({"Events": [{"EventName": MS_TITLE, "DateTime": {"UTC": "2026-10-28T21:30:00"}}]})
        + "'></cascade-browse-events-blade><div class='cmp-text'>"
        + _paragraphs(["Wednesday October 28, 2026", *blocks]) + "</div></html>"
    )


def _event(title, day, link):
    return {
        "Title": title, "StartDate": day + " 14:00:00", "EndDate": day + " 15:00:00",
        "TimeZone": "PT", "LinkToDetailPage": link,
    }


def _alphabet_event():
    return _event("2026 Q3 Earnings Call", "10/28/2026", GOOGLE_URL)


def _alphabet_page(title="2026 Q3 Earnings Call", date_text="October 28, 2026 2:00 PM PT"):
    return (
        f'<html><span id="_ctrl_spanEventDetailsTitle">{title}</span>'
        f'<span id="_ctrl_spanDateTime">{date_text}</span><div class="evergreen-event-body">'
        + _paragraphs(BODY) + "</div></html>"
    )


def _nvda_routes():
    return {
        NVDA_EVENTS: {"GetEventListResult": [
            _event("NVIDIA 3rd Quarter FY27 Financial Results", "11/17/2026",
                   "/events-and-presentations/events-and-presentations/event-details/2026/NVIDIA-q3/default.aspx"),
        ]},
        NVDA_REPORTS: {"GetFinancialReportListResult": [
            {"ReportYear": 2027, "ReportSubType": "Third Quarter", "Documents": [
                {"DocumentCategory": "cfo", "DocumentTitle": "CFO Commentary", "DocumentPath": NVDA_PDF.replace("fixture", "cfo")},
                {"DocumentCategory": "transcript", "DocumentTitle": "Transcript", "DocumentPath": NVDA_PDF},
            ]},
        ]},
        NVDA_PDF: _Response(b"%PDF-1.4\nfixture", "application/pdf"),
    }


def _arm_page(transcript_url=ARM_PDF_PATH, linked_title="Conference Call Transcript"):
    return f"""
    <html><p>On November 4, 2026, at 14:00 PT (17:00 ET) there will be a webcast with management.</p>
    <div class='lfg-acc--item-wrapper'><div class='lfg-acc--item-title'>FYE27</div>
    <div><div><h3>Q2</h3><div class='qrGridContent'>
      <div class='subgroup-date'>04 Nov 2026</div><a href='{transcript_url}'>{linked_title}</a>
      <a href='https://webcast.example/'>Conference Call Webcast</a>
    </div></div><div><h3>Q1</h3><div class='qrGridContent'><div class='subgroup-date'>29 Jul 2026</div>
      <a href='https://webcast.example/'>Conference Call Webcast</a>
    </div></div></div></div></html>
    """


def test_arm_pdf_and_publisher_meeting_clock_are_distinct_from_publication(monkeypatch):
    cover = "Arm Holdings Plc  (ARM )\nQ2 2027 Earnings Call\n04 -Nov -2026\n"
    blocks = ["MANAGEMENT DISCUSSION SECTION", *BODY[:-3], "QUESTION AND AN SWER SECTION", *BODY[-2:]]
    created = instant("2026-11-05T16:02:34+00:00")
    monkeypatch.setattr(calls, "_pdf_pages", lambda data: ([cover, "\n".join(blocks)], created))
    get, requested = _routes({ARM_QUARTERS: _arm_page(), ARM_PDF: _Response(b"%PDF-1.4\nfixture", "application/pdf")})
    material = calls.get_us_public_call_material("ARM.US", None, as_of=NOW, fiscal_year=2027, fiscal_quarter=2, request_get=get)

    assert material and material.call_date == date(2026, 11, 4)
    assert material.call_at == instant("2026-11-04T22:00:00+00:00")
    assert material.content_kind == "transcript" and material.source_url == ARM_PDF
    assert material.call_date_source_url == ARM_QUARTERS and material.published_at is None
    assert material.prepared_text and "QUESTION AND ANSWER" not in material.prepared_text
    assert [url for url, _ in requested] == [ARM_QUARTERS, ARM_PDF]
    early = instant("2026-11-05T15:00:00+00:00")
    assert calls.get_us_public_call_material("ARM", None, as_of=early, fiscal_year=2027, fiscal_quarter=2, request_get=get) is None

    monkeypatch.setattr(calls, "_pdf_pages", lambda data: ([cover.replace("2027", "2026"), "\n".join(blocks)], created))
    assert calls.get_us_public_call_material("ARM", None, as_of=NOW, fiscal_year=2027, fiscal_quarter=2, request_get=get) is None


@pytest.mark.parametrize("query, page", [
    (1, _arm_page()),
    (2, _arm_page(transcript_url=f"https://unrelated.example{ARM_PDF_PATH}")),
    (2, _arm_page(linked_title="Shareholder Letter")),
])
def test_arm_rejects_audio_only_earnings_release_and_cross_origin_url(query, page):
    get, requested = _routes({ARM_QUARTERS: page})
    assert calls.get_us_public_call_material("ARM", None, as_of=NOW, fiscal_year=2027, fiscal_quarter=query, request_get=get) is None
    assert [url for url, _ in requested] == [ARM_QUARTERS]


def test_microsoft_matches_fiscal_rollover_and_preserves_speaker_turns():
    get, requested = _routes({MS_URL: _ms_page()})
    material = calls.get_us_public_call_material("msft.US", date(2026, 10, 28), as_of=NOW, request_get=get)

    assert material and (material.symbol, material.fiscal_year, material.fiscal_quarter) == ("MSFT", 2027, 1)
    assert material.call_at == instant("2026-10-28T21:30:00+00:00")
    assert material.source_url == MS_URL and material.source == "issuer_ir"
    assert material.published_at is None and material.content_kind == "transcript"
    assert "Analyst: Could you describe" in material.text
    assert material.prepared_text and "Analyst: Could you describe" not in material.prepared_text
    assert [url for url, _ in requested] == [MS_URL]


def test_microsoft_refuses_adjacent_or_same_day_and_prepared_only_records():
    get, _ = _routes({MS_URL: _ms_page()})
    assert calls.get_us_public_call_material("MSFT", date(2026, 10, 29), as_of=NOW, request_get=get) is None
    assert calls.get_us_public_call_material(
        "MSFT", date(2026, 10, 28), as_of=instant("2026-10-28T23:59:00+00:00"), request_get=get,
    ) is None

    before_qa = BODY[:-3] + ["Operator: The question-and-answer session will start after our prepared comments."]
    get, _ = _routes({MS_URL: _ms_page(before_qa)})
    assert calls.get_us_public_call_material("MSFT", date(2026, 10, 28), as_of=NOW, request_get=get) is None


def test_alphabet_validates_official_event_and_independent_document_identity():
    for symbol in ("GOOGL", "GOOG"):
        get, requested = _routes({
            GOOGLE_FEED: {"GetEventListResult": [_alphabet_event()]}, GOOGLE_URL: _alphabet_page(),
        })
        material = calls.get_us_public_call_material(
            symbol, None, as_of=NOW, fiscal_year=2026, fiscal_quarter=3, request_get=get,
        )
        assert material and material.call_date == date(2026, 10, 28) and material.symbol == symbol
        assert material.call_at == instant("2026-10-28T21:00:00+00:00")
        assert material.source_url == GOOGLE_URL
        assert requested[0][1]["params"]["year"] == 2026

    for incorrect_page in (_alphabet_page(title="2026 Q2 Earnings Call"), _alphabet_page(date_text="October 29, 2026")):
        get, _ = _routes({GOOGLE_FEED: {"GetEventListResult": [_alphabet_event()]}, GOOGLE_URL: incorrect_page})
        assert calls.get_us_public_call_material("GOOGL", date(2026, 10, 28), as_of=NOW, request_get=get) is None


def test_alphabet_refuses_external_event_links_and_future_schedule():
    row = _alphabet_event()
    row["LinkToDetailPage"] = GOOGLE_URL.replace("abc.xyz", "elsewhere.example")
    get, requested = _routes({GOOGLE_FEED: {"GetEventListResult": [row]}})
    assert calls.get_us_public_call_material("GOOGL", date(2026, 10, 28), as_of=NOW, request_get=get) is None
    assert [url for url, _ in requested] == [GOOGLE_FEED]

    get, requested = _routes({GOOGLE_FEED: {"GetEventListResult": [_alphabet_event()]}})
    assert calls.get_us_public_call_material(
        "GOOGL", date(2026, 10, 28), as_of=instant("2026-10-28T21:01:00+00:00"), request_get=get,
    ) is None
    assert [url for url, _ in requested] == [GOOGLE_FEED]


@pytest.mark.parametrize("cover", [
    "NVIDIA Corp.  (NVDA )\nQ3 2027 Earnings Call\n17-Nov -2026\n",
    "Q3 2027 Earnings Call\nFINAL TRANSCRIPT 2026-11-17\nNVIDIA Corp (NVDA US Equity)\n",
])
def test_nvidia_crosschecks_fiscal_quarter_date_and_pdf_before_returning(cover, monkeypatch):
    get, requested = _routes(_nvda_routes())
    created = instant("2026-11-18T13:21:36+00:00")
    blocks = [*BODY[:-3], "Questions And Answers", *BODY[-2:]] if "FINAL TRANSCRIPT" in cover else BODY
    monkeypatch.setattr(calls, "_pdf_pages", lambda data: ([cover, "\n".join(blocks)], created))
    material = calls.get_us_public_call_material("NVDA", date(2026, 11, 17), as_of=NOW, request_get=get)

    assert material and material.fiscal_year == 2027 and material.fiscal_quarter == 3
    assert material.call_at == instant("2026-11-17T22:00:00+00:00")
    assert material.published_at is None and material.source_url == NVDA_PDF
    assert material.prepared_text and "Analyst: Could you describe" not in material.prepared_text
    assert [url for url, _ in requested] == [NVDA_EVENTS, NVDA_REPORTS, NVDA_PDF]
    assert calls.get_us_public_call_material(
        "NVDA", date(2026, 11, 17), as_of=instant("2026-11-18T12:00:00+00:00"), request_get=get,
    ) is None

    monkeypatch.setattr(calls, "_pdf_pages", lambda data: ([cover.replace("2027", "2026"), "\n".join(BODY)], created))
    assert calls.get_us_public_call_material("NVDA", date(2026, 11, 17), as_of=NOW, request_get=get) is None


def test_nvidia_refuses_ambiguous_cdn_tenant_and_oversized_document():
    routes = _nvda_routes()
    routes[NVDA_REPORTS]["GetFinancialReportListResult"][0]["Documents"][1]["DocumentPath"] = NVDA_PDF.replace("141608511", "123456789")
    get, requested = _routes(routes)
    assert calls.get_us_public_call_material("NVDA", date(2026, 11, 17), as_of=NOW, request_get=get) is None
    assert [url for url, _ in requested] == [NVDA_EVENTS, NVDA_REPORTS]

    routes = _nvda_routes()
    routes[NVDA_PDF] = _Response(b"", "application/pdf", size=calls._MAX_PDF_BYTES + 1)
    get, _ = _routes(routes)
    assert calls.get_us_public_call_material("NVDA", date(2026, 11, 17), as_of=NOW, request_get=get) is None


def test_pdf_isolated_process_handles_document_identity_and_rejects_invalid_or_excessive_pages():
    pypdf = pytest.importorskip("pypdf")

    def pdf(pages):
        writer = pypdf.PdfWriter()
        writer.add_metadata({"/CreationDate": "D:20261118132136Z"})
        for _ in range(pages):
            writer.add_blank_page(320, 240)
        output = BytesIO()
        writer.write(output)
        return output.getvalue()

    assert calls._pdf_pages(pdf(2)) == (["", ""], datetime(2026, 11, 18, 13, 21, 36, tzinfo=timezone.utc))
    with pytest.raises(CalledProcessError):
        calls._pdf_pages(pdf(calls._MAX_PDF_PAGES + 1))
    with pytest.raises(CalledProcessError):
        calls._pdf_pages(b"%PDF-1.4\ncorrupt")
    assert calls._pdf_pages(b"<!DOCTYPE html>") == ([], None)


def test_unsupported_tickers_and_invalid_period_or_future_day_do_not_fetch():
    get, requested = _routes({})
    assert calls.get_us_public_call_material("AMZN", date(2026, 10, 27), as_of=NOW, request_get=get) is None
    assert calls.get_us_public_call_material("NVDA", date(2027, 1, 1), as_of=NOW, request_get=get) is None
    assert calls.get_us_public_call_material("GOOG", None, as_of=NOW, fiscal_year=2026, request_get=get) is None
    assert calls.get_us_public_call_material("MSFT", date(2026, 10, 28), as_of=datetime(2026, 12, 4), request_get=get) is None
    assert not requested
