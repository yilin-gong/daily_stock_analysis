# -*- coding: utf-8 -*-
"""Regression tests for optional pipeline service degradation logs."""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.core.pipeline import StockAnalysisPipeline


def _make_config() -> SimpleNamespace:
    return SimpleNamespace(
        max_workers=2,
        save_context_snapshot=False,
        bocha_api_keys=[],
        tavily_api_keys=[],
        brave_api_keys=[],
        serpapi_keys=[],
        minimax_api_keys=[],
        searxng_base_urls=[],
        searxng_public_instances_enabled=False,
        news_max_age_days=7,
        news_strategy_profile="short",
        enable_realtime_quote=False,
        realtime_source_priority=[],
        enable_chip_distribution=False,
        social_sentiment_api_key="",
        social_sentiment_api_url="https://example.invalid/social",
    )


def _build_pipeline(config: SimpleNamespace) -> StockAnalysisPipeline:
    with patch("src.core.pipeline.get_db", return_value=MagicMock()), \
         patch("src.core.pipeline.DataFetcherManager", return_value=MagicMock()), \
         patch("src.core.pipeline.StockTrendAnalyzer", return_value=MagicMock()), \
         patch("src.core.pipeline.GeminiAnalyzer", return_value=MagicMock()), \
         patch("src.core.pipeline.NotificationService", return_value=MagicMock()):
        return StockAnalysisPipeline(config=config)


def test_search_service_init_failure_logs_traceback_and_failure_state(caplog):
    config = _make_config()
    social_service = MagicMock()
    social_service.is_available = False

    with patch("src.core.pipeline.SearchService", side_effect=RuntimeError("search init boom")), \
         patch("src.core.pipeline.SocialSentimentService", return_value=social_service), \
         caplog.at_level(logging.WARNING, logger="src.core.pipeline"):
        pipeline = _build_pipeline(config)

    assert pipeline.search_service is None

    init_failure_records = [
        record for record in caplog.records if "搜索服务初始化失败，将以无搜索模式运行" in record.message
    ]
    assert len(init_failure_records) == 1
    assert init_failure_records[0].exc_info is not None
    assert "搜索服务未启用（初始化失败或依赖缺失）" in caplog.text
    assert "搜索服务未启用（未配置搜索能力）" not in caplog.text


def test_social_sentiment_init_failure_logs_traceback(caplog):
    config = _make_config()
    search_service = MagicMock()
    search_service.is_available = False

    with patch("src.core.pipeline.SearchService", return_value=search_service), \
         patch("src.core.pipeline.SocialSentimentService", side_effect=RuntimeError("social init boom")), \
         caplog.at_level(logging.WARNING, logger="src.core.pipeline"):
        pipeline = _build_pipeline(config)

    assert pipeline.social_sentiment_service is None

    init_failure_records = [
        record for record in caplog.records if "社交舆情服务初始化失败，将跳过舆情分析" in record.message
    ]
    assert len(init_failure_records) == 1
    assert init_failure_records[0].exc_info is not None


def test_emit_progress_logs_context_when_callback_fails(caplog):
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.query_id = "query-123"

    def _fail_callback(progress, message):
        raise RuntimeError(f"cannot send {progress}:{message}")

    pipeline.progress_callback = _fail_callback

    with caplog.at_level(logging.WARNING, logger="src.core.pipeline"):
        pipeline._emit_progress(55, "fetching news")

    records = [record for record in caplog.records if "progress callback failed" in record.message]
    assert len(records) == 1
    record = records[0]
    assert "progress=55" in record.message
    assert "message='fetching news'" in record.message
    assert "query_id=query-123" in record.message
    assert record.progress == 55
    assert record.progress_message == "fetching news"
    assert record.query_id == "query-123"


def test_analyze_stock_runs_fundamental_and_news_in_parallel_with_contextvars():
    import threading
    from src.enums import ReportType
    from src.services.run_diagnostics import (
        activate_run_diagnostic_context,
        current_diagnostic_snapshot,
        record_provider_run,
        reset_run_diagnostic_context,
    )

    config = _make_config()
    config.enable_realtime_quote = False
    config.enable_chip_distribution = False
    config.agent_mode = False
    config.agent_skills = []
    config.report_language = "zh"
    config.fundamental_stage_timeout_seconds = 5.0

    with patch("src.core.pipeline.SearchService", return_value=SimpleNamespace(is_available=False)), \
         patch("src.core.pipeline.SocialSentimentService", return_value=SimpleNamespace(is_available=False)):
        pipeline = _build_pipeline(config)

    pipeline.query_source = "web"
    pipeline.analysis_skills = []
    pipeline.fetcher_manager.get_stock_name.return_value = "Apple"
    pipeline.fetcher_manager.get_chip_distribution.return_value = None
    pipeline.db.get_data_range.return_value = []
    pipeline.db.get_analysis_context.return_value = None
    pipeline._load_daily_market_context = MagicMock(return_value=None)
    pipeline._attach_belong_boards_to_fundamental_context = lambda _code, ctx: ctx
    pipeline._build_market_structure_context = MagicMock(return_value=None)
    pipeline._get_analysis_context_with_market_fallback = MagicMock(return_value={
        "code": "AAPL", "date": "2026-12-07", "today": {"close": 220.0},
    })
    pipeline._attach_stock_move_peers = MagicMock(return_value=None)
    pipeline.analyzer.analyze.return_value = None

    fundamental_started = threading.Event()
    news_started = threading.Event()

    def fake_fundamental(*_args, **_kwargs):
        fundamental_started.set()
        assert news_started.wait(timeout=2.0), "news search should overlap with fundamental fetch"
        record_provider_run(data_type="fundamental", provider="yfinance", operation="fundamental", success=True, record_count=1)
        return {"market": "us", "capital_flow": {"status": "not_supported", "data": {}}, "source_chain": [], "coverage": {}}

    def fake_news(**_kwargs):
        news_started.set()
        assert fundamental_started.wait(timeout=2.0), "fundamental fetch should overlap with news search"
        record_provider_run(data_type="news_search", provider="codex_web", operation="search_stock_news", success=True, record_count=1)
        return None, None, []

    pipeline.fetcher_manager.get_fundamental_context.side_effect = fake_fundamental
    pipeline._search_legacy_report_news = fake_news

    token = activate_run_diagnostic_context(trace_id="parallel-trace", stock_code="AAPL")
    try:
        pipeline.analyze_stock("AAPL", ReportType.SIMPLE, query_id="q-parallel")
        snapshot = current_diagnostic_snapshot()
    finally:
        reset_run_diagnostic_context(token)

    assert fundamental_started.is_set() and news_started.is_set()
    recorded = {(item["data_type"], item["provider"]) for item in snapshot["provider_runs"]}
    assert ("fundamental", "yfinance") in recorded
    assert ("news_search", "codex_web") in recorded

