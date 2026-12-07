"""Completed-session scope and attributable Tradytics section projections."""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from api.v1.schemas.tradytics_market_structure import TradyticsMarketStructureResponse
from src.services import tradytics_client
from src.services import us_tradytics_market_structure as structure
from src.services.tradytics_client import TradyticsObservation

NOW = datetime(2026, 11, 30, 17, tzinfo=timezone.utc)
OBSERVED = datetime(2026, 11, 30, 14, tzinfo=timezone.utc)
SESSION = date(2026, 11, 27)  # Thanksgiving Friday early close.
DATA_TIME = datetime(2026, 11, 27, 18, 10, tzinfo=timezone.utc)


def _options(day=SESSION, **changes):
    return [{"date": day.isoformat(), "time": f"{day}T14:30:00Z", "call_premium_usd": -10,
             "put_premium_usd": -10, "net_premium_usd": 0, "net_delta_usd": 12, "prints": 5,
             "put_call_ratio": 1.4, "untrusted_extra": "internal fields", **changes}]


def _observation(data, *, symbol="AAPL", observed=OBSERVED, data_time=DATA_TIME, status="fresh", pending=False, **meta):
    return TradyticsObservation(
        data={"data": data, "meta": {"symbol": symbol, "as_of": data_time.isoformat() if data_time else None, **meta}},
        observed_at=observed, as_of=data_time, status=status, pending=pending,
    )


def _stub(monkeypatch, response):
    requests = []

    def fixture(endpoint, **kwargs):
        requests.append((endpoint, kwargs))
        return response

    monkeypatch.setattr(structure, "_provider_read", fixture)
    return requests


def _get(section, **kwargs):
    record = structure.get_tradytics_market_structure(**({"symbol": "AAPL", "section": section, "now": NOW} | kwargs))
    return TradyticsMarketStructureResponse.model_validate(record)


def test_options_is_a_single_signed_daily_aggregate_and_consumes_one_scope(monkeypatch):
    requests = _stub(monkeypatch, _observation(_options()))
    result = _get("options")
    assert result.status == "ready" and result.session_date == SESSION
    assert result.dealer_gamma is None and result.dark_pool is None
    block = result.options_flow
    assert [(block.call_premium_usd, block.put_premium_usd), block.net_premium_usd, block.put_call_ratio] == [
        (-10, -10), 0, 1.4,
    ]
    assert block.prints == 5 and block.source_url.endswith("/options-flow/options-flow-timeline")
    assert block.data_as_of == DATA_TIME and block.observed_at == OBSERVED
    assert "untrusted_extra" not in block.model_dump()
    assert len(requests) == 1
    endpoint, request = requests[0]
    assert endpoint == "/options/flow/timeline"
    assert request["refresh"] is True and request["as_of"] is None
    assert request["params"] == {"symbol": "AAPL", "interval": "1d", "from": str(SESSION), "to": str(SESSION)}


@pytest.mark.parametrize("now", [
    datetime(2026, 11, 28, 16, tzinfo=timezone.utc),  # Weekend.
    datetime(2026, 11, 30, 23, tzinfo=timezone.utc),  # Monday's close: prior session remains free scope.
])
def test_free_scope_is_previous_exchange_session_including_weekends_and_after_close(monkeypatch, now):
    seen = min(OBSERVED, now)
    requests = _stub(monkeypatch, _observation(_options(), observed=seen))
    assert _get("options", now=now).session_date == SESSION
    assert requests[0][1]["params"]["to"] == str(SESSION)


def test_gamma_uses_total_before_pagination_and_proven_run(monkeypatch):
    model_run = DATA_TIME - timedelta(minutes=15)
    gamma = {"symbol": "AAPL", "date": str(SESSION), "time": model_run.isoformat(), "spot": 202,
             "greek": "gamma", "unit": "usd_per_1pct_move", "total": -75_000_000,
             "levels": {"call_wall": 220, "put_wall": 180, "flip": None, "max_pain": 199},
             "next_cursor": "opaque", "rows": [{"strike": 200, "net": 999999}]}
    requests = _stub(monkeypatch, _observation(gamma))
    result = _get("gamma")
    block = result.dealer_gamma
    assert result.status == "ready" and block.data_as_of == model_run
    assert (block.net_gamma_usd_per_1pct, block.call_wall, block.put_wall, block.gamma_flip) == (-75_000_000, 220, 180, None)
    assert block.source_url.endswith("/options-positioning/options-exposure")
    assert requests[0][1]["params"] == {"symbol": "AAPL", "date": str(SESSION), "greek": "gamma", "by": "strike", "limit": 1}
    assert "rows" not in block.model_dump() and "next_cursor" not in block.model_dump()
    _stub(monkeypatch, _observation({**gamma, "unit": "shares"}))
    assert _get("gamma").reason == "provider_scope_mismatch"


def test_off_exchange_weighted_levels_are_ranked_capped_and_never_show_conflicting_bins(monkeypatch):
    dark_rows = [
        {"price": 100 + i, "low": 99.5 + i, "high": 100.5 + i, "notional_usd": 10000 * i, "prints": i,
         "distance_pct": i / 10, "share": i / 100, "venue": "raw field"} for i in range(1, 9)
    ]
    dark_rows.append({**dark_rows[-1], "notional_usd": 999_000_000})
    requests = _stub(monkeypatch, _observation(dark_rows, **{"from": "2026-11-13", "to": str(SESSION)}))
    result = _get("darkpool")
    block = result.dark_pool
    assert result.status == "partial" and result.reason == "incomplete_data"
    assert block.window_sessions == 10 and block.from_date == date(2026, 11, 13) and block.to_date == SESSION
    assert [row.price for row in block.levels] == [107, 106, 105, 104, 103, 102]
    assert block.levels[0].share == 0.07 and "venue" not in block.levels[0].model_dump()
    assert block.source_url.endswith("/darkpool/darkpool-levels")
    assert requests[0][1]["params"] == {"symbol": "AAPL", "date": str(SESSION), "window": 10, "limit": 6}


