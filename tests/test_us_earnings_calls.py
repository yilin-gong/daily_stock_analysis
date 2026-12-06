from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from lxml import etree

from src.services import us_earnings_calls as calls


NY = ZoneInfo("America/New_York")
DAY = date(2026, 11, 2)
PERIOD = date(2026, 9, 26)
CALL_AT = datetime(2026, 11, 2, 17, tzinfo=NY)
NOW = datetime(2026, 12, 4, 17, tzinfo=NY)
SOURCE = "https://finance.yahoo.com/quote/AAPL/earnings/AAPL-Q4-2026-earnings_call-123.html"


def sample(*, published=None, turns=None, kind="full_transcript"):
    return calls._Material(DAY, CALL_AT, published, SOURCE, "Yahoo Finance / Quartr", kind,
        turns or (
            calls._Turn("Jane Doe", "CFO", "Services revenue was $12.7 billion, up 10% year over year."),
            calls._Turn("Jane Doe", "CFO", "We expect our December quarter total company revenue to grow between 7% and 10% year-over-year."),
            calls._Turn("Operator", "", "Our first question comes from the line of Alex Analyst."),
            calls._Turn("Alex Analyst", "Analyst", "Will the company expect to exceed twenty percent year over year in the next quarter?"),
            calls._Turn("Jane Doe", "CFO", "Orders increased 12% in September as customers expanded the use of our hardware to manage peaks."),
        ), SOURCE)


def local_config(tmp_path):
    return SimpleNamespace(database_path=tmp_path / "test.db", alphavantage_api_key=None)


def get_call(config, **kwargs):
    return calls.get_us_earnings_call("AAPL.US", fiscal_year=2026, fiscal_quarter=4, period_end=PERIOD,
                                     config=config, wait_seconds=1, **kwargs)


def test_public_provider_matches_fiscal_quarter_and_actual_ny_call_time():
    root = etree.HTML(f'<a href="{SOURCE.split(".com")[1]}" title="AAPL Q4 FY2026 earnings call transcript">Q4</a>')
    assert calls._yahoo_path(root, "AAPL", 2026, 4) == SOURCE.split(".com")[1]
    assert calls._yahoo_path(root, "AAPL", 2026, 3) is None
    assert calls._yahoo_path(root, "MSFT", 2026, 4) is None
    doc = etree.HTML('''
      <article><div class="heading x"><h1>Apple Inc. (AAPL) Q4 FY2026 earnings call transcript</h1>
       <div class="author"><a>Powered by Quartr</a><span>Nov 2, 2026, 5:00 PM EST</span></div></div>
       <div class="items"><div class="item"><div class="speakerInfo"><span>Jane Doe</span><div class="speakerDesc"><span>CFO</span></div></div>
       <p>Services revenue was $12.7 billion, up 10% year over year.</p></div>
       <div class="item"><div class="speakerInfo"><span>Operator</span></div><p>Our first question comes from Alex Analyst.</p></div>
       <div class="item"><div class="speakerInfo"><span>Operator</span></div><p>Thank you. This concludes today's program.</p></div>
       </div></article>
    ''')
    result = calls._yahoo_material(doc, "AAPL", 2026, 4, SOURCE)
    assert result and result.call_at == CALL_AT and result.published_at is None
    assert result.source_kind == "full_transcript"
    assert calls._yahoo_material(doc, "AAPL", 2025, 4, SOURCE) is None
    doc.xpath('//h1/following-sibling::div/span')[0].text = "Nov 2, 2026, 5:00 PM EDT"
    assert calls._yahoo_material(doc, "AAPL", 2026, 4, SOURCE) is None


def test_summary_uses_company_answer_labels_and_keeps_english_extract_short():
    results = calls._summary(sample())
    assert [item["category"] for item in results] == ["management", "guidance", "qa"]
    assert all(item["speaker"] == "Jane Doe" for item in results)
    assert "服务业务" in results[0]["text_zh"]
    assert "7%至10%" in results[1]["text_zh"]
    assert "Orders increased 12%" in results[2]["text"]
    assert sum(len(item["text"].split()) for item in results if item["format"] == "excerpt") <= 25
    assert not any(item["category"] == "qa" for item in calls._summary(sample(kind="prepared_remarks")))


@pytest.mark.parametrize("text", [
    "Total revenue was $8 billion in the prior-year quarter, before the acquisition.",
    "Total revenue was $8 billion compared to the segment range before we purchased the subsidiary.",
    "Our total revenue was $8 billion excluding revenue from a material business segment.",
])
def test_contextual_numbers_are_never_unqualified_facts(text):
    assert calls._management_fact("Jane Doe", text) is None
    item = calls._summary(sample(turns=(calls._Turn("Jane Doe", "CFO", text),)))[0]
    assert item["format"] == "excerpt" and item["text"] == text


