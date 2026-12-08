from copy import deepcopy

from src.services.report_market_background import extract_market_background


def _article(**fields):
    return {"symbol": "XLK", "title": "Semiconductor shares fell following a weak demand report",
            "url": "https://www.reuters.com/markets/example-technology/", "publisher": "Reuters",
            "published_at": "2026-11-27T13:15:00-05:00", "relationship": "reported_explanation", **fields}


def _us(**fields):
    return {
        "kind": "market_review", "region": "us", "language": "zh", "date": "2026-11-28",
        "indices": [{"name": "S&P 500", "code": "SPX", "session_date": "2026-11-27", "change_pct": -0.7}],
        "us_sector_snapshot": {
            "market": "us", "status": "partial", "as_of_date": "2026-11-27", "previous_session_date": "2026-11-25",
            "as_of": "2026-11-27T13:00:00-05:00",
            "sectors": [{"symbol": "XLK", "name": "Information Technology", "name_zh": "信息技术",
                         "sector_id": "information_technology", "status": "available", "change_pct": -1.1,
                         "as_of_date": "2026-11-27", "provider": "yfinance"}],
        },
        "us_sector_review": {"session_date": "2026-11-27", "previous_session_date": "2026-11-25",
                             "catalysts": [_article()]},
        **fields,
    }


def test_extracts_archived_moves_and_linked_publisher_evidence_for_exact_market_and_session():
    prepared = {"kind": "market_review", "region": "cn,us", "markets": {
        "cn": {"indices": [{"name": "上证指数", "change_pct": -1.2}]}, "us": _us(),
    }}
    stored = deepcopy(prepared)
    output = extract_market_background(prepared, "us")
    assert prepared == stored
    assert output["region"] == "us" and output["session_date"] == "2026-11-27"
    assert output["indices"][0]["change_pct"] == -0.7
    assert output["sectors"] == [{"code": "XLK", "name": "信息技术", "session_date": "2026-11-27", "change_pct": -1.1}]
    assert output["catalysts"] == [{**_article(), "session_date": "2026-11-27"}]
    assert extract_market_background(prepared, "cn") == {
        "region": "cn", "indices": [{"name": "上证指数", "change_pct": -1.2}], "sectors": [], "catalysts": [],
    }
    assert extract_market_background(prepared, "hk") is None


def test_early_close_window_filters_misdated_altered_indirect_and_unmatched_records():
    payload = _us()
    payload["us_sector_review"]["catalysts"] = [
        _article(published_at="2026-11-25T21:00:00+00:00"),  # Exact prior close.
        _article(published_at="2026-11-27T17:00:01-05:00"),  # Actual 13:00 early close plus four hours.
        _article(published_at="2026-11-27"),
        _article(updated_at="2026-12-01T11:55:00-05:00"),
        _article(session_date="2026-11-25"),
        _article(symbol="XLE"),
        _article(url="https://reuters.com.publisher.example/path"),
        _article(relationship="proven_cause"),
        _article(published_at="2026-11-26T16:30:00-05:00", relationship="context"),
    ]
    [context] = extract_market_background(payload)["catalysts"]
    assert context["relationship"] == "context" and context["session_date"] == "2026-11-27"
    assert context["published_at"] == "2026-11-26T16:30:00-05:00"


def test_does_not_merge_catalysts_across_mismatched_dates_or_market_scopes():
    payload = _us()
    payload["us_sector_review"].update(session_date="2026-11-25", previous_session_date="2026-11-24")
    sector = payload["us_sector_snapshot"]["sectors"][0]
    sector["news_evidence"] = [_article(relationship="context", url="https://www.cnbc.com/2026/11/27/moves.html")]
    output = extract_market_background(payload)
    [story] = output["catalysts"]
    assert story["publisher"] == "CNBC" and story["relationship"] == "context"
    assert extract_market_background(payload, "cn") is None
    assert extract_market_background({"indices": payload["indices"]}) is None


def test_prioritizes_reported_explanations_and_deduplicates_tracking_urls():
    payload = _us()
    rows = payload["us_sector_review"]["catalysts"]
    rows.append(_article(relationship="context", url="https://www.reuters.com/markets/example-technology/?utm_source=feed",
                         published_at="2026-11-27T16:00:00-05:00"))
    rows.extend(_article(relationship="context", url=f"https://www.reuters.com/markets/example-{i}/") for i in range(8))
    catalysts = extract_market_background(payload)["catalysts"]
    assert len(catalysts) == 4
    assert catalysts[0]["relationship"] == "reported_explanation" and catalysts[0]["url"] == _article()["url"]
    assert all("utm_source" not in row["url"] for row in catalysts)


def test_legacy_numeric_archive_keeps_market_moves_without_inventing_causes():
    output = extract_market_background({"region": "us", "date": "2026-11-27",
                                        "indices": [{"name": "S&P 500", "changePct": 0.0}],
                                        "news": [_article()], "markdown_report": "S&P fell due to Example"})
    assert output == {"region": "us", "indices": [{"name": "S&P 500", "change_pct": 0.0}],
                      "sectors": [], "catalysts": []}
    assert extract_market_background({"region": "us", "markdown_report": "Legacy prose only"}) is None


def test_verified_broad_market_news_is_saved_as_context_even_with_no_sector_attribution():
    payload = _us(news=[
        {"title": "U.S. stocks fall as Treasury yields rise", "url": "https://www.reuters.com/markets/us/sessions/",
         "publisher_published_at": "2026-11-27T12:25:00-05:00"},
        {"title": "Federal Reserve minutes in focus", "url": "https://www.cnbc.com/2026/11/27/minutes.html",
         "published_date": "2026-11-27T12:25:00-05:00"},
    ])
    payload["us_sector_review"]["catalysts"] = []
    [item] = extract_market_background(payload)["catalysts"]
    assert item["relationship"] == "context" and item["publisher"] == "Reuters" and item["symbol"] is None
