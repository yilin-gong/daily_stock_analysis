"""Offline contract tests spanning the Codex provider and publisher metadata."""

import json
import socket
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from sqlalchemy import select

from railway import codex_news, patch_codex_news
from src import services
from src.llm.generation_backend import GenerationError, GenerationErrorCode, GenerationResult
from src.search_service import SearchResponse, SearchResult, SearchService
from src.services import codex_web_search, news_article_metadata
from src.storage import DatabaseManager, LLMUsage


_NOW = datetime(2026, 12, 4, 17, tzinfo=timezone.utc)
_FRESH = "https://publisher.example.com/Market/Fresh"
_STALE = "https://publisher.example.com/Market/Older"
_UNDATED = "https://publisher.example.com/Market/Undated"
_UNOPENED = "https://publisher.example.com/market/fresh"
_FABRICATED = "https://other.example.com/market/nonexistent"


class _FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return _NOW.astimezone(tz) if tz is not None else _NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def offline_sockets(monkeypatch):
    forbid = Mock(side_effect=AssertionError("news fixture must not use real network"))
    monkeypatch.setattr(socket, "getaddrinfo", forbid)
    monkeypatch.setattr(socket.socket, "connect", forbid)
    monkeypatch.setattr(socket.socket, "connect_ex", forbid)


@pytest.fixture
def installed_codex(monkeypatch):
    monkeypatch.setenv("DSA_CODEX_NEWS_ENABLED", " true ")
    # Mirror the image's placement without requiring a live CLI or its profile.
    monkeypatch.setattr(services, "codex_news", codex_news, raising=False)
    monkeypatch.setattr(codex_web_search, "datetime", _FrozenDateTime)
    monkeypatch.setattr("src.search_service.datetime", _FrozenDateTime)
    monkeypatch.setattr("src.config.get_config", lambda: SimpleNamespace())
    return codex_web_search.CodexWebSearchProvider()


@pytest.fixture
def isolated_receipt_db(tmp_path, monkeypatch):
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'search-usage.sqlite'}")
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()


def _model_row(url, fake_date="2026-12-04"):
    return {"url": url, "title": "Model-invented title", "summary": "Model-invented claims",
            "publisher": "Model-invented publisher", "published_on": fake_date}


def _article(published=None, *, modified="2026-12-04T16:00:00Z", headline="Apple releases earnings"):
    article = {"@type": "NewsArticle", "headline": headline, "dateModified": modified,
               "publisher": {"name": "Original Publisher"}, "description": "Publisher description."}
    if published is not None:
        article["datePublished"] = published
    metadata = json.dumps({"@graph": [{"@type": "WebSite"}, article]})
    return f'<html><head><script type="application/ld+json">{metadata}</script></head></html>'.encode()


def _publisher_routes(monkeypatch, routes):
    def get(session, url, **kwargs):
        assert session.trust_env is False
        assert not session.cookies and not session.auth
        assert kwargs["allow_redirects"] is False and kwargs["stream"] is True
        assert 0 < kwargs["timeout"] <= 3
        status, headers, body = routes[url]
        response = requests.Response()
        response.url = url
        response.status_code = status
        response.headers.update(headers)
        response._content = body
        response._content_consumed = True
        response.encoding = "utf-8"
        return response

    transport = Mock(side_effect=get)
    monkeypatch.setattr(requests.Session, "get", lambda session, *args, **kwargs: transport(session, *args, **kwargs))
    return transport


def _cli_events(*events):
    return "\n".join(json.dumps({"type": state, "item": {"type": "web_search", "action": {"type": action, "url": url}}})
                     for state, action, url in events)


def _install_generation(monkeypatch, *, rows=None, events="", usage=None, text=None):
    monkeypatch.setattr(codex_news._CodexNewsBackend, "get_config_error", lambda self: None)
    # Exercise the exact JSONL capture hook that the Railway image inserts.
    bindings = {"json": json}
    exec(patch_codex_news._CAPTURE_NEWS_URLS, bindings)

    def generate(prompt, _config, *, system_prompt, audit_context):
        assert "Open each article" in system_prompt
        assert audit_context["local_cli_deadline_monotonic"] > codex_web_search.monotonic()
        bindings["_capture_codex_news_urls"](events, audit_context["codex_news_observed_urls"])
        return GenerationResult(
            text=json.dumps({"articles": rows}) if text is None else text,
            model="synthetic-codex", provider="codex_cli", backend="codex_cli", usage=usage or {},
        )

    completed = Mock(side_effect=generate)
    monkeypatch.setattr(codex_news._CodexNewsBackend, "generate", completed)
    return completed