@pytest.mark.parametrize("text", [
    "We expect total revenue to be $11 billion, plus or minus 2%, for the next quarter.",
    "We expect total revenue to be $11 billion for the next quarter if regulators approve the deal.",
    "We expect our December quarter total company revenue to grow between 7% and 10% year-over-year if regulators approve the deal.",
    "We expect total revenue to be between $11 and $13 billion for the next quarter.",
])
def test_guidance_preserves_conditional_and_unit_scope(text):
    assert calls._guidance_fact("Jane Doe", text) is None
    point = calls._summary(sample(turns=(calls._Turn("Jane Doe", "CFO", text),)))[0]
    assert point["category"] == "guidance" and point["format"] == "excerpt" and point["text"] == text


def test_adjacent_supply_assumption_is_part_of_guidance():
    headline = "We expect to grow revenue by approximately 70% in fiscal 2028."
    turn = calls._Turn("Jane Doe", "CFO", f"{headline} This is a supply-constrained outlook.")
    point = calls._summary(sample(turns=(turn,)))[0]
    assert point["category"] == "guidance"
    assert "70%" in point["text"] and "supply-constrained" in point["text"]
    assert "供应限制" in point["text_zh"]

    condition = "This outlook depends on a successful appeal and regulatory approval."
    turn = calls._Turn("Jane Doe", "CFO", f"{headline} {condition}")
    point = calls._summary(sample(turns=(turn,)))[0]
    assert point["format"] == "excerpt" and point["text"].endswith(condition)


def test_pdf_broken_lines_and_explicit_questions_are_not_misattributed():
    body = """Presentation
    Jane Doe {BIO 12345678 <GO>}
    Services revenue was $12.7 billion, up 10%
    year over year.
    Questions And Answers
    Q - Alex Analyst {BIO 12345678 <GO>}
    Can you give us some more details about order growth in September?
    A - Jane Doe {BIO 12345678 <GO>}
    Orders increased 12% in September as customers expanded the use of our hardware to manage peaks.
    """
    turns = calls._pdf_turns(body)
    summary = calls._summary(sample(turns=turns))
    assert [item["category"] for item in summary] == ["management", "qa"]
    assert summary[0]["speaker"] == summary[1]["speaker"] == "Jane Doe"
    assert "Orders increased 12%" in summary[1]["text"]


def test_durable_cache_and_historical_cutoff(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "_now", lambda: NOW)
    lookups = []
    monkeypatch.setattr(calls, "_from_official", lambda *_: lookups.append("issuer") or None)
    monkeypatch.setattr(calls, "_find_yahoo", lambda *_: lookups.append("yahoo") or sample())
    config = local_config(tmp_path)
    assert get_call(config, cache_only=True)["status"] == "unavailable"
    assert lookups == []
    assert get_call(config)["call_at"] == CALL_AT.isoformat()
    assert get_call(config, cache_only=True)["status"] == "available"
    assert lookups == ["issuer", "yahoo"]
    cache_entry = get_call(config, cutoff=NOW - timedelta(minutes=1))
    assert cache_entry["reason"] == "not_yet_available_as_of"
    assert cache_entry["source_url"] is None and not cache_entry["summary"]


def test_verified_publication_and_material_without_summary(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "_now", lambda: NOW)
    publication = CALL_AT + timedelta(hours=3)
    monkeypatch.setattr(calls, "_from_official", lambda *_: sample(
        published=publication, turns=(calls._Turn("Operator", "", "Welcome!"),)))
    monkeypatch.setattr(calls, "_find_yahoo", lambda *_: None)
    config = local_config(tmp_path)
    assert get_call(config, cutoff=publication - timedelta(seconds=1))["reason"] == "not_yet_available_as_of"
    available = get_call(config, cutoff=publication)
    assert available["status"] == "available" and available["reason"] == "summary_unavailable"
    assert available["source_url"] == SOURCE and available["summary"] == []


def test_provider_429_spends_no_second_attempt_and_never_replaces_public_transcript(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "_now", lambda: NOW)
    config = local_config(tmp_path)
    config.alphavantage_api_key = "synthetic-key"
    monkeypatch.setattr(calls, "_from_official", lambda *_: None)
    requests = []

    def limited(*args):
        requests.append(args[:3])
        raise calls._CalendarFetchError("quota")

    monkeypatch.setattr(calls, "_fetch_alpha", limited)
    monkeypatch.setattr(calls, "_find_yahoo", lambda *_: sample(kind="prepared_remarks"))
    assert get_call(config)["source_kind"] == "prepared_remarks"
    assert get_call(config)["source_kind"] == "prepared_remarks"
    assert requests == [("AAPL", 2026, 4)]

    config.database_path = tmp_path / "public.db"
    monkeypatch.setattr(calls, "_find_yahoo", lambda *_: sample())
    assert get_call(config)["source_kind"] == "full_transcript"
    assert len(requests) == 1
