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
    "api/v1/endpoints/analysis.py",
    "api/v1/endpoints/history.py",
    "api/v1/schemas/data_capability.py",
    "api/v1/schemas/history.py",
    "api/v1/schemas/portfolio.py",
    "api/v1/schemas/stocks.py",
    "data_provider/alphavantage_fetcher.py",
    "data_provider/base.py",
    "data_provider/finnhub_fetcher.py",
    "data_provider/realtime_types.py",
    "data_provider/us_index_mapping.py",
    "data_provider/yfinance_fetcher.py",
    "src/analysis_context_pack_overview.py",
    "src/core/pipeline.py",
    "src/repositories/portfolio_repo.py",
    "src/services/alpaca_volume_data.py",
    "src/services/analysis_context_builder.py",
    "src/services/data_capability_service.py",
    "src/services/data_center_observations.py",
    "src/services/finnhub_news.py",
    "src/services/history_service.py",
    "src/services/portfolio_market_quotes.py",
    "src/services/portfolio_sectors.py",
    "src/services/portfolio_service.py",
    "src/services/portfolio_risk_service.py",
    "src/services/report_news_evidence.py",
    "src/services/decision_signal_outcome_service.py",
    "src/services/decision_signal_us_prices.py",
    "src/services/run_diagnostics.py",
    "src/services/run_flow.py",
    "src/services/us_earnings_calendar.py",
    "src/services/us_public_earnings.py",
    "src/services/us_volume_profile.py",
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
