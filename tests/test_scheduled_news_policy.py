from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import requests

import main
from src import search_service as search
from src.core.pipeline import StockAnalysisPipeline
from src.services import finnhub_news, scheduled_analysis_claim, yahoo_issuer_news
from src.services.intelligence_service import FeedEntry
from src.services.report_news_evidence import stored_report_news_sources
from src.services.run_diagnostics import (
    activate_run_diagnostic_context,
    build_run_diagnostic_summary,
    current_diagnostic_snapshot,
    reset_run_diagnostic_context,
)


def test_scheduled_search_orders_codex_and_free_only_and_isolates_manual_cache(monkeypatch):
    monkeypatch.delenv("DSA_CODEX_NEWS_ENABLED", raising=False)
    service = search.SearchService()
    attempted = []

    def provider(name):
        def request(query, **kwargs):
            attempted.append(name)
            return search.SearchResponse(query, [], name, success=False)
        return SimpleNamespace(name=name, is_available=True, search=request)

    service._providers = [provider(name) for name in ("Tavily", "SearXNG", "Brave", "codex_web", "SerpAPI")]
    manual_cache = service._cache_key("use a different cache", 3, 3)
    with search.scheduled_news_search():
        assert service._cache_key("use a different cache", 3, 3) != manual_cache
        assert service.search_report_tavily_fallback("AAPL", "Apple") is None
        service.search_topic_news("Market growth")
        assert attempted == ["codex_web", "SearXNG"]
        attempted.clear()
        service.search_stock_news("AAPL", "Apple", _after_codex=True)
        assert attempted == ["SearXNG"]
        attempted.clear()
        service.search_comprehensive_intel("AAPL", "Apple", max_searches=1)
        assert attempted == ["codex_web", "SearXNG"]
    assert service._cache_key("use a different cache", 3, 3) == manual_cache
    attempted.clear()
    service.search_topic_news("Market growth")
    assert attempted == ["Tavily", "SearXNG", "Brave", "codex_web", "SerpAPI"]


def test_scheduled_policy_is_preserved_in_workers_and_cleared_after_use(monkeypatch):
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.max_workers = 1
    pipeline.fetcher_manager = MagicMock()
    pipeline.db = MagicMock()
    pipeline.config = SimpleNamespace(
        stock_list=["AAPL"], refresh_stock_list=lambda: None, single_stock_notify=False,
        report_type="simple", analysis_delay=0,
    )
    observed = []
    pipeline.process_single_stock = lambda *args, **kwargs: observed.append(search.scheduled_news_search_only())
    with search.scheduled_news_search():
        pipeline.run(stock_codes=["AAPL"], send_notification=False)
    pipeline.run(stock_codes=["AAPL"], send_notification=False)
    assert observed == [True, False]

    topic = Mock(side_effect=lambda *_, **__: search.scheduled_news_search_only())
    monkeypatch.setattr(search, "SearchService", lambda **_: SimpleNamespace(search_topic_news=topic))
    queue = Mock()
    search._search_topic_news_process_worker(queue, {}, "Market growth", 3, None, free_only=True)
    queue.send.assert_called_once_with((True, True))
    assert not search.scheduled_news_search_only()


def test_generic_due_occurrence_uses_scheduled_policy_and_run_now_remains_manual(monkeypatch):
    monkeypatch.setattr(
        scheduled_analysis_claim, "run_claimed_scheduled_analysis",
        lambda config, _args, _due, runner: runner(config),
    )
    observed = []
    run = Mock(side_effect=lambda *_, **__: observed.append(search.scheduled_news_search_only()) or True)
    monkeypatch.setattr(main, "run_full_analysis", run)

    assert main.run_scheduled_analysis(object(), SimpleNamespace(_scheduled_for=datetime.now(timezone.utc)), ["AAPL"])
    assert main.run_scheduled_analysis(object(), SimpleNamespace(), ["AAPL"])
    assert observed == [True, False]
    assert not search.scheduled_news_search_only()


