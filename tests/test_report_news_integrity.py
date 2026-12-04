"""Report news provenance and fallback regressions."""

import ast
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import List, Optional, Tuple
from unittest.mock import Mock

import pytest

from railway import codex_news
from railway.patch_codex_news import patch_pipeline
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


def test_open_only_codex_results_are_display_only_and_excluded_from_success(monkeypatch):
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


def test_railway_gate_prefers_public_ticker_and_finnhub_links(monkeypatch):
    root = Path(__file__).resolve().parent.parent
    source = patch_pipeline((root / "src/core/pipeline.py").read_text())
    method = next(
        node for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == "_load_report_intelligence_context"
    )
    finnhub = Mock(return_value=None)
    web = Mock(return_value="web evidence")
    monkeypatch.setitem(
        sys.modules, "src.services.codex_news",
        SimpleNamespace(get_report_news_context=web),
    )
    namespace = dict(
        List=List, Optional=Optional, Tuple=Tuple,
        combine_report_news_context=combine_report_news_context,
        get_finnhub_company_news_context=finnhub,
    )
    exec(compile(ast.Module(body=[method], type_ignores=[]), "patched-pipeline", "exec"), namespace)
    load = namespace[method.name]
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
