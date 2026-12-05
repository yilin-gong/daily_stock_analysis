"""U.S. review text and archived structured data use one dated sector snapshot."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src import market_analyzer
from src.core.market_profile import get_profile
from src.core.market_review import _render_market_review_payload_markdown
from src.core.market_strategy import get_market_strategy_blueprint
from src.market_analyzer import MarketAnalyzer, MarketOverview
from src.search_service import SearchResult


def _analyzer(region, language):
    analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
    analyzer.config = SimpleNamespace(report_language=language, market_review_color_scheme="green_up")
    analyzer.search_service = None
    analyzer.analyzer = None
    analyzer.profile = get_profile(region)
    analyzer.strategy = get_market_strategy_blueprint(region)
    analyzer.region = region
    return analyzer


@pytest.mark.parametrize("language", ["zh", "en"])
def test_new_us_review_uses_one_dated_sector_snapshot_for_prompt_report_and_archive(monkeypatch, language):
    analyzer = _analyzer("us", language)
    source = "https://finance.yahoo.com/quote/XLE/history/"
    price = {
        "market": "us", "as_of_date": "2026-12-04", "previous_session_date": "2026-12-03",
        "status": "partial", "provider": "yfinance", "missing_symbols": ["XLK"],
        "sectors": [{"sector_id": "energy", "name": "Energy", "symbol": "XLE", "status": "available",
                     "as_of_date": "2026-12-04", "change_pct": 1.25, "provider": "yfinance",
                     "price_source_url": source}],
    }
    get_prices = Mock(return_value=price)
    monkeypatch.setattr(market_analyzer, "get_us_sector_snapshot", get_prices)
    monkeypatch.setattr(market_analyzer, "schedule_us_sector_news_refresh", lambda: None)
    get_news = Mock(return_value=price)
    monkeypatch.setattr(market_analyzer, "add_us_sector_news", get_news)
    monkeypatch.setattr(analyzer, "_get_main_indices", lambda: [])
    news = SearchResult("Energy story", "", "https://www.reuters.com/business/energy/example/",
                        "Reuters", published_date="2026-12-04", publisher_published_at="2026-12-04T14:00:00-05:00")
    monkeypatch.setattr(analyzer, "search_market_news", lambda: [news])
    monkeypatch.setattr(analyzer, "_merge_persisted_market_intelligence", lambda items: items)
    monkeypatch.setattr(analyzer, "generate_market_review", lambda overview, articles: "## Market review\n\n### Overview\n\nSummary.")
    result = analyzer.run_daily_review_with_snapshot()
    get_prices.assert_called_once_with()
    tagged_news = get_news.call_args.kwargs["report_news"][0]
    assert tagged_news["source_metadata_verified"] is True
    assert tagged_news["published_date"] == "2026-12-04T14:00:00-05:00"
    assert "+1.25%" in analyzer._build_review_prompt(result.overview, [news])
    assert result.structured_payload["us_sector_snapshot"] == price
    for body in (result.report, _render_market_review_payload_markdown(result.structured_payload)):
        assert body.count("XLE") >= 1
        assert body.count("+1.25%") == 1
        assert source in body
        assert "2026-12-03" in body and "2026-12-04" in body


def test_archived_review_without_sector_snapshot_keeps_original_content(monkeypatch):
    analyzer = _analyzer("us", "zh")
    monkeypatch.setattr(market_analyzer, "get_us_sector_snapshot", Mock(side_effect=AssertionError("unexpected live price")))
    overview = MarketOverview(date="2026-05-15")
    payload = analyzer.build_market_review_payload(overview, [], "## 复盘\n\n### 指数\n\n原始记录。")
    assert "us_sector_snapshot" not in payload
    assert "原始记录" in _render_market_review_payload_markdown(payload)


def test_cn_market_keeps_native_industry_and_theme_rankings(monkeypatch):
    analyzer = _analyzer("cn", "zh")
    get_prices = Mock()
    monkeypatch.setattr(market_analyzer, "get_us_sector_snapshot", get_prices)
    monkeypatch.setattr(analyzer, "_get_main_indices", lambda: [])
    monkeypatch.setattr(analyzer, "_get_market_statistics", lambda _: None)
    sector, concepts = Mock(), Mock()
    monkeypatch.setattr(analyzer, "_get_sector_rankings", sector)
    monkeypatch.setattr(analyzer, "_get_concept_rankings", concepts)
    overview = analyzer.get_market_overview()
    sector.assert_called_once_with(overview)
    concepts.assert_called_once_with(overview)
    get_prices.assert_not_called()