def test_window_metadata_may_be_omitted_but_explicit_mismatch_is_rejected(monkeypatch):
    dark_rows = [{"price": 101, "notional_usd": 1_000_000}]
    _stub(monkeypatch, _observation(dark_rows))
    result = _get("darkpool")
    assert result.status == "partial" and result.session_date == SESSION
    assert result.dark_pool.from_date is None and result.dark_pool.to_date is None
    assert result.dark_pool.levels[0].price == 101
    _stub(monkeypatch, _observation(dark_rows, to="2026-11-30"))
    result = _get("darkpool")
    assert result.reason == "provider_scope_mismatch" and not result.dark_pool.levels


def test_historical_cutoff_rejects_future_fetch_or_provider_date_and_never_refreshes(monkeypatch):
    cutoff = OBSERVED - timedelta(hours=1)
    requests = _stub(monkeypatch, _observation(_options()))
    result = _get("options", as_of=cutoff)
    assert result.status == "unavailable" and result.reason == "historical_snapshot_unavailable"
    assert result.as_of == cutoff and result.options_flow.net_premium_usd is None
    assert requests[0][1]["refresh"] is False and requests[0][1]["as_of"] == cutoff

    _stub(monkeypatch, _observation(_options(), observed=cutoff - timedelta(seconds=1), data_time=OBSERVED))
    assert _get("options", as_of=cutoff).status == "unavailable"
    _stub(monkeypatch, _observation(_options(), observed=cutoff - timedelta(seconds=1), data_time=None))
    assert _get("options", as_of=cutoff).status == "unavailable"
    _stub(monkeypatch, _observation(_options(), observed=cutoff - timedelta(seconds=1)))
    assert _get("options", as_of=cutoff).status == "ready"


def test_responses_distinguish_no_data_missing_unit_missing_timestamp_and_backoff(monkeypatch):
    _stub(monkeypatch, _observation([]))
    assert _get("options").status == "empty"
    _stub(monkeypatch, _observation(_options(), data_time=None))
    assert _get("options").reason == "missing_provider_timestamp"
    _stub(monkeypatch, _observation(_options(), status="stale", pending=True))
    block = _get("options").options_flow
    assert block.status == "stale" and block.refresh_pending
    _stub(monkeypatch, TradyticsObservation(status="quota", reason="provider_rate_limit"))
    assert _get("options").status == "quota"
    _stub(monkeypatch, TradyticsObservation(status="unconfigured", reason="missing_api_key"))
    assert _get("options").status == "unconfigured"
    _stub(monkeypatch, TradyticsObservation(pending=True))
    assert _get("options").status == "pending"


def test_alphabet_alias_is_disclosed_and_cross_symbol_or_wrong_session_rows_unavailable(monkeypatch):
    requests = _stub(monkeypatch, _observation(_options(), symbol="GOOGL"))
    result = _get("options", symbol="GOOG.US")
    assert result.symbol == "GOOG" and result.options_flow.provider_symbol == "GOOGL" and result.status == "ready"
    assert requests[0][1]["params"]["symbol"] == "GOOGL"
    _stub(monkeypatch, _observation(_options(), symbol="AMZN"))
    assert _get("options").reason == "provider_scope_mismatch"
    _stub(monkeypatch, _observation(_options(day=SESSION + timedelta(days=3))))
    assert _get("options").reason == "provider_scope_mismatch"
    _stub(monkeypatch, _observation(_options(time="2026-11-25T14:30:00Z")))
    assert _get("options").reason == "provider_scope_mismatch"


def test_unknown_exchange_date_or_non_us_ticker_skips_provider(monkeypatch):
    requests = _stub(monkeypatch, TradyticsObservation())
    monkeypatch.setattr(structure, "get_trading_dates", lambda *args: None)
    assert _get("options", symbol="600519").reason == "unsupported_symbol"
    assert _get("options").reason == "session_unavailable"
    assert not requests


def test_normal_transport_reads_one_durable_edition_and_accepts_real_receipt_after_start(tmp_path, monkeypatch):
    initial = NOW - timedelta(seconds=4)
    received = NOW - timedelta(seconds=1)
    timestamps = iter((initial, NOW, NOW, NOW))
    monkeypatch.setattr(structure, "datetime", SimpleNamespace(now=lambda zone: next(timestamps)))
    monkeypatch.setattr(tradytics_client, "_now", lambda: NOW)
    database = SimpleNamespace(_db_url=f"sqlite:///{tmp_path / 'analysis.db'}")
    config = SimpleNamespace(tradytics_api_key="fictional-test-key")
    requests = []

    def fixture(endpoint, params, key):
        requests.append((endpoint, params, key))
        return _observation(_options(), observed=received), 0

    monkeypatch.setattr(tradytics_client, "_request", fixture)
    first = _get("options", now=None, config=config, db_manager=database)
    second = _get("options", now=None, config=config, db_manager=database)
    assert first.status == second.status == "ready"
    assert first.options_flow.observed_at == second.options_flow.observed_at == received
    assert initial < first.options_flow.observed_at < first.checked_at
    assert len(requests) == 1
