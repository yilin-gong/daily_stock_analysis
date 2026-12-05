"""Report news provenance and fallback regressions."""

import ast
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Optional, Tuple
from unittest.mock import Mock, call

import pytest

from railway import codex_news
from railway.patch_codex_news import patch_pipeline
from src.search_service import SearchResponse
from src.services.empty_news import classify_news_search, empty_news_disclosure_from_stored
from src.services.report_news_evidence import (
    LINK_ONLY,
    SOURCE_METADATA,
    combine_report_news_context,
    report_news_context_for_analysis,
    stored_report_news_sources,
)
from src.services.run_diagnostics import (
    activate_run_diagnostic_context,
    current_diagnostic_snapshot,
    reset_run_diagnostic_context,
)


_OBSERVED = "https://example.com/apple-announcement"
_OPEN_ONLY = "https://example.com/apple-update"
_WEATHER = "https://example.com/weather"
_UNOPENED = "https://example.com/no-visit"
_TODAY = date(2026, 12, 4)
_SINCE = date(2026, 12, 1)


def _candidate(title, url, published_on="2026-12-04"):
    return {
        "title": title,
        "url": url,
        "publisher": "Model publisher claim",
        "summary": "Apple announced alleged facts in the model output.",
        "published_on": published_on,
    }


def test_codex_article_must_be_opened_and_relevant_and_uses_the_recorded_date():
    saved = (
        "## 本地资讯证据池（Apple/AAPL）\n"
        "1. Apple announces quarterly earnings（Example Wire / 2026-12-03T15:00:00+00:00）\n"
        "   摘要：Publisher's own description.\n"
        f"   来源：{_OBSERVED}?utm_source=rss"
    )
    rows = [
        _candidate("Apple announces fourth-quarter earnings", _OBSERVED),
        _candidate("AAPL quarterly earnings update", _OPEN_ONLY),
        _candidate("Weather in California", _WEATHER),
        _candidate("AAPL quarterly earnings update", _UNOPENED),
    ]
    articles = codex_news._verified_articles(
        rows, {_OBSERVED, _OPEN_ONLY, _WEATHER}, _SINCE, _TODAY,
        symbol="AAPL", stock_name="Apple", saved_sources=stored_report_news_sources(saved, "AAPL"),
    )
    assert [item.url for item in articles] == [_OBSERVED, _OPEN_ONLY]
    admitted, partial = articles
    assert admitted.title == "Apple announces quarterly earnings"
    assert admitted.publisher == "Example Wire"
    assert admitted.published_at == "2026-12-03T15:00:00+00:00"
    assert admitted.summary == "Publisher's own description."
    assert admitted.verification == SOURCE_METADATA
    assert partial.publisher == "example.com"
    assert partial.published_at == "" and partial.summary == ""
    assert partial.verification == LINK_ONLY


@pytest.mark.parametrize("publisher_date", [None, "2026-12-03", "2026-10-01"])
def test_report_uses_publisher_metadata_or_marks_open_only_links(monkeypatch, publisher_date):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 4, 17, tzinfo=timezone.utc).astimezone(tz)

    def generate(*args, audit_context, **kwargs):
        audit_context["codex_news_observed_urls"].add(_OPEN_ONLY)
        return SimpleNamespace(text=json.dumps({
            "articles": [_candidate("AAPL reports earnings", _OPEN_ONLY)],
        }), usage={}, model="synthetic-model")

    monkeypatch.setenv("DSA_CODEX_NEWS_ENABLED", "true")
    monkeypatch.setattr(codex_news, "datetime", Frozen)
    monkeypatch.setattr(codex_news._CodexNewsBackend, "generate", generate)
    persist = Mock()
    monkeypatch.setattr(codex_news, "persist_llm_usage", persist)
    metadata = Mock(return_value={
        "title": "Apple releases publisher earnings statement",
        "publisher": "Example Publisher",
        "summary": "Publisher's description of earnings.",
        "published_at": publisher_date,
        "url": _OPEN_ONLY,
    } if publisher_date else None)
    monkeypatch.setattr(codex_news, "get_article_metadata", metadata)
    config = SimpleNamespace(get_effective_news_window_days=lambda: 4)
    token = activate_run_diagnostic_context(trace_id="fixed", stock_code="AAPL")
    try:
        context = codex_news.get_report_news_context(config, code="AAPL", market="us", stock_name="Apple")
        snapshot = current_diagnostic_snapshot()
    finally:
        reset_run_diagnostic_context(token)

    persist.assert_called_once_with(
        {}, "synthetic-model", call_type="report_news", stock_code="AAPL",
        attempt_kind="initial", backend="codex_cli",
    )
    assert metadata.call_args.args == (_OPEN_ONLY,)
    assert metadata.call_args.kwargs["deadline"] > 0
    if publisher_date == "2026-12-03":
        row = stored_report_news_sources(context, "AAPL")[0]
        assert row["verification"] == SOURCE_METADATA
        assert row["published_at"] == publisher_date
        assert row["publisher"] == "Example Publisher"
        assert row["summary"] == "Publisher's description of earnings."
        assert report_news_context_for_analysis(context) == context
        assert snapshot["provider_runs"][0]["record_count"] == 1
        assert classify_news_search(snapshot, configured=True) == "results"
        return
    if publisher_date:
        assert context is None
        assert classify_news_search(snapshot, configured=True) == "filtered"
        return

    assert "2026-12-04" not in context
    assert stored_report_news_sources(context, "AAPL")[0]["verification"] == LINK_ONLY
    assert report_news_context_for_analysis(context) is None
    full, labels = combine_report_news_context((context, "Codex Web"), ("Original RSS evidence", "RSS"))
    assert _OPEN_ONLY in full
    assert labels == ["RSS"]
    assert report_news_context_for_analysis(full) == "Original RSS evidence"
    assert snapshot["provider_runs"][0]["success"] is False
    assert snapshot["provider_runs"][0]["record_count"] == 0
    assert classify_news_search(snapshot, configured=True) == "filtered"


