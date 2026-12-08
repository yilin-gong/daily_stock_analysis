"""Independent basic risk evidence for completed-session U.S. screening."""

import sys
from datetime import date, datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pandas as pd
import pytest

from railway import screening_us_snapshot
from railway.patch_us_screening import patch_service
from src.services.screening.snapshot_signals import US_COMPLETED_SESSION_STRATEGIES
from src.storage import DatabaseManager


SESSION = "2026-11-27"


@pytest.fixture(autouse=True)
def freeze_risk_clock(monkeypatch):
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            fixed = datetime(2026, 12, 7, 22, tzinfo=timezone.utc)
            return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)

    monkeypatch.setattr(screening_us_snapshot, "datetime", FrozenDateTime)


def observation(*, change=-2, signals=None, session=SESSION):
    return {
        "source": "yfinance_us_daily", "session_date": session, "adjusted_close": 95,
        "change_pct": change, "estimated_dollar_volume": 100_000_000, "signals": signals or {},
    }


def risk(*, change=-2, signals=None):
    return screening_us_snapshot.us_basic_risk(
        "BRK.B.US", observation(change=change, signals=signals), snapshot_session=SESSION,
    )


def test_risk_uses_inclusive_measured_thresholds_and_source():
    result = risk(change=-10, signals={"prior_20d_volume_ratio": 3, "volatility_63d_pct": 75})
    assert result == {
        "status": "evaluated", "level": "high", "session_date": SESSION, "source": "yfinance_us_daily",
        "source_url": "https://finance.yahoo.com/quote/BRK-B/history/",
        "coverage": {"measured": 3, "required": 3, "missing": []},
        "period": {"daily_change_sessions": 1, "volume_baseline_sessions": 20, "volatility_sessions": 63},
        "flags": [
            {"code": "daily_drop", "level": "high", "value": -10, "threshold": -10, "comparison": "lte", "unit": "pct"},
            {"code": "volume_spike", "level": "medium", "value": 3, "threshold": 3, "comparison": "gte", "unit": "ratio"},
            {"code": "high_volatility", "level": "high", "value": 75, "threshold": 75, "comparison": "gte", "unit": "pct"},
        ],
    }
    assert risk(change=-5, signals={"prior_20d_volume_ratio": 5, "volatility_63d_pct": 45})["flags"] == [
        {"code": "daily_drop", "level": "medium", "value": -5, "threshold": -5, "comparison": "lte", "unit": "pct"},
        {"code": "volume_spike", "level": "high", "value": 5, "threshold": 5, "comparison": "gte", "unit": "ratio"},
        {"code": "high_volatility", "level": "medium", "value": 45, "threshold": 45, "comparison": "gte", "unit": "pct"},
    ]


def test_missing_or_invalid_inputs_do_not_create_low_risk_or_hide_observed_high_risk():
    partial = risk(signals={"prior_20d_volume_ratio": False, "volatility_63d_pct": -1})
    assert (partial["status"], partial["level"], partial["flags"]) == ("partial", None, [])
    assert partial["coverage"] == {"measured": 1, "required": 3, "missing": ["volume_spike", "high_volatility"]}

    observed_high = risk(change=-12, signals={"volatility_63d_pct": float("nan")})
    assert (observed_high["status"], observed_high["level"]) == ("partial", "high")
    assert [flag["code"] for flag in observed_high["flags"]] == ["daily_drop"]

    low = risk(change=8, signals={"prior_20d_volume_ratio": 2.9, "volatility_63d_pct": 44.9})
    assert (low["status"], low["level"], low["flags"]) == ("evaluated", "low", [])


@pytest.mark.parametrize("symbol,session,snapshot_session", [
    ("AAPL", SESSION, "2026-11-25"),  # Observation belongs to a different run date.
    ("AAPL", "2026-11-26", "2026-11-26"),  # Thanksgiving is not a trading session.
    ("AAPL", "2026-12-08", "2026-12-08"),  # The future session has not closed.
    ("https://other.example", SESSION, SESSION),
])
def test_no_source_or_flags_without_matching_session_and_symbol(symbol, session, snapshot_session):
    result = screening_us_snapshot.us_basic_risk(
        symbol, observation(change=-12, session=session), snapshot_session=snapshot_session,
    )
    assert (result["status"], result["level"], result["session_date"], result["source"], result["source_url"]) == (
        "unavailable", None, None, None, None,
    )
    assert result["coverage"]["measured"] == 0 and result["flags"] == []


