"""Live report composition and historical readers retain the same move evidence."""

from datetime import datetime
from unittest.mock import patch

import pytest

from api.v1.schemas.history import ReportDetails
from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote
from src.agent.executor import AgentExecutor, AgentResult
from src.agent.news_evidence import record_news_response
from src.analyzer import AnalysisResult
from src.enums import ReportType
from src.search_service import SearchResponse, SearchResult
from src.services.stock_move_report import format_report_move, historical_report_move
from tests.test_pipeline_market_phase_context import _make_pipeline


_REPORT_AT = datetime.fromisoformat("2026-12-04T13:15:00-05:00")
_NEWS = (
    "## 本地资讯证据池（Microsoft/MSFT）\n"
    "1. Microsoft announces an Azure expansion（Example / 2026-12-04T11:00:00-05:00）\n"
    "   来源：https://example.com/microsoft-azure-expansion\n"
    "2. Microsoft announces an acquisition（Another / 2026-12-04T16:30:00-05:00）\n"
    "   来源：https://example.com/after-close"
)


@pytest.mark.parametrize("saved_report_id", [7, 0])
def test_normal_pipeline_feeds_price_evidence_and_returns_details_without_requiring_a_saved_id(saved_report_id):
    pipeline = _make_pipeline()
    pipeline.config.enable_realtime_quote = True
    pipeline.config.report_language = "en"
    pipeline.db.save_analysis_history.return_value = saved_report_id
    pipeline.fetcher_manager.get_stock_name.return_value = "Microsoft"
    pipeline.fetcher_manager.get_realtime_quote.return_value = UnifiedRealtimeQuote(
        code="MSFT", name="Microsoft", source=RealtimeSource.YFINANCE, market="us", currency="USD",
        price=110, pre_close=100, change_pct=10, quote_date="2026-12-04", is_stale=False,
        provider_timestamp="2026-12-04T13:14:00-05:00",
    )
    pipeline.analyzer.analyze.return_value = AnalysisResult("MSFT", "Microsoft", 58, "Neutral", "Hold")

    def load_saved_issuer_news(*, code, stock_name, market, symbol_links):
        assert (code, stock_name, market) == ("MSFT", "Microsoft", "us")
        symbol_links.add("https://example.com/microsoft-azure-expansion")
        return _NEWS

    with (
        patch.object(pipeline, "_collect_us_volume_profile", return_value=None),
        patch.object(pipeline, "_load_persisted_intelligence_context", side_effect=load_saved_issuer_news),
        patch("src.services.report_technical_chart.capture_report_technical_chart", return_value=None),
    ):
        result = pipeline.analyze_stock("MSFT", ReportType.FULL, "why-move", current_time=_REPORT_AT)

    assert result is not None
    assert result.stock_move_explanation["basis"] == "session_quote"
    assert result.stock_move_explanation["change_pct"] == 10
    assert result.stock_move_explanation["status"] == "available"
    input_summary = pipeline.analyzer.analyze.call_args.kwargs["analysis_context_pack_summary"]
    assert "+10.00%" in input_summary and "Example" in input_summary
    assert "https://example.com/after-close" not in input_summary
    assert "https://example.com/microsoft-azure-expansion" in input_summary
    assert pipeline.db.save_analysis_history.call_args.kwargs["result"].stock_move_explanation == result.stock_move_explanation
    current = ReportDetails(raw_result=result.to_dict()).stock_move_explanation
    assert current is not None and current.change_pct == 10
    assert current.previous_close == 100 and current.observed_at.isoformat() == "2026-12-04T13:14:00-05:00"


def test_old_reader_uses_only_the_original_session_timestamp_and_news():
    snapshot = {
        "market_phase_summary": {
            "market": "us", "phase": "intraday", "market_local_time": _REPORT_AT.isoformat(),
            "session_date": "2026-12-04", "effective_daily_bar_date": "2026-12-03",
        },
        "realtime_quote_raw": {
            "code": "MSFT", "source": "yfinance", "market": "us", "currency": "USD", "is_stale": False,
            "quote_date": "2026-12-04", "provider_timestamp": "2026-12-04T13:14:00-05:00",
            "price": 95, "pre_close": 100,
        },
    }
    args = dict(code="MSFT", name="Microsoft", context_snapshot=snapshot, news_content=_NEWS)
    old = historical_report_move(raw_result={"report_language": "en"}, **args)
    assert old is not None and old["change_pct"] == -5
    assert "[Microsoft announces an Azure expansion](<https://example.com/microsoft-azure-expansion>)" in format_report_move(old, "en")
    assert historical_report_move(raw_result={"stock_move_explanation": None}, **args) is None
    del snapshot["realtime_quote_raw"]["provider_timestamp"]
    assert historical_report_move(raw_result={}, **args) is None


def test_agent_pipeline_uses_price_context_and_keeps_its_actual_search_evidence():
    from unittest.mock import MagicMock

    pipeline = _make_pipeline(agent_mode=True)
    pipeline.config.generation_backend = "litellm"
    pipeline.config.enable_realtime_quote = True
    pipeline.config.report_language = "en"
    pipeline._ensure_agent_history = MagicMock()
    pipeline.fetcher_manager.get_stock_name.return_value = "Microsoft"
    pipeline.fetcher_manager.get_realtime_quote.return_value = UnifiedRealtimeQuote(
        code="MSFT", name="Microsoft", source=RealtimeSource.YFINANCE, market="us", currency="USD",
        price=105, pre_close=100, quote_date="2026-12-04", is_stale=False,
        provider_timestamp="2026-12-04T13:14:00-05:00",
    )
    executor = MagicMock()
    article_url = "https://example.com/microsoft-cloud-plans"
    def run(message, *, context):
        prompt = AgentExecutor.__new__(AgentExecutor)._build_user_message(message, context)
        assert "+5.00%" in prompt
        record_news_response("MSFT", SearchResponse(
            "Microsoft Azure", [SearchResult(
                "Microsoft announces a cloud infrastructure plan", "", article_url, "Publisher",
                publisher_published_at="2026-12-04T11:30:00-05:00",
            )], "test-search",
        ))
        return AgentResult(success=True, model="test-agent", content="{}", dashboard={"stock_name": "Microsoft"})
    executor.run.side_effect = run
    with (
        patch.object(pipeline, "_collect_us_volume_profile", return_value=None),
        patch.object(pipeline, "_load_report_intelligence_context", return_value=(None, [])),
        patch("src.agent.factory.build_agent_executor", return_value=executor),
        patch("src.services.report_technical_chart.capture_report_technical_chart", return_value=None),
    ):
        result = pipeline.analyze_stock("MSFT", ReportType.FULL, "agent-move", current_time=_REPORT_AT)
    assert result is not None and result.stock_move_explanation["change_pct"] == 5
    assert result.stock_move_explanation["catalysts"][0]["url"] == article_url