@pytest.mark.parametrize(
    ("provider_runs", "configured", "count", "status"),
    [
        ([], False, None, "unconfigured"),
        ([], True, None, "not_searched"),
        (["NoNewsResults"], True, 0, "no_results"),
        (["NewsFiltered"], True, None, "filtered"),
        (["AccessDenied"], True, None, "error"),
        ([None], True, None, "results"),
    ],
)
def test_report_classifies_actual_retrieval_states(provider_runs, configured, count, status):
    snapshot = {
        "provider_runs": [
            {"data_type": "news_search", "operation": "search_stock_news", "success": not error,
             "error_type": error, "record_count": 0 if error else 1}
            for error in provider_runs
        ],
    }
    assert classify_news_search(snapshot, configured=configured, result_count=count) == status
    disclosure = empty_news_disclosure_from_stored(
        {"news_search_status": status, "news_result_count": None, "news_evidence_present": False},
        {},
        "en",
    )
    if status not in {"unconfigured", "results"}:
        assert "channel is configured" not in disclosure


def _patched_pipeline_method(name, **namespace):
    root = Path(__file__).resolve().parent.parent
    source = patch_pipeline((root / "src/core/pipeline.py").read_text())
    method = next(
        node for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == name
    )
    namespace.update(
        Dict=Dict, List=List, Optional=Optional, Tuple=Tuple, SearchResponse=SearchResponse,
        combine_report_news_context=combine_report_news_context,
    )
    namespace.setdefault("scheduled_news_search_only", lambda: False)
    exec(compile(ast.Module(body=[method], type_ignores=[]), "patched-pipeline", "exec"), namespace)
    return namespace[method.name]


def test_railway_gate_prefers_public_ticker_and_finnhub_links(monkeypatch):
    finnhub = Mock(return_value=None)
    web = Mock(return_value="web evidence")
    monkeypatch.setitem(
        sys.modules, "src.services.codex_news",
        SimpleNamespace(get_report_news_context=web),
    )
    load = _patched_pipeline_method(
        "_load_report_intelligence_context",
        get_finnhub_company_news_context=finnhub,
    )
    instance = SimpleNamespace(config=SimpleNamespace(), _load_persisted_intelligence_context=Mock())
    symbol = dict(code="AAPL", stock_name="Apple", market="us")

    def local_ticker(**kwargs):
        kwargs["symbol_links"].add(_OBSERVED)
        return "local stock evidence"

    instance._load_persisted_intelligence_context.side_effect = local_ticker
    assert load(instance, **symbol)[0] == "local stock evidence"
    finnhub.assert_not_called()
    web.assert_not_called()

    instance._load_persisted_intelligence_context.side_effect = None
    instance._load_persisted_intelligence_context.return_value = "broad market news"
    load(instance, **symbol, has_ticker_news=True)
    finnhub.assert_not_called()
    web.assert_not_called()

    finnhub.return_value = "Finnhub stock news"
    assert "Finnhub stock news" in load(instance, **symbol)[0]
    finnhub.assert_called_once()
    web.assert_not_called()

    finnhub.return_value = None
    assert "web evidence" in load(instance, **symbol)[0]
    web.assert_called_once()