def test_split_affected_legacy_volume_does_not_become_risk_evidence():
    sessions = screening_us_snapshot._lookback_sessions(date.fromisoformat(SESSION))
    bars = pd.DataFrame({
        "Close": [100] * 64, "High": [105] * 64, "Volume": [1_000_000] * 63 + [10_000_000], "Stock Splits": 0,
    }, index=pd.DatetimeIndex(sessions[-64:]))
    bars.loc[pd.Timestamp(sessions[-5]), "Stock Splits"] = 2
    row = screening_us_snapshot._quoted_row(bars, "AAPL", sessions[-1], sessions[-2], sessions)
    assert row is not None and row["volume_ratio"] == 10
    assert row["prior_20d_volume_ratio"] is None

    result = screening_us_snapshot.us_basic_risk("AAPL", row["daily_observation"], snapshot_session=SESSION)

    assert (result["status"], result["level"], result["flags"]) == ("partial", None, [])
    assert result["coverage"]["missing"] == ["volume_spike"]


def test_railway_service_projects_and_persists_risk_without_rescoring_or_reenriching(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / "src" / "services" / "screening_service.py"
    module = ModuleType("test_railway_screening_service_runtime")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setitem(sys.modules, "src.services.screening.snapshot_us_watchlist", screening_us_snapshot)
    exec(compile(patch_service(path.read_text(encoding="utf-8")), str(path), "exec"), vars(module))
    monkeypatch.setattr(module, "_ensure_screening_available_for_use", lambda: None)
    monkeypatch.setattr(module, "_ensure_supported_strategy", lambda strategy: None)

    picks = [
        {"rank": 1, "code": "AAPL", "final_score": 93, "risk_penalty": 0,
         "daily_observation": observation(change=-12, signals={"volatility_63d_pct": 85})},
        {"rank": 2, "code": "NVDA", "final_score": 52, "risk_penalty": 0,
         "daily_observation": observation(signals={"volatility_63d_pct": 20, "prior_20d_volume_ratio": 1.4})},
    ]
    monkeypatch.setattr(module, "_call_screening_screen", lambda strategy, market, *args, **kwargs: {
        "picks": picks, "run_id": f"{market}-{strategy}", "strategy": strategy, "market": market,
        "risk_enabled": market != "us", "effective_factor_weights": {"liquidity": 1.0},
        "snapshot_as_of": SESSION, "snapshot_universe_count": 2, "snapshot_source": "yfinance_us_daily",
    })
    monkeypatch.setattr(module, "_enrich_candidates_with_dsa", lambda *args, **kwargs: pytest.fail("US risk enriched stocks"))
    DatabaseManager.reset_instance()
    db = DatabaseManager(f"sqlite:///{tmp_path / 'basic-risk.db'}")
    try:
        service = module.ScreeningService(SimpleNamespace(screening_enabled=True), db)
        for strategy in sorted(US_COMPLETED_SESSION_STRATEGIES):
            result = service.screen(strategy=strategy, market="us", max_results=10)
            assert result["risk_enabled"] is False
            assert [(item["rank"], item["code"], item["score"]) for item in result["candidates"]] == [
                (1, "AAPL", 93), (2, "NVDA", 52),
            ]
            assert [item["basic_risk"]["level"] for item in result["candidates"]] == ["high", "low"]
            assert all(item["risk_level"] == "" and not item["risk_flags"] for item in result["candidates"])
            assert db.get_screening_run(result["run_id"])["result"]["candidates"] == result["candidates"]

        enriched = []

        def enrich(candidates, **kwargs):
            enriched.append(True)
            return candidates, {}

        monkeypatch.setattr(module, "_enrich_candidates_with_dsa", enrich)
        other = service.screen(strategy="balanced_alpha", market="cn", max_results=10)
        assert enriched == [True] and other["risk_enabled"] is True
        assert all("basic_risk" not in candidate for candidate in other["candidates"])
    finally:
        DatabaseManager.reset_instance()
