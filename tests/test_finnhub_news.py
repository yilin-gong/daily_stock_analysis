import io
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from src.services import finnhub_news
from src.services.run_diagnostics import (
    activate_run_diagnostic_context,
    current_diagnostic_snapshot,
    reset_run_diagnostic_context,
)


_TEST_KEY = "fake-finnhub-test-credential"
_ENDPOINT = "https://finnhub.io/api/v1/company-news"
_NOW = datetime(2026, 12, 4, 1, 15, tzinfo=timezone.utc)


class _FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return _NOW.astimezone(tz) if tz else _NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def freeze_finnhub_clock(monkeypatch):
    monkeypatch.setattr(finnhub_news, "datetime", _FrozenDateTime)


@pytest.fixture
def provider_runs():
    token = activate_run_diagnostic_context(trace_id="finnhub-news-test", trigger_source="api")
    try:
        def snapshot_runs():
            snapshot = current_diagnostic_snapshot()
            assert snapshot is not None
            return snapshot["provider_runs"]

        yield snapshot_runs
    finally:
        reset_run_diagnostic_context(token)


def _config(key=_TEST_KEY):
    return SimpleNamespace(finnhub_api_key=key, get_effective_news_window_days=lambda: 3)


def _article(headline, url, published_at, *, related="AAPL"):
    return {
        "headline": headline,
        "url": url,
        "source": "Example Financial News",
        "summary": "Company earnings coverage",
        "datetime": int(published_at.timestamp()),
        "related": related,
    }


def _response(payload, status_code=200):
    response = requests.Response()
    response.url = _ENDPOINT
    response.status_code = status_code
    response.headers["Content-Type"] = "application/json"
    response.raw = io.BytesIO(json.dumps(payload).encode())
    return response


@pytest.mark.parametrize(
    ("code", "market", "key"),
    [
        ("AAPL", "us", ""),
        ("AAPL", "hk", _TEST_KEY),
        ("^GSPC", "us", _TEST_KEY),
    ],
)
def test_finnhub_skips_unconfigured_or_unsupported_stocks(monkeypatch, code, market, key):
    get = Mock(side_effect=AssertionError("ineligible stocks must not reach the network"))
    monkeypatch.setattr(finnhub_news.requests, "get", get)

    result = finnhub_news.get_finnhub_company_news_context(_config(key), code=code, market=market)

    assert result is None
    get.assert_not_called()


def test_finnhub_filters_and_caches_company_news(monkeypatch, provider_runs):
    published = _NOW - timedelta(hours=1)
    original_url = "https://publisher.example.com/finnhub-article?article=123"
    payload = [
        _article("Company raises guidance", original_url, published),
        _article(
            "Company announces product",
            "https://publisher.example.com/product",
            published - timedelta(hours=2),
        ),
        _article("Duplicate headline", f"{original_url}#duplicate", published - timedelta(hours=3)),
        _article("Old headline", "https://publisher.example.com/old", _NOW - timedelta(days=10)),
        _article("Future headline", "https://publisher.example.com/future", _NOW + timedelta(days=2)),
        _article("Wrong company", "https://publisher.example.com/wrong", published, related="MSFT"),
        _article("Private link", "https://127.0.0.1/internal", published),
        _article("Local file link", "file:///var/tmp/finnhub-fixture.html", published),
    ]
    response = _response(payload)
    response.iter_content = Mock(wraps=response.iter_content)
    response.close = Mock(wraps=response.close)
    get = Mock(return_value=response)
    monkeypatch.setattr(finnhub_news.requests, "get", get)
    config = _config()

    result = finnhub_news.get_finnhub_company_news_context(config, code="AAPL", market="us")
    cached_result = finnhub_news.get_finnhub_company_news_context(config, code="AAPL", market="us")

    get.assert_called_once()
    args, options = get.call_args
    assert args == (_ENDPOINT,)
    assert options["params"] == {"symbol": "AAPL", "from": "2026-12-01", "to": "2026-12-03"}
    assert options["headers"]["X-Finnhub-Token"] == _TEST_KEY
    assert options["stream"] is True
    assert options["allow_redirects"] is False
    assert options["timeout"]
    response.iter_content.assert_called_once()
    response.close.assert_called_once()
    assert result is not None
    assert "Finnhub 个股新闻" in result
    assert "Company raises guidance" in result
    assert "Company announces product" in result
    assert "Example Financial News" in result
    assert published.isoformat() in result
    assert original_url in result
    excluded_headlines = (
        "Duplicate headline", "Old headline", "Future headline",
        "Wrong company", "Private link", "Local file link",
    )
    for excluded in excluded_headlines:
        assert excluded not in result
    assert cached_result == result

    first, cached = provider_runs()
    for run in (first, cached):
        assert run["data_type"] == "news_search"
        assert run["operation"] == "search_stock_news"
        assert run["provider"] == "finnhub"
        assert run["success"] is True
        assert run["record_count"] == 2
    assert first["cache_hit"] is False
    assert cached["cache_hit"] is True