@pytest.mark.parametrize(
    ("ticker_rss", "web_kind", "finnhub", "search_available", "fallback_configured", "expected_calls"),
    [
        (True, None, None, True, True, ["local"]),
        (False, "confirmed", None, True, True, ["local", "web"]),
        (False, LINK_ONLY, None, True, True, ["local", "web", "finnhub"]),
        (False, LINK_ONLY, "structured", True, True, ["local", "web", "finnhub"]),
        (False, None, "structured", True, True, ["local", "web", "finnhub"]),
        (False, None, None, True, True, ["local", "web", "finnhub", "tavily"]),
        (False, None, None, True, False, ["local", "web", "finnhub", "tavily"]),
        (False, None, None, False, False, ["local", "web", "finnhub"]),
    ],
)
def test_railway_us_legacy_news_limits_tavily_to_last_resort(
    monkeypatch, ticker_rss, web_kind, finnhub, search_available, fallback_configured, expected_calls,
):
    callbacks = Mock()

    def local(**kwargs):
        if ticker_rss:
            kwargs["symbol_links"].add(_OBSERVED)
        return "Existing RSS section"

    callbacks.local.side_effect = local
    web_context = (
        f"## Codex 网页新闻（AAPL/AAPL）\n1. Apple earnings story\n"
        f"   来源：{_OPEN_ONLY}\n   核验：{web_kind}"
        if web_kind else None
    )
    callbacks.web.return_value = web_context
    callbacks.finnhub.return_value = finnhub
    fallback = SimpleNamespace(success=True, results=[object()]) if fallback_configured else None
    callbacks.tavily.return_value = fallback
    monkeypatch.setitem(sys.modules, "src.services.codex_news", SimpleNamespace(get_report_news_context=callbacks.web))
    collect = _patched_pipeline_method(
        "_search_legacy_report_news",
        get_finnhub_company_news_context=callbacks.finnhub,
        report_news_context_for_analysis=report_news_context_for_analysis,
        is_us_stock_code=lambda symbol: symbol == "AAPL",
    )
    search = SimpleNamespace(
        search_report_tavily_fallback=callbacks.tavily,
        search_comprehensive_intel=Mock(),
    )
    instance = SimpleNamespace(config=object(), search_service=search, _load_persisted_intelligence_context=callbacks.local)

    results, context, sources = collect(
        instance, code="AAPL", stock_name="Apple", market="us", is_index=False, search_available=search_available,
    )
    assert [entry[0] for entry in callbacks.mock_calls] == expected_calls
    assert "Existing RSS section" in context
    assert "Local intelligence" in sources
    assert results == ({"latest_news": fallback} if "tavily" in expected_calls and fallback else None)
    search.search_comprehensive_intel.assert_not_called()
    if "tavily" in expected_calls:
        assert callbacks.tavily.call_args_list == [call("AAPL", "Apple")]
    if web_kind:
        assert _OPEN_ONLY in context
        if web_kind == LINK_ONLY:
            assert _OPEN_ONLY not in (report_news_context_for_analysis(context) or "")
            assert "Codex Web" not in sources


@pytest.mark.parametrize("yahoo_available", [True, False])
def test_railway_scheduled_legacy_news_uses_codex_then_public_issuer_sources(monkeypatch, yahoo_available):
    callbacks = Mock()
    callbacks.local.return_value = "Broad market RSS"
    callbacks.web.return_value = None
    callbacks.yahoo.return_value = "Dated Yahoo issuer news" if yahoo_available else None
    monkeypatch.setitem(sys.modules, "src.services.codex_news", SimpleNamespace(get_report_news_context=callbacks.web))
    collect = _patched_pipeline_method(
        "_search_legacy_report_news",
        get_finnhub_company_news_context=callbacks.finnhub,
        get_yahoo_issuer_news_context=callbacks.yahoo,
        report_news_context_for_analysis=report_news_context_for_analysis,
        scheduled_news_search_only=lambda: True,
        is_us_stock_code=lambda symbol: symbol == "AAPL",
    )
    instance = SimpleNamespace(
        config=object(),
        search_service=SimpleNamespace(search_stock_news=callbacks.public, search_report_tavily_fallback=callbacks.tavily),
        _load_persisted_intelligence_context=callbacks.local,
    )
    results, context, sources = collect(
        instance, code="AAPL", stock_name="Apple", market="us", is_index=False, search_available=True,
    )
    if yahoo_available:
        assert results is None
        assert "Dated Yahoo issuer news" in context
        assert "Yahoo Finance RSS" in sources
        assert [entry[0] for entry in callbacks.mock_calls] == ["local", "web", "yahoo"]
    else:
        assert [entry[0] for entry in callbacks.mock_calls] == ["local", "web", "yahoo", "public"]
        callbacks.public.assert_called_once_with("AAPL", "Apple", max_results=3, _after_codex=True)
        assert results == {"latest_news": callbacks.public.return_value}
    callbacks.finnhub.assert_not_called()
    callbacks.tavily.assert_not_called()


@pytest.mark.parametrize(("code", "market", "is_index"), [("600519", "cn", False), ("^GSPC", "us", True)])
def test_railway_legacy_news_preserves_other_markets_and_indexes(code, market, is_index):
    collect = _patched_pipeline_method(
        "_search_legacy_report_news",
        is_us_stock_code=lambda symbol: False,
        logger=Mock(),
    )
    search = SimpleNamespace(search_comprehensive_intel=Mock(return_value={}), search_report_tavily_fallback=Mock())
    instance = SimpleNamespace(
        search_service=search,
        _load_report_intelligence_context=Mock(return_value=("Original supplement", [])),
    )
    assert collect(
        instance, code=code, stock_name="Name", market=market, is_index=is_index, search_available=True,
    ) == ({}, "Original supplement", [])
    search.search_comprehensive_intel.assert_called_once_with(
        stock_code="" if is_index else code, stock_name="Name", max_searches=5,
    )
    search.search_report_tavily_fallback.assert_not_called()
