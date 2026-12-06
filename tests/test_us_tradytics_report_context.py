from datetime import datetime, timezone
from types import SimpleNamespace

from src.services import us_tradytics_market_structure
from src.services.us_tradytics_report_context import tradytics_report_context


def test_stock_analysis_uses_only_scoped_cached_market_structure(monkeypatch):
    requests = []
    observed = "2026-12-04T20:45:00Z"

    def structure(symbol, **kwargs):
        requests.append((symbol, kwargs["section"], kwargs["refresh"], kwargs["as_of"]))
        return {
            "options_flow": {"status": "ready", "observed_at": observed, "call_premium_usd": 900, "put_premium_usd": 0,
                             "source_url": "https://tradytics.com/docs/options/flow-summary", "raw_text": "extraneous"},
            "dealer_gamma": {"status": "stale", "observed_at": observed, "call_wall": 12.345},
        }

    monkeypatch.setattr(us_tradytics_market_structure, "get_tradytics_market_structure", structure)
    phase = {"market": "us", "market_local_time": "2026-12-04T16:05:00-05:00"}
    configured = SimpleNamespace(tradytics_api_key="example-secret")
    prompt = tradytics_report_context("NVDA", phase, config=configured, db_manager=None)
    assert requests == [("NVDA", section, False, datetime(2026, 12, 4, 21, 5, tzinfo=timezone.utc))
                        for section in ("options", "gamma", "darkpool")]
    assert prompt and '"put_premium_usd": 0' in prompt and observed in prompt
    assert "extraneous" not in prompt and "example-secret" not in prompt and "call_wall" not in prompt
    assert tradytics_report_context("NVDA", phase, config=SimpleNamespace(), db_manager=None) is None
    assert tradytics_report_context("600000", {"market": "cn"}, config=configured, db_manager=None) is None
    assert len(requests) == 3
