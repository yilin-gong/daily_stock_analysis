"""Homepage regular-session finality, price-basis and partial-coverage regressions."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from api.v1.schemas.home_attention import HomeAttentionCoverage
from src.config import Config
from src.core.trading_calendar import get_trading_session_close
from src.repositories.portfolio_repo import PortfolioRepository
from src.services import home_daily_backfill as refill
from src.services.home_attention import _Universe, _daily_events, _home_refresh_schedule, refresh_home_daily_coverage
from src.services.home_daily_evidence import read_home_daily_evidence
from src.services.portfolio_service import PortfolioService
from src.storage import DatabaseManager, StockDaily

NY = ZoneInfo("America/New_York")
SATURDAY = datetime(2026, 12, 5, 12, tzinfo=NY)
EARLY_FRIDAY = datetime(2026, 11, 27, 13, 10, tzinfo=NY)


@pytest.fixture
def store(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.touch()
    monkeypatch.setenv("ENV_FILE", str(env_file))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "home-evidence.sqlite"))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    monkeypatch.setattr(refill, "read_home_daily_windows", lambda *a, **k: refill.HomeDailyWindows())
    monkeypatch.setattr(refill, "schedule_home_daily_backfill", lambda *a, **k: pytest.fail("Unexpected network enqueue"))
    try:
        yield DatabaseManager.get_instance()
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def _local(db, code, dates, *, source="YfinanceFetcher", observed=None, missing_price=(), missing_volume=()):
    final_close = get_trading_session_close("us", dates[-1])
    observed = observed or (lambda day: final_close + timedelta(minutes=5))
    with db.get_session() as session:
        for index, day in enumerate(dates):
            session.add(StockDaily(
                code=code, date=day, data_source=source,
                close=None if day in missing_price else 120 if index == 20 else 95 if index == 19 else 100,
                volume=None if day in missing_volume else 300 if index == 20 else 100,
                updated_at=observed(day).astimezone().replace(tzinfo=None),
            ))
        session.commit()


def _window(dates, *, fetched_at=SATURDAY, status="available", source="yfinance_adjusted", missing_volume=()):
    return refill.HomeDailyWindow(
        source=source, fetched_at=fetched_at, volume_status=status,
        bars={
            day: refill.HomeDailyBar(
                120 if index == 20 else 95 if index == 19 else 100,
                None if day in missing_volume else 300 if index == 20 else 100,
            )
            for index, day in enumerate(dates)
        },
    )


def test_completed_rows_are_checked_against_their_own_close_without_mixing_adjusted_editions(store):
    dates = refill.home_daily_sessions(SATURDAY)
    _local(store, "AAPL", dates, observed=lambda day: get_trading_session_close("us", day) + timedelta(minutes=20))
    _local(store, "TSLA", dates[1:])

    rows = read_home_daily_evidence(store, ["AAPL", "TSLA"], now=SATURDAY).by_symbol

    # Every AAPL daily observation passed on its own, but its rolling series
    # lacks a single verified adjustment basis. TSLA genuinely lacks history.
    assert rows["AAPL"].latest_close
    assert rows["AAPL"].prices is None
    assert rows["AAPL"].reasons == ("incompatible_price_basis", "incompatible_volume_basis")
    assert rows["TSLA"].latest_close
    assert rows["TSLA"].reasons == ("insufficient_history", "missing_volume")


def test_early_close_uses_actual_exchange_timestamp_and_rejects_future_write(store):
    dates = refill.home_daily_sessions(EARLY_FRIDAY)
    assert dates[-1] == EARLY_FRIDAY.date()
    _local(store, "AAPL", dates, observed=lambda day: EARLY_FRIDAY - timedelta(minutes=12))
    _local(store, "MSFT", dates, observed=lambda day: EARLY_FRIDAY - timedelta(minutes=5))
    _local(store, "TSLA", dates, observed=lambda day: EARLY_FRIDAY + timedelta(minutes=5))

    result = read_home_daily_evidence(store, ["AAPL", "MSFT", "TSLA"], now=EARLY_FRIDAY)
    assert result.closed_at == EARLY_FRIDAY.replace(minute=0)
    assert result.by_symbol["AAPL"].reasons[0] == "incomplete_latest_close"
    assert result.by_symbol["TSLA"].reasons[0] == "missing_latest_close"
    assert result.by_symbol["MSFT"].prices is not None
    assert result.by_symbol["MSFT"].volumes is not None


@pytest.mark.parametrize("now", [EARLY_FRIDAY, datetime(2026, 12, 4, 15, 55, tzinfo=NY)])
def test_post_close_home_check_allows_the_provider_settlement_delay(now):
    exact_close = get_trading_session_close("us", now.date())
    assert _home_refresh_schedule(now)[1] == exact_close + timedelta(minutes=16)


def test_cached_split_free_yahoo_edition_can_reuse_matching_completed_local_volume(store, monkeypatch):
    dates = refill.home_daily_sessions(SATURDAY)
    prior = dates[6]
    _local(store, "AAPL", [prior])
    _local(store, "TSLA", [prior], source="LongbridgeFetcher")
    windows = {
        code: _window(dates, status="missing_volume", missing_volume=(prior,))
        for code in ("AAPL", "TSLA")
    }
    monkeypatch.setattr(refill, "read_home_daily_windows", lambda *a, **k: refill.HomeDailyWindows(windows))
    calls = []

    def schedule(db, codes, sessions, *, now):
        calls.append((codes, sessions, now))
        return True

    monkeypatch.setattr(refill, "schedule_home_daily_backfill", schedule)
    result = read_home_daily_evidence(store, ["AAPL", "TSLA"], now=SATURDAY, allow_backfill=True)
    assert result.by_symbol["AAPL"].volumes.values[6] == 100
    assert result.by_symbol["AAPL"].volumes.source == "yfinance_adjusted"
    assert result.by_symbol["TSLA"].prices is not None
    assert result.by_symbol["TSLA"].volumes is None
    assert result.by_symbol["TSLA"].reasons == ("incompatible_volume_basis",)
    assert result.refresh_pending
    assert calls == [(["TSLA"], dates, SATURDAY)]


def test_known_split_withholds_local_volume_but_trusted_adjusted_closes_still_work(store, monkeypatch):
    dates = refill.home_daily_sessions(SATURDAY)
    _local(store, "AAPL", dates)
    window = _window(dates, status="split_in_window")
    monkeypatch.setattr(
        refill, "read_home_daily_windows", lambda *a, **k: refill.HomeDailyWindows({"AAPL": window}),
    )
    events, coverage = _daily_events(store, _Universe({}, {"AAPL"}), SATURDAY)

    assert [event["kind"] for event in events] == ["ma_cross"]
    assert (coverage["checked_count"], coverage["close_checked_count"], coverage["volume_checked_count"]) == (0, 1, 0)
    assert coverage["reason_counts"] == {"split_in_window": 1}


def test_alpaca_coherent_cache_powers_price_and_volume_with_independent_coverage(store, monkeypatch):
    dates = refill.home_daily_sessions(SATURDAY)
    _local(store, "AAPL", dates)
    _local(store, "MSFT", dates, missing_volume=(dates[2],))
    _local(store, "TSLA", dates, missing_price=(dates[-1],))
    _local(store, "AMD", [dates[-1]])
    windows = {
        "AAPL": _window(dates, source="alpaca_sip_all"),
        "NVDA": _window(dates, fetched_at=SATURDAY + timedelta(minutes=1)),
    }
    monkeypatch.setattr(refill, "read_home_daily_windows", lambda *a, **k: refill.HomeDailyWindows(windows))
    events, raw = _daily_events(store, _Universe({}, {"AAPL", "MSFT", "TSLA", "NVDA", "AMD"}), SATURDAY)
    coverage = HomeAttentionCoverage.model_validate(raw)

    assert coverage.status == "partial"
    assert coverage.as_of_session == dates[-1]
    assert (coverage.requested_count, coverage.checked_count) == (5, 1)
    assert (coverage.latest_close_checked_count, coverage.close_checked_count, coverage.volume_checked_count) == (3, 2, 2)
    assert coverage.reason_counts == {"missing_latest_close": 2, "missing_volume": 3, "insufficient_history": 1}
    assert [(event["kind"], event["source"]) for event in events if event["stock_code"] == "AAPL"] == [
        ("volume_spike", "alpaca_sip_all"), ("ma_cross", "alpaca_sip_all"),
    ]
    assert "NVDA" not in {event["stock_code"] for event in events}


def test_scheduler_checks_active_holdings_and_watchlist_gaps_without_earnings_or_quotes(store, monkeypatch):
    service = PortfolioService(PortfolioRepository(store))
    active = service.create_account(name="Active", broker=None, market="us", base_currency="USD")["id"]
    closed = service.create_account(name="Closed", broker=None, market="us", base_currency="USD")["id"]
    dates = refill.home_daily_sessions(SATURDAY)
    for account, symbol in ((active, "AAPL"), (closed, "TSLA")):
        service.record_trade(
            account_id=account, symbol=symbol, trade_date=dates[0], side="buy", quantity=1,
            price=100, market="us", currency="USD",
        )
    service.deactivate_account(closed)
    _local(store, "AAPL", dates)
    monkeypatch.setattr(
        "src.services.portfolio_service.get_us_portfolio_prices", lambda *a: pytest.fail("Unexpected live quotes"),
    )
    monkeypatch.setattr(
        "src.services.home_attention.get_tracked_us_earnings", lambda *a, **k: pytest.fail("Unexpected calendar request"),
    )

    calls = []

    def schedule(db, codes, sessions, *, now):
        calls.append((codes, sessions, now))
        return True

    monkeypatch.setattr(refill, "schedule_home_daily_backfill", schedule)
    assert refresh_home_daily_coverage(store, ["AAPL", "BRK-B.US", "600519"], now=SATURDAY)
    assert calls == [(["AAPL", "BRK.B"], dates, SATURDAY)]
