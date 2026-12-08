"""Package the pinned Railway overlay and the built Web frontend."""

import argparse
import filecmp
import json
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

ASSET_MANIFEST = "web-assets.json"
VERSIONED_ASSET = re.compile(r"[\w.-]+-[\w-]{8,}\.(?:js|mjs|css|woff2?|ttf|svg|png|webp|avif|jpe?g|gif|ico)")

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
    "us_momentum_6_1.yaml",
    "us_near_52w_high.yaml",
    "us_volume_breakout_20d.yaml",
    "us_low_volatility_63d.yaml",
)
WATCHLIST_SOURCES = {
    "watchlist_app.py": "api/app.py",
    "watchlist_stocks.py": "api/v1/endpoints/stocks.py",
    "watchlist_quotes.py": "src/services/watchlist_quotes.py",
}
REPAIR_SOURCES = (
    "THIRD_PARTY_NOTICES.md",
    "main.py",
    "api/v1/endpoints/agent.py",
    "api/v1/endpoints/alerts.py",
    "api/v1/endpoints/analysis.py",
    "api/v1/endpoints/backtest.py",
    "api/v1/endpoints/history.py",
    "api/v1/endpoints/intelligence.py",
    "api/v1/endpoints/stock_earnings.py",
    "api/v1/endpoints/stock_market_structure.py",
    "api/v1/endpoints/stock_valuation.py",
    "api/v1/endpoints/home_attention.py",
    "api/v1/endpoints/market.py",
    "api/v1/endpoints/portfolio.py",
    "api/v1/endpoints/screening.py",
    "api/v1/endpoints/usage.py",
    "api/v1/router.py",
    "api/v1/schemas/alerts.py",
    "api/v1/schemas/analysis.py",
    "api/v1/schemas/backtest.py",
    "api/v1/schemas/data_capability.py",
    "api/v1/schemas/decision_signals.py",
    "api/v1/schemas/history.py",
    "api/v1/schemas/intelligence.py",
    "api/v1/schemas/stock_earnings.py",
    "api/v1/schemas/stock_valuation.py",
    "api/v1/schemas/tradytics_market_structure.py",
    "api/v1/schemas/home_attention.py",
    "api/v1/schemas/market.py",
    "api/v1/schemas/operating_book_valuation.py",
    "api/v1/schemas/portfolio.py",
    "api/v1/schemas/screening_scorecard.py",
    "api/v1/schemas/stocks.py",
    "api/v1/schemas/usage.py",
    "scripts/refresh_us_earnings_snapshots.py",
    "scripts/supplement_us_periodic_filings.py",
    "data_provider/alphavantage_fetcher.py",
    "data_provider/base.py",
    "data_provider/finnhub_fetcher.py",
    "data_provider/realtime_types.py",
    "data_provider/us_index_mapping.py",
    "data_provider/yfinance_fetcher.py",
    "src/agent/agent_backend.py",
    "src/agent/agents/base_agent.py",
    "src/agent/chat_executor.py",
    "src/agent/events.py",
    "src/agent/executor.py",
    "src/agent/llm_adapter.py",
    "src/agent/memory.py",
    "src/agent/news_evidence.py",
    "src/agent/litellm_route_resolution.py",
    "src/agent/orchestrator.py",
    "src/agent/research.py",
    "src/agent/runner.py",
    "src/agent/tools/search_tools.py",
    "src/agent/tools/data_tools.py",
    "src/analysis_context_pack_overview.py",
    "src/analyzer.py",
    "src/config.py",
    "src/core/backtest_engine.py",
    "src/core/backtest_sample_risk.py",
    "src/core/config_manager.py",
    "src/core/config_registry.py",
    "src/core/market_review.py",
    "src/core/market_review_runtime.py",
    "src/core/pipeline.py",
    "src/core/trading_calendar.py",
    "src/llm/errors.py",
    "src/core/market_profile.py",
    "src/market_analyzer.py",
    "src/notification.py",
    "src/report_language.py",
    "src/repositories/alert_repo.py",
    "src/repositories/backtest_repo.py",
    "src/repositories/decision_signal_outcome_repo.py",
    "src/repositories/decision_signal_repo.py",
    "src/repositories/intelligence_repo.py",
    "src/repositories/portfolio_repo.py",
    "src/repositories/skill_opinion_outcome_repo.py",
    "src/repositories/stock_repo.py",
    "src/scheduler.py",
    "src/schemas/decision_action.py",
    "src/search_service.py",
    "src/services/alert_service.py",
    "src/services/alert_indicators.py",
    "src/services/alert_worker.py",
    "src/services/alpaca_volume_data.py",
    "src/services/analysis_context_builder.py",
    "src/services/analysis_service.py",
    "src/services/backtest_outcome_scope.py",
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
    "src/services/forecast_backtest.py",
    "src/services/generation_backend_status_service.py",
    "src/services/history_comparison_service.py",
    "src/services/history_service.py",
    "src/services/market_review_history.py",
    "src/services/home_attention.py",
    "src/services/home_daily_backfill.py",
    "src/services/home_daily_evidence.py",
    "src/services/home_key_dates.py",
    "src/services/intelligence_service.py",
    "src/services/market_hotspot_service.py",
    "src/services/market_structure_service.py",
    "src/services/operating_book_history.py",
    "src/services/operating_book_math.py",
    "src/services/operating_book_prices.py",
    "src/services/operating_book_valuation.py",
    "src/services/news_article_metadata.py",
    "src/services/portfolio_alerts.py",
    "src/services/portfolio_holding_advice.py",
    "src/services/portfolio_market_quotes.py",
    "src/services/portfolio_risk_service.py",
    "src/services/portfolio_sector_pnl.py",
    "src/services/portfolio_sectors.py",
    "src/services/portfolio_service.py",
    "src/services/portfolio_signal_service.py",
    "src/services/report_chart_price_cache.py",
    "src/services/report_hourly_chart.py",
    "src/services/report_momentum_indicators.py",
    "src/services/report_news_evidence.py",
    "src/services/report_market_background.py",
    "src/services/report_review_continuity.py",
    "src/services/report_renderer.py",
    "src/services/report_technical_chart.py",
    "src/services/run_diagnostics.py",
    "src/services/run_flow.py",
    "src/services/runtime_scheduler.py",
    "src/services/us_session_scheduler.py",
    "src/services/screening_scorecard.py",
    "src/services/screening_funnel_service.py",
    "src/services/screening_service.py",
    "src/services/screening/filter.py",
    "src/services/screening/models.py",
    "src/services/screening/pipeline.py",
    "src/services/screening/scorer.py",
    "src/services/screening/snapshot_signals.py",
    "src/services/screening/strategy.py",
    "src/services/screening_scorecard_prices.py",
    "src/services/skill_opinion_outcome_service.py",
    "src/services/stock_daily_window_resolver.py",
    "src/services/stock_move_comparisons.py",
    "src/services/stock_move_explanation.py",
    "src/services/stock_move_report.py",
    "src/services/stock_profile_service.py",
    "src/services/stock_valuation.py",
    "src/services/system_config_service.py",
    "src/services/task_queue.py",
    "src/services/tavily_daily_budget.py",
    "src/services/tradytics_client.py",
    "src/services/unusual_whales_social.py",
    "src/services/wallstreetcn_news.py",
    "src/services/us_analyst_price_targets.py",
    "src/services/us_bea_calendar.py",
    "src/services/us_earnings_calendar.py",
    "src/services/us_earnings_results.py",
    "src/services/us_tradytics_earnings.py",
    "src/services/us_tradytics_market_structure.py",
    "src/services/us_tradytics_report_context.py",
    "src/services/stock_earnings_guidance.py",
    "src/services/us_historical_issuer_guidance.json",
    "src/services/stock_earnings_history.py",
    "src/services/stock_earnings_expectations.py",
    "src/services/stock_earnings_forecast.py",
    "src/services/us_dated_earnings_consensus.json",
    "src/services/us_historical_earnings_consensus.py",
    "src/services/us_historical_earnings_consensus.json",
    "src/services/us_eps_surprises.py",
    "src/services/us_eps_surprise_snapshots.json",
    "src/services/us_alpha_vantage_earnings_estimates.py",
    "src/services/us_finnhub_earnings_estimates.py",
    "src/services/us_yahoo_earnings_estimates.py",
    "src/services/us_issuer_quarter_releases.py",
    "src/services/us_forecast_window.py",
    "src/services/us_issuer_quarter_releases.json",
    "src/services/us_foreign_issuer_results.py",
    "src/services/us_foreign_issuer_quarter_snapshots.json",
    "src/services/us_additional_issuer_results.py",
    "src/services/us_periodic_inline.py",
    "src/services/us_earnings_funds.json.gz",
    "src/services/us_earnings_exhibit_eps.py",
    "src/services/us_earnings_exhibit_eps.json",
    "src/services/us_earnings_calls.py",
    "src/services/us_filing_source.py",
    "src/services/us_filing_tickers.json",
    "src/services/us_earnings_call_snapshots.json",
    "src/services/us_public_call_materials.py",
    "src/services/us_quarterly_earnings.py",
    "src/services/us_fomc_calendar.py",
    "src/services/us_hearing_calendar.py",
    "src/services/us_key_date_results.py",
    "src/services/us_macro_calendar.py",
    "src/services/us_public_earnings.py",
    "src/services/us_sector_news.py",
    "src/services/us_sector_snapshot.py",
    "src/services/us_volume_profile.py",
    "src/services/us_volume_profile_evidence.py",
    "src/services/us_valuation_inputs.py",
    "src/services/us_valuation_math.py",
    "src/services/volume_supertrend.py",
    "src/services/watchlist_service.py",
    "src/services/watchlist_extended_quotes.py",
    "src/services/us_chart_archive.py",
    "src/services/us_session_chart.py",
    "src/services/yahoo_issuer_news.py",
    "src/storage.py",
    "src/utils/data_processing.py",
    "src/utils/sniper_points.py",
    "templates/report_markdown.j2",
)