def test_scheduled_api_scope_blocks_tavily_and_finnhub_but_manual_receipts_are_honest(monkeypatch):
    monkeypatch.delenv("DSA_TAVILY_DAILY_REQUEST_LIMIT", raising=False)
    responses = iter([
        {"results": [], "usage": {"credits": 0.5}},
        {"results": []},
    ])
    calls = []

    def post(*_, **kwargs):
        payload = kwargs["json"]
        calls.append((payload["search_depth"], payload["include_usage"]))
        body = next(responses, None)
        if body is None:
            raise requests.Timeout()
        response = MagicMock()
        response.__enter__.return_value = response
        response.json.return_value = body
        return response

    monkeypatch.setattr(search.requests, "post", post)
    finnhub = Mock()
    monkeypatch.setattr(finnhub_news, "_fetch_with_cache", finnhub)
    provider = search.TavilySearchProvider(["test-auth"])
    token = activate_run_diagnostic_context(stock_code="AAPL")
    try:
        with search.scheduled_news_search():
            assert not provider.search_once("No network during an automatic run", 3).success
            assert finnhub_news.get_finnhub_company_news_context(
                SimpleNamespace(finnhub_api_key="configured"), code="AAPL", market="us",
            ) is None
        assert calls == []
        finnhub.assert_not_called()
        for _ in range(3):
            provider.search_once("AAPL issuer news", 3)
        details = build_run_diagnostic_summary(
            context_snapshot={"diagnostics": current_diagnostic_snapshot()},
        )["components"]["news"]["details"]
    finally:
        reset_run_diagnostic_context(token)
    assert calls == [("basic", True)] * 3
    assert details["tavily_http_attempts"] == 3
    assert details["tavily_sdk_dispatches"] == 0
    assert details["tavily_reported_credits"] == 0.5
    assert details["tavily_estimated_credits"] == 1
    assert details["tavily_attempts_without_credit_data"] == 1


def test_yahoo_issuer_rss_keeps_recent_direct_and_readable_source_only(monkeypatch):
    now = datetime.now(timezone.utc)
    valid = "https://finance.yahoo.com/news/apple-launches-fixture-device-123.html"
    fetch = Mock(return_value=(
        FeedEntry("Apple (AAPL) launches its new device", "", valid, "Yahoo", now - timedelta(hours=1), {}),
        FeedEntry("Apple (AAPL) launches its new device", "", valid + "?utm_campaign=foo", "Yahoo", now, {}),
        FeedEntry("Oil rises on new production estimates", "", "https://example.com/oil", "Yahoo", now, {}),
        FeedEntry("Apple reports earnings tomorrow", "", "https://example.com/future", "Yahoo", now + timedelta(days=1), {}),
        FeedEntry("Apple announces dividend", "", "https://example.com/old", "Yahoo", now - timedelta(days=20), {}),
        FeedEntry("Apple reports a new product", "", "https://127.0.0.1/article", "Yahoo", now, {}),
    ))
    monkeypatch.setattr(yahoo_issuer_news, "_fetch_yahoo_rss", fetch)
    monkeypatch.setattr(yahoo_issuer_news, "_cache", OrderedDict())
    token = activate_run_diagnostic_context(stock_code="AAPL")
    config = SimpleNamespace(get_effective_news_window_days=lambda: 7)
    try:
        context = yahoo_issuer_news.get_yahoo_issuer_news_context(config, code="AAPL.US", stock_name="Apple", market="us")
        assert context == yahoo_issuer_news.get_yahoo_issuer_news_context(
            config, code="AAPL.US", stock_name="Apple", market="us",
        )
        rows = stored_report_news_sources(context, "AAPL.US")
        diagnostics = current_diagnostic_snapshot()["provider_runs"]
    finally:
        reset_run_diagnostic_context(token)
    fetch.assert_called_once_with(config, "AAPL")
    assert len(rows) == 1
    assert rows[0]["url"] == valid
    assert rows[0]["source_channel"] == "Yahoo Finance RSS"
    assert rows[0]["publisher"] == "finance.yahoo.com"
    assert rows[0]["verification"] == "source_metadata"
    assert [attempt["cache_hit"] for attempt in diagnostics] == [False, True]


def test_yahoo_rss_reads_fixed_unmetered_endpoint_and_decodes_feed(monkeypatch):
    response = MagicMock(status_code=200)
    response.__enter__.return_value = response
    response.iter_content.return_value = [b"""
        <rss><channel><item>
            <title>Berkshire Hathaway releases a filing</title>
            <link>https://example.com/berkshire</link>
            <pubDate>Fri, 04 Dec 2026 16:00:00 GMT</pubDate>
        </item></channel></rss>
    """]
    service = yahoo_issuer_news.IntelligenceService(repository=Mock(), config=Mock())
    monkeypatch.setattr(service, "_validate_url", Mock())
    monkeypatch.setattr(yahoo_issuer_news, "IntelligenceService", lambda **_: service)
    get = Mock(return_value=response)
    monkeypatch.setattr(yahoo_issuer_news.requests, "get", get)

    feed = yahoo_issuer_news._fetch_yahoo_rss(config=Mock(), symbol="BRK.B")

    assert feed[0].url == "https://example.com/berkshire"
    assert feed[0].published_at == datetime(2026, 12, 4, 16, tzinfo=timezone.utc)
    assert get.call_args.args == ("https://feeds.finance.yahoo.com/rss/2.0/headline?s=BRK-B&region=US&lang=en-US",)
    assert get.call_args.kwargs["allow_redirects"] is False