@pytest.mark.parametrize("usage,receipt_status,total_tokens", [
    ({"usage_available": True, "prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40}, "recorded", 40),
    ({}, "missing", 0),
])
def test_real_search_service_only_returns_opened_and_publisher_dated_articles(
    monkeypatch, installed_codex, isolated_receipt_db, usage, receipt_status, total_tokens,
):
    assert isinstance(installed_codex, codex_web_search.CodexWebSearchProvider)
    metadata = {"Content-Type": "text/html; charset=utf-8"}
    transport = _publisher_routes(monkeypatch, {
        _STALE: (200, metadata, _article("2026-10-19T13:00:00Z")),
        _UNDATED: (200, metadata, _article()),
        _FRESH: (200, metadata, _article("2026-12-03T16:05:00-05:00")),
    })
    generated = _install_generation(
        monkeypatch,
        rows=[_model_row(_STALE), _model_row(_UNDATED), _model_row(_UNOPENED), _model_row(_FABRICATED),
              _model_row(_FRESH, fake_date="2026-08-01")],
        events=_cli_events(
            ("item.completed", "open_page", _STALE),
            ("item.completed", "open_page", _UNDATED),
            ("item.completed", "find_in_page", _FRESH),
            ("item.completed", "search", _UNOPENED),
            ("item.started", "open_page", _FABRICATED),
        ),
        usage=usage,
    )

    service = SearchService(news_max_age_days=2)
    response = service.search_topic_news("Apple", max_results=3, focus_keywords=["Apple", "earnings"])
    cached = service.search_topic_news("Apple", max_results=3, focus_keywords=["Apple", "earnings"])

    assert isinstance(response, SearchResponse) and response.success and response.provider == "codex_web"
    assert len(response.results) == 1 and isinstance(response.results[0], SearchResult)
    (article,) = response.results
    assert article.publisher_published_at == "2026-12-03T16:05:00-05:00"
    assert (article.url, article.title, article.source, article.snippet, article.published_date) == (
        _FRESH, "Apple releases earnings", "Original Publisher", "Publisher description.", "2026-12-03",
    )
    assert article.retrieved_at and cached.results[0].retrieved_at == article.retrieved_at
    assert {call.args[1] for call in transport.call_args_list} == {_STALE, _UNDATED, _FRESH}
    assert len(transport.call_args_list) == 3
    generated.assert_called_once()
    prompt = json.loads(generated.call_args.args[0])
    assert prompt == {"query": "Apple earnings", "published_from": "2026-12-03",
                      "published_through": "2026-12-04", "max_articles": 4}

    with isolated_receipt_db.get_session() as session:
        receipt = session.scalars(select(LLMUsage)).one()
        assert (receipt.model, receipt.call_type, receipt.backend, receipt.attempt_kind) == (
            "synthetic-codex", "web_search", "codex_cli", "initial",
        )
        assert receipt.receipt_status == receipt_status and receipt.total_tokens == total_tokens


@pytest.mark.parametrize("status,content_type,body", [
    (302, "text/html", _article("2026-12-04")),
    (404, "text/html", _article("2026-12-04")),
    (429, "text/html", _article("2026-12-04")),
    (200, "application/json", _article("2026-12-04")),
    (200, "text/html", _article()),
    (200, "text/html", b"<html><head><title>Apple</title></head><body>Updated 2026-12-04</body></html>"),
])
def test_non_article_response_cannot_supply_a_publication_date(monkeypatch, status, content_type, body):
    transport = _publisher_routes(monkeypatch, {
        _FRESH: (status, {"Content-Type": content_type, "Location": _UNOPENED}, body),
    })
    assert news_article_metadata.get_article_metadata(_FRESH, deadline=news_article_metadata.monotonic() + 4) is None
    transport.assert_called_once()


def test_original_open_graph_date_takes_precedence_over_update_date(monkeypatch):
    page = b'''<html><head><title>Publisher title</title>
        <meta property="og:site_name" content="Publisher">
        <meta property="article:published_time" content="2026-12-02">
        <meta property="article:modified_time" content="2026-12-04">
        </head></html>'''
    _publisher_routes(monkeypatch, {_FRESH: (200, {"Content-Type": "application/xhtml+xml"}, page)})
    assert news_article_metadata.get_article_metadata(_FRESH, deadline=news_article_metadata.monotonic() + 4) == {
        "title": "Publisher title", "publisher": "Publisher", "summary": "", "published_at": "2026-12-02",
        "updated_at": "2026-12-04", "url": _FRESH,
    }


@pytest.mark.parametrize("reference", [
    {"mainEntityOfPage": {"@id": "/Market/Fresh"}},
    {"url": f"{_FRESH}?utm_source=syndication"},
    {"@id": f"{_FRESH}#article"},
    {},
])
def test_json_ld_uses_article_bound_to_opened_page_and_rejects_ambiguous_graph(monkeypatch, reference):
    metadata = json.dumps({"@graph": [
        {"@type": "NewsArticle", "url": _UNOPENED, "headline": "Sibling article", "datePublished": "2026-12-01"},
        {"@type": "NewsArticle", "headline": "Requested page", "datePublished": "2026-12-03T18:30:00Z", **reference},
    ]})
    page = f'<html><head><script type="application/ld+json">{metadata}</script></head></html>'.encode()
    _publisher_routes(monkeypatch, {_FRESH: (200, {"Content-Type": "text/html"}, page)})

    result = news_article_metadata.get_article_metadata(_FRESH, deadline=news_article_metadata.monotonic() + 4)

    if not reference:
        assert result is None
    else:
        assert result["title"] == "Requested page"
        assert result["published_at"] == "2026-12-03T18:30:00+00:00"


@pytest.mark.parametrize("date_times,expected", [
    (("2026-12-02T20:00:00Z",), "2026-12-02T20:00:00+00:00"),
    (("2026-12-02", "2026-12-02"), "2026-12-02"),
    (("2026-12-02", "2026-12-03"), None),
])
def test_marked_body_publication_time_must_be_unambiguous(monkeypatch, date_times, expected):
    times = "".join(f'<time itemprop="datePublished" datetime="{value}">Published</time>' for value in date_times)
    page = (f'<html><head><title>Publisher title</title></head><body>{times}'
            '<time itemprop="dateModified" datetime="2026-12-04">Updated</time></body></html>').encode()
    _publisher_routes(monkeypatch, {_FRESH: (200, {"Content-Type": "text/html"}, page)})

    result = news_article_metadata.get_article_metadata(_FRESH, deadline=news_article_metadata.monotonic() + 4)

    assert (result["published_at"] if result else None) == expected


def test_accepts_publisher_xml_schema_date_without_guessing_a_time():
    html = b'<html><head><meta property="og:title" content="Publisher news"><meta property="article:published_time" content="2024-06-10Z"></head></html>'
    article = news_article_metadata._parse_metadata(html, _FRESH, "utf-8")
    assert article["published_at"] == "2024-06-10"


def test_search_keeps_original_timestamp_and_applies_new_york_date_at_midnight(monkeypatch, installed_codex):
    class AfterMarketClose(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 5, 4, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(codex_web_search, "datetime", AfterMarketClose)
    _publisher_routes(monkeypatch, {
        _FRESH: (200, {"Content-Type": "text/html"}, _article("2026-12-05T01:30:00Z")),
        _STALE: (200, {"Content-Type": "text/html"}, _article("2026-12-04T03:30:00Z")),
    })
    _install_generation(
        monkeypatch, rows=[_model_row(_STALE), _model_row(_FRESH)],
        events=_cli_events(("item.completed", "open_page", _STALE), ("item.completed", "open_page", _FRESH)),
    )
    monkeypatch.setattr(codex_web_search, "persist_llm_usage", Mock())

    result = installed_codex.search("Apple earnings", days=1)

    assert result.success
    assert [(item.url, item.published_date) for item in result.results] == [(_FRESH, "2026-12-05T01:30:00+00:00")]


def test_invalid_completed_cli_output_counts_receipt_without_publisher_lookup(monkeypatch, installed_codex):
    usage = {"usage_available": True, "total_tokens": 9}
    _install_generation(monkeypatch, text='{"articles": false}', usage=usage)
    persisted = Mock()
    monkeypatch.setattr(codex_web_search, "persist_llm_usage", persisted)
    transport = _publisher_routes(monkeypatch, {})

    result = installed_codex.search("Apple earnings")

    assert not result.success and not result.results and result.error_message == "InvalidSearchResponse"
    persisted.assert_called_once_with(usage, "synthetic-codex", call_type="web_search",
                                      attempt_kind="initial", backend="codex_cli")
    transport.assert_not_called()


def test_expired_search_deadline_does_not_start_cli(monkeypatch, installed_codex):
    generated = _install_generation(monkeypatch, rows=[])
    persisted = Mock()
    monkeypatch.setattr(codex_web_search, "persist_llm_usage", persisted)

    result = installed_codex.search("Apple earnings", deadline=codex_web_search.monotonic() - 1)

    assert not result.success and not result.results and result.error_message == "SearchDeadlineExceeded"
    generated.assert_not_called()
    persisted.assert_not_called()


@pytest.mark.parametrize("condition", ["disabled", "module_absent", "cli_absent"])
def test_unavailable_codex_returns_normal_unavailable_result(monkeypatch, installed_codex, condition):
    if condition == "disabled":
        monkeypatch.delenv("DSA_CODEX_NEWS_ENABLED")
    elif condition == "module_absent":
        monkeypatch.setattr(codex_web_search, "_installed_news_module", lambda: None)
    else:
        monkeypatch.setattr("src.llm.local_cli_backend.shutil.which", lambda name: None)
    generated = Mock(side_effect=AssertionError("unavailable CLI must not run"))
    persisted = Mock(side_effect=AssertionError("unattempted CLI must not record usage"))
    monkeypatch.setattr(codex_news._CodexNewsBackend, "generate", generated)
    monkeypatch.setattr(codex_web_search, "persist_llm_usage", persisted)

    assert not installed_codex.is_available
    response = installed_codex.search("Apple earnings")
    assert isinstance(response, SearchResponse) and response.provider == "codex_web"
    assert not response.success and not response.results and response.error_message == "CodexWebUnavailable"
    generated.assert_not_called()
    persisted.assert_not_called()


def test_offline_timeout_releases_without_receipt_or_publisher_lookup(monkeypatch, installed_codex):
    monkeypatch.setattr(codex_news._CodexNewsBackend, "get_config_error", lambda self: None)
    timeout = GenerationError(GenerationErrorCode.TIMEOUT, "execution", True, True, "codex_cli")
    generated = Mock(side_effect=timeout)
    persisted = Mock()
    monkeypatch.setattr(codex_news._CodexNewsBackend, "generate", generated)
    monkeypatch.setattr(codex_web_search, "persist_llm_usage", persisted)
    transport = _publisher_routes(monkeypatch, {})

    response = installed_codex.search("Apple earnings")
    assert not response.success and not response.results and response.error_message
    generated.assert_called_once()
    persisted.assert_not_called()
    transport.assert_not_called()


def test_offline_publisher_and_expired_budget_do_not_produce_evidence(monkeypatch):
    transport = Mock(side_effect=requests.ConnectionError("offline fixture"))
    monkeypatch.setattr(requests.Session, "get", transport)
    assert news_article_metadata.get_article_metadata(_FRESH, deadline=news_article_metadata.monotonic() + 4) is None
    transport.assert_called_once()
    assert news_article_metadata.get_article_metadata(_FRESH, deadline=news_article_metadata.monotonic() - 1) is None
    transport.assert_called_once()


def test_metadata_handles_large_ssr_head_tracking_params_and_extra_publication_tags(monkeypatch):
    # Simulates CNBC-sized inline CSS/JS (>384KB) before JSON-LD and meta tags.
    padding = "<!--" + ("x" * (520 * 1024)) + "-->"
    large_cnbc = (
        f'<html><head>{padding}<meta property="article:published_time" content="2026-12-04T15:00:00+0000">'
        '<meta property="article:modified_time" content="2026-12-04T16:30:00+0000">'
        '<meta property="og:site_name" content="CNBC"><title>Energy stocks rally on oil prices</title></head></html>'
    ).encode()
    yahoo_url = "https://finance.yahoo.com/markets/stocks/articles/sector-energy-123.html?.tsrc=rss"
    yahoo_canonical = "https://finance.yahoo.com/markets/stocks/articles/sector-energy-123.html"
    yahoo_ld = json.dumps({
        "@type": "NewsArticle",
        "mainEntityOfPage": {"@type": "WebPage", "@id": yahoo_canonical},
        "headline": "Sector Update: Energy Stocks Rise Late Afternoon",
        "datePublished": "2026-12-04T16:02:00+00:00",
        "publisher": {"name": "Yahoo Finance"},
        "description": "Energy stocks rose late afternoon.",
    })
    yahoo_page = f'<html><head><script type="application/ld+json">{yahoo_ld}</script></head></html>'.encode()
    rfc_page = (
        b'<html><head><title>Market wrap</title><meta name="parsely-pub-date" content="Fri, 04 Dec 2026 16:05:00 GMT">'
        b'<meta property="og:site_name" content="Example"></head></html>'
    )
    _publisher_routes(monkeypatch, {
        _FRESH: (200, {"Content-Type": "text/html; charset=utf-8"}, large_cnbc),
        yahoo_url: (200, {"Content-Type": "text/html; charset=utf-8"}, yahoo_page),
        _STALE: (200, {"Content-Type": "text/html; charset=utf-8"}, rfc_page),
    })

    cnbc_meta = news_article_metadata.get_article_metadata(_FRESH, deadline=news_article_metadata.monotonic() + 4)
    assert cnbc_meta is not None
    assert cnbc_meta["published_at"] == "2026-12-04T15:00:00+00:00"
    assert cnbc_meta["updated_at"] == "2026-12-04T16:30:00+00:00"

    yahoo_meta = news_article_metadata.get_article_metadata(yahoo_url, deadline=news_article_metadata.monotonic() + 4)
    assert yahoo_meta is not None
    assert yahoo_meta["published_at"] == "2026-12-04T16:02:00+00:00"
    assert yahoo_meta["title"] == "Sector Update: Energy Stocks Rise Late Afternoon"

    rfc_meta = news_article_metadata.get_article_metadata(_STALE, deadline=news_article_metadata.monotonic() + 4)
    assert rfc_meta is not None and rfc_meta["published_at"] == "2026-12-04T16:05:00+00:00"


def test_codex_search_continues_past_four_blocked_candidates_and_keeps_updated_at(monkeypatch, installed_codex):
    blocked = [f"https://paywalled.example.com/article/{i}" for i in range(4)]
    readable = _FRESH
    routes = {url: (403, {"Content-Type": "text/html"}, b"blocked") for url in blocked}
    routes[readable] = (200, {"Content-Type": "text/html"}, _article(
        "2026-12-04T12:00:00Z", modified="2026-12-04T16:15:00Z", headline="Tech stocks surge on chip earnings",
    ))
    _publisher_routes(monkeypatch, routes)
    all_urls = [*blocked, readable]
    _install_generation(
        monkeypatch,
        rows=[_model_row(url) for url in all_urls],
        events=_cli_events(*(("item.completed", "open_page", url) for url in all_urls)),
    )
    monkeypatch.setattr(codex_web_search, "persist_llm_usage", Mock())

    response = installed_codex.search("US sector close", max_results=4, days=2)
    assert response.success and len(response.results) == 1
    assert response.results[0].url == readable
    assert response.results[0].publisher_published_at == "2026-12-04T12:00:00+00:00"
    assert response.results[0].publisher_updated_at == "2026-12-04T16:15:00+00:00"


def test_codex_search_cross_corroborates_paywalled_urls_from_cached_rss(monkeypatch, installed_codex):
    paywalled = "https://www.ft.com/content/sector-energy-rally"
    opened_with_tracking = f"{paywalled}?syn-25a6b1a6=1"
    rss_item = {
        "url": paywalled,
        "title": "Energy stocks surge on crude oil rally",
        "publisher": "Financial Times",
        "summary": "Energy shares climbed as crude prices jumped.",
        "published_at": "2026-12-04T15:30:00+00:00",
    }
    from src.services.report_news_evidence import normalize_report_news_url

    monkeypatch.setattr(
        codex_web_search,
        "_cached_rss_metadata_index",
        lambda: {normalize_report_news_url(paywalled): rss_item},
    )
    transport = _publisher_routes(monkeypatch, {
        opened_with_tracking: (403, {"Content-Type": "text/html"}, b"paywall"),
    })
    _install_generation(
        monkeypatch,
        rows=[_model_row(opened_with_tracking)],
        events=_cli_events(("item.completed", "open_page", opened_with_tracking)),
    )
    monkeypatch.setattr(codex_web_search, "persist_llm_usage", Mock())

    response = installed_codex.search("Energy sector rally", max_results=2, days=2)

    assert response.success and len(response.results) == 1
    assert response.results[0].title == "Energy stocks surge on crude oil rally"
    assert response.results[0].source == "Financial Times"
    assert response.results[0].publisher_published_at == "2026-12-04T15:30:00+00:00"
    transport.assert_not_called()


