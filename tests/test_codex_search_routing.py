from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timedelta
from time import monotonic
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from zoneinfo import ZoneInfo

import pytest

from src.search_service import SearchResponse, SearchResult, SearchService, search_budget


@pytest.fixture
def route(monkeypatch):
    calls = []
    monkeypatch.setenv("DSA_CODEX_NEWS_ENABLED", "true")
    monkeypatch.delenv("DSA_TAVILY_DAILY_REQUEST_LIMIT", raising=False)

    def provider(name, items):
        def search(query, **_kwargs):
            calls.append(name)
            return SearchResponse(query, items, name)

        return SimpleNamespace(name=name, is_available=True, search=Mock(side_effect=search))

    native = provider("codex_web", [])
    monkeypatch.setattr("src.services.codex_web_search.CodexWebSearchProvider", lambda: native)
    paid = MagicMock()

    def post(*_args, **_kwargs):
        calls.append("Tavily")
        return paid

    monkeypatch.setattr("src.search_service.requests.post", Mock(side_effect=post))
    service = SearchService(tavily_keys=["dummy-key"])
    return service, native, paid, provider, calls


def article(title="Apple reports quarterly earnings", *, day_offset=0, url="https://example.org/earnings"):
    day = datetime.now(ZoneInfo("America/New_York")).date() + timedelta(days=day_offset)
    return SearchResult(title, "Apple Inc. published its earnings.", url, "example.org", day.isoformat())


def test_free_provider_ends_search_before_native_or_paid(route):
    service, native, _, provider, calls = route
    service._providers.append(provider("SearXNG", [article()]))
    assert service.search_topic_news("Earnings").provider == "SearXNG"
    assert calls == ["SearXNG"]
    native.search.assert_not_called()


def test_comprehensive_search_tries_codex_after_an_empty_public_source(route):
    service, native, _, provider, calls = route
    service._providers.append(provider("SearXNG", []))

    def search(query, **_kwargs):
        calls.append("codex_web")
        return SearchResponse(query, [article()], "codex_web")

    native.search.side_effect = search
    response = service.search_comprehensive_intel("AAPL", "Apple", max_searches=2)
    assert response["latest_news"].provider == "codex_web"
    assert calls == ["SearXNG", "codex_web"]


def test_comprehensive_fallback_and_nested_search_share_one_paid_request(route):
    service, _, paid, _, calls = route
    paid.__enter__.return_value.json.return_value = {"results": []}
    with search_budget():
        service.search_comprehensive_intel("AAPL", "Apple", max_searches=2)
        assert service.search_report_tavily_fallback("MSFT", "Microsoft") is None
        service.search_stock_news("MSFT", "Microsoft")
    assert calls == ["codex_web", "codex_web", "Tavily", "codex_web"]


def test_parallel_agent_searches_share_atomic_paid_budget(route):
    service, _, paid, _, calls = route
    paid.__enter__.return_value.json.return_value = {"results": []}
    with search_budget(), ThreadPoolExecutor(max_workers=2) as executor:
        topics = [executor.submit(copy_context().run, service.search_topic_news, value) for value in ("jobs", "oil")]
        for future in topics:
            future.result(timeout=3)
    assert calls.count("Tavily") == 1
    assert calls.count("codex_web") == 2


def test_explicit_report_fallback_uses_one_basic_post_and_only_strict_issuer_rows(route):
    from src import search_service

    service, _, paid, _, calls = route
    real = article()
    paid.__enter__.return_value.json.return_value = {
        "results": [
            {"title": title, "url": url, "published_date": when}
            for title, url, when in (
                (real.title, real.url, real.published_date),
                ("Apple issued fresh guidance", "https://local.test/apple", real.published_date),
                ("Apple publishes quarterly earnings", "https://example.org/future", article(day_offset=1).published_date),
                ("US stock market rises", "https://example.org/broad-market", real.published_date),
            )
        ],
    }
    response = service.search_report_tavily_fallback("AAPL", "Apple")
    assert [item.url for item in response.results] == [real.url]
    assert calls == ["Tavily"]
    assert service.search_report_tavily_fallback("AAPL", "Apple") is response
    search_service.requests.post.assert_called_once()
    request = search_service.requests.post.call_args.kwargs
    assert request["json"]["search_depth"] == "basic"
    assert request["json"]["topic"] == "news"
    assert request["timeout"] == (2, 4)
    assert request["allow_redirects"] is False


def test_topic_subprocess_passes_a_deadline_with_cli_cleanup_time(route):
    from src.search_service import _search_topic_news_process_worker

    _, native, _, _, _ = route
    connection = Mock()
    deadline = monotonic() + 12
    _search_topic_news_process_worker(connection, {}, "Market", 3, None, deadline)
    assert native.search.call_args.kwargs["deadline"] == deadline - 4.5
    connection.send.assert_called_once()
    assert connection.send.call_args.args[0][0] is True


@pytest.mark.parametrize("stored_count, searched_for", [(3, None), (2, 1)])
def test_market_review_only_requests_missing_public_evidence(stored_count, searched_for):
    from src.market_analyzer import MarketAnalyzer, MarketOverview

    analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
    analyzer.region = "us"
    analyzer.search_service = SimpleNamespace(prefers_codex_web=True)
    analyzer.get_market_overview = Mock(return_value=MarketOverview(date="2026-12-04"))
    analyzer._merge_persisted_market_intelligence = Mock(return_value=[
        article(url=f"https://example.org/{index}") for index in range(stored_count)
    ])
    analyzer.search_market_news = Mock(return_value=[article()])
    analyzer.generate_market_review = Mock(return_value="Market report")
    analyzer._supports_market_light = Mock(return_value=False)
    analyzer.build_market_review_payload = Mock()

    analyzer._run_daily_review_parts()

    if searched_for is None:
        analyzer.search_market_news.assert_not_called()
    else:
        analyzer.search_market_news.assert_called_once_with(max_results=searched_for)
    assert len(analyzer.generate_market_review.call_args.args[1]) == 3


def test_multi_market_review_with_us_shares_one_paid_request(route, monkeypatch):
    from src.core import market_review

    service, _, paid, _, calls = route
    paid.__enter__.return_value.json.return_value = {"results": []}
    regions = []

    def analyzer_for(*, region, search_service, **_kwargs):
        def review():
            regions.append(region)
            search_service.search_topic_news(region)
            return SimpleNamespace(report=f"{region} market update", market_light_snapshot=None)

        return SimpleNamespace(run_daily_review_with_snapshot=review)

    monkeypatch.setattr(market_review, "MarketAnalyzer", analyzer_for)
    report = market_review.run_market_review(
        Mock(), search_service=service, config=SimpleNamespace(report_language="en"),
        override_region="cn,us,hk", send_notification=False, save_report_file=False, persist_history=False,
    )

    assert sorted(regions) == ["cn", "hk", "us"]
    assert "us market update" in report
    assert calls.count("Tavily") == 1
    assert calls.count("codex_web") == 3