def test_finnhub_reports_failure_without_recording_credential(monkeypatch, provider_runs, caplog):
    caplog.set_level(logging.DEBUG, logger=finnhub_news.__name__)
    get = Mock(side_effect=requests.ConnectionError(f"transport echoed sensitive value {_TEST_KEY}"))
    monkeypatch.setattr(finnhub_news.requests, "get", get)

    result = finnhub_news.get_finnhub_company_news_context(_config(), code="MSFT", market="us")

    assert result is None
    get.assert_called_once()
    [run] = provider_runs()
    assert run["data_type"] == "news_search"
    assert run["operation"] == "search_stock_news"
    assert run["provider"] == "finnhub"
    assert run["success"] is False
    assert _TEST_KEY not in json.dumps(run)
    assert _TEST_KEY not in caplog.text


def test_finnhub_does_not_parse_an_unexpected_redirect_response(monkeypatch, provider_runs):
    payload = [_article("Redirect body", "https://publisher.example.com/redirect", _NOW, related="NVDA")]
    get = Mock(return_value=_response(payload, status_code=302))
    monkeypatch.setattr(finnhub_news.requests, "get", get)

    result = finnhub_news.get_finnhub_company_news_context(_config(), code="NVDA", market="us")

    assert result is None
    get.assert_called_once()
    assert get.call_args.kwargs["allow_redirects"] is False
    [run] = provider_runs()
    assert run["success"] is False


def test_finnhub_drops_a_response_that_exceeds_the_stream_limit(monkeypatch, provider_runs):
    payload = [_article("Company expands product line", "https://publisher.example.com/company", _NOW, related="TSLA")]
    get = Mock(return_value=_response(payload))
    monkeypatch.setattr(finnhub_news, "_MAX_RESPONSE_BYTES", 64)
    monkeypatch.setattr(finnhub_news.requests, "get", get)

    result = finnhub_news.get_finnhub_company_news_context(_config(), code="TSLA", market="us")

    assert result is None
    get.assert_called_once()
    [run] = provider_runs()
    assert run["success"] is False
    assert run["error_type"] == "ResponseTooLarge"


def test_history_merges_finnhub_codex_and_rss_without_repeating_snapshot_links():
    from src.services.history_service import HistoryService
    from src.services.report_news_evidence import combine_report_news_context

    finnhub = (
        "## Finnhub 个股新闻（AAPL/AAPL）\n"
        "1. Finnhub source（Finnhub · Reuters / 2026-12-04T17:15:00+00:00）\n"
        "   来源：https://publisher.com/duplicate?utm_source=feed"
    )
    codex = (
        "## Codex 网页新闻（AAPL/AAPL）\n"
        "1. Original coverage again（Codex Web · Reuters / 2026-12-04）\n"
        "   来源：https://publisher.com/duplicate\n"
        "2. Another result（Codex Web · AP / 2026-12-04）\n"
        "   来源：https://apnews.com/article/other"
    )
    rss = (
        "## 本地资讯证据池（Apple/AAPL）\n"
        "1. Company's own update（Apple / 2026-12-04）\n"
        "   来源：https://apple.com/newsroom/update"
    )
    content, sources = combine_report_news_context(
        (finnhub, "Finnhub"), (codex, "Codex Web"), (rss, "Local intelligence"),
    )
    assert sources == ["Finnhub", "Codex Web", "Local intelligence"]
    assert "Original coverage again" not in content
    assert "1. Another result" in content
    record = SimpleNamespace(
        code="AAPL", query_id="q", report_type="detailed",
        news_content=content, context_snapshot=json.dumps({"news_content": content}),
    )
    history = HistoryService(db_manager=Mock())
    history._resolve_record = Mock(return_value=record)
    history.db.get_analysis_history_by_id.return_value = record
    history.get_news_intel = Mock(return_value=[
        {"title": "Older stored duplicate", "url": "https://publisher.com/duplicate#old", "snippet": ""},
        {"title": "Additional news", "url": "https://example.com/report", "snippet": ""},
    ])

    def get_results():
        resolved = history.resolve_and_get_news("1", limit=8)
        assert history.get_news_intel_by_record_id(1, limit=8) == resolved
        return resolved

    rows = get_results()
    assert [row["title"] for row in rows] == [
        "Finnhub source", "Another result", "Company's own update", "Additional news",
    ]
    assert rows[0]["url"] == "https://publisher.com/duplicate?utm_source=feed"
    assert rows[0]["snippet"] == "Finnhub · Reuters · 2026-12-04 12:15 EST"
    record.news_content = None
    assert get_results() == rows


def test_finnhub_accepts_bounded_multi_ticker_related_and_rejects_broad_lists(monkeypatch, provider_runs):
    published = _NOW - timedelta(hours=1)
    payload = [
        _article("Apple and peers rally", "https://publisher.example.com/multi", published, related="MSFT, AAPL, NVDA"),
        _article("Too many tickers", "https://publisher.example.com/spam", published, related="AAPL,MSFT,NVDA,AMZN,META,GOOGL"),
        _article("Unrelated pair", "https://publisher.example.com/other", published, related="MSFT,NVDA"),
    ]
    get = Mock(return_value=_response(payload))
    monkeypatch.setattr(finnhub_news.requests, "get", get)

    result = finnhub_news.get_finnhub_company_news_context(_config("multi-ticker-key"), code="AAPL", market="us")
    assert result is not None
    assert "Apple and peers rally" in result
    assert "Too many tickers" not in result
    assert "Unrelated pair" not in result