def _native_assets(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.is_file() and VERSIONED_ASSET.fullmatch(p.name))


def _include_previous_assets(previous: Path, target: Path) -> None:
    assets = previous / "web-static" / "assets"
    manifest = previous / ASSET_MANIFEST
    names = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else _native_assets(assets)
    if not isinstance(names, list) or not names:
        raise ValueError(f"No versioned Web assets found in {previous}")
    for name in names:
        if not isinstance(name, str) or not VERSIONED_ASSET.fullmatch(name):
            raise ValueError(f"Invalid Web asset in {manifest}: {name!r}")
        source = assets / name
        dest = target / name
        if dest.exists():
            if not filecmp.cmp(source, dest, shallow=False):
                raise ValueError(f"Conflicting content for Web asset {name}")
        else:
            shutil.copyfile(source, dest)


def package_release(destination: Path, previous_releases: tuple[Path, ...] = ()) -> None:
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
        snapshot_dir = Path("resources/us_earnings/filings")
        shutil.copytree(repo / snapshot_dir, staging / "repairs" / snapshot_dir)
        shutil.copytree(frontend, staging / "web-static")
        assets = staging / "web-static" / "assets"
        # Record this build before merging earlier chunks so retention is bounded.
        (staging / ASSET_MANIFEST).write_text(json.dumps(_native_assets(assets)) + "\n", encoding="utf-8")
        for previous in previous_releases:
            _include_previous_assets(previous, assets)
        staging.rename(destination)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--previous-release", type=Path, action="append", default=[],
                        help="Include the hashed assets of an earlier release for open browser tabs. Repeatable.")
    args = parser.parse_args()
    package_release(args.output.resolve(), tuple(args.previous_release))
    print(f"Railway deployment context ready at {args.output.resolve()}")


if __name__ == "__main__":
    main()
