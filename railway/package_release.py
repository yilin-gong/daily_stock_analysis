"""Package the pinned Railway overlay and the built Web frontend."""

import argparse
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory


RAILWAY_FILES = (
    "Dockerfile",
    "railway.toml",
    "railway_start.py",
    "codex_ask.py",
    "codex_news.py",
    "patch_codex_ask.py",
    "patch_codex_model.py",
    "patch_codex_news.py",
    "patch_codex_usage.py",
    "patch_report_news.py",
    "patch_us_screening.py",
    "report_news.py",
    "screening_us_snapshot.py",
    "us_momentum_liquidity.yaml",
)
WATCHLIST_SOURCES = {
    "watchlist_app.py": "api/app.py",
    "watchlist_stocks.py": "api/v1/endpoints/stocks.py",
    "watchlist_quotes.py": "src/services/watchlist_quotes.py",
}
REPAIR_SOURCES = (
    "api/v1/endpoints/agent.py",
    "api/v1/endpoints/alerts.py",
    "api/v1/endpoints/analysis.py",
    "api/v1/endpoints/backtest.py",
    "api/v1/endpoints/history.py",
    "api/v1/endpoints/portfolio.py",
    "api/v1/endpoints/usage.py",
    "api/v1/schemas/alerts.py",
    "api/v1/schemas/data_capability.py",
    "api/v1/schemas/decision_signals.py",
    "api/v1/schemas/history.py",
    "api/v1/schemas/portfolio.py",
    "api/v1/schemas/stocks.py",
    "api/v1/schemas/usage.py",
    "data_provider/alphavantage_fetcher.py",
    "data_provider/base.py",
    "data_provider/finnhub_fetcher.py",
    "data_provider/realtime_types.py",
    "data_provider/us_index_mapping.py",
    "data_provider/yfinance_fetcher.py",
    "src/agent/agent_backend.py",
    "src/agent/agents/base_agent.py",
    "src/agent/chat_executor.py",
    "src/agent/executor.py",
    "src/agent/llm_adapter.py",
    "src/agent/memory.py",
    "src/agent/news_evidence.py",
    "src/agent/orchestrator.py",
    "src/agent/research.py",
    "src/agent/runner.py",
    "src/agent/tools/search_tools.py",
    "src/analysis_context_pack_overview.py",
    "src/analyzer.py",
    "src/config.py",
    "src/core/backtest_engine.py",
    "src/core/config_registry.py",
    "src/core/market_review.py",
    "src/core/market_review_runtime.py",
    "src/core/pipeline.py",
    "src/core/trading_calendar.py",
    "src/llm/errors.py",
    "src/market_analyzer.py",
    "src/notification.py",
    "src/repositories/alert_repo.py",
    "src/repositories/backtest_repo.py",
    "src/repositories/decision_signal_repo.py",
    "src/repositories/portfolio_repo.py",
    "src/repositories/stock_repo.py",
    "src/scheduler.py",
    "src/schemas/decision_action.py",
    "src/search_service.py",
    "src/services/alert_service.py",
    "src/services/alert_worker.py",
    "src/services/alpaca_volume_data.py",
    "src/services/analysis_context_builder.py",
    "src/services/analysis_service.py",
    "src/services/backtest_service.py",
    "src/services/codex_web_search.py",
    "src/services/data_capability_service.py",
    "src/services/data_center_observations.py",
    "src/services/decision_signal_extractor.py",
    "src/services/decision_signal_outcome_service.py",
    "src/services/decision_signal_reassess_service.py",
    "src/services/decision_signal_service.py",
    "src/services/decision_signal_us_prices.py",
    "src/services/empty_news.py",
    "src/services/finnhub_news.py",
    "src/services/generation_backend_status_service.py",
    "src/services/history_comparison_service.py",
    "src/services/history_service.py",
    "src/services/intelligence_service.py",
    "src/services/news_article_metadata.py",
    "src/services/portfolio_alerts.py",
    "src/services/portfolio_holding_advice.py",
    "src/services/portfolio_market_quotes.py",
    "src/services/portfolio_risk_service.py",
    "src/services/portfolio_sectors.py",
    "src/services/portfolio_service.py",
    "src/services/portfolio_signal_service.py",
    "src/services/report_news_evidence.py",
    "src/services/run_diagnostics.py",
    "src/services/run_flow.py",
    "src/services/runtime_scheduler.py",
    "src/services/stock_daily_window_resolver.py",
    "src/services/stock_profile_service.py",
    "src/services/system_config_service.py",
    "src/services/tavily_daily_budget.py",
    "src/services/us_earnings_calendar.py",
    "src/services/us_public_earnings.py",
    "src/services/us_volume_profile.py",
    "src/storage.py",
)


def package_release(destination: Path) -> None:
    railway = Path(__file__).resolve().parent
    repo = railway.parent
    frontend = repo / "static"
    if not (frontend / "index.html").is_file() or not (frontend / "assets").is_dir():
        raise ValueError("Build the Web frontend before packaging the Railway release.")
    if destination.exists():
        raise FileExistsError(f"Choose a new output directory: {destination}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".dsa-package-") as temporary:
        staging = Path(temporary) / "release"
        staging.mkdir()
        for name in RAILWAY_FILES:
            shutil.copyfile(railway / name, staging / name)
        for name, source in WATCHLIST_SOURCES.items():
            shutil.copyfile(repo / source, staging / name)
        for name in REPAIR_SOURCES:
            target = staging / "repairs" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(repo / name, target)
        shutil.copytree(frontend, staging / "web-static")
        staging.rename(destination)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    package_release(args.output.resolve())
    print(f"Railway deployment context ready at {args.output.resolve()}")


if __name__ == "__main__":
    main()
