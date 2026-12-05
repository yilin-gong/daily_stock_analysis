"""Verify coverage and certainty evidence through the public Home wire model."""

import pytest
from pydantic import ValidationError

from api.v1.schemas.home_attention import HomeAttentionCoverage, HomeAttentionResponse


def test_home_attention_preserves_scoped_coverage_and_event_certainty():
    response = HomeAttentionResponse.model_validate({
        "attention": {
            "status": "partial",
            "coverage": [{
                "source": "daily_prices", "status": "partial", "checked_count": 0, "requested_count": 4,
                "as_of_session": "2026-12-04", "latest_close_checked_count": 3,
                "close_checked_count": 2, "volume_checked_count": 0,
                "reason_counts": {"missing_latest_close": 1, "missing_volume": 4},
                "refresh_pending": True,
            }],
        },
        "weekly_events": {
            "status": "partial", "week_start": "2026-12-07", "week_end": "2026-12-11",
            "coverage": [{
                "source": "earnings", "status": "partial", "checked_count": 0, "requested_count": 1,
                "reason_counts": {"estimated_date": 1},
            }],
            "items": [{
                "id": "earnings:AAPL:2026-12-09", "kind": "earnings", "stock_code": "AAPL", "scope": "holding",
                "source": "nasdaq", "date": "2026-12-09", "navigation": {"kind": "stock"},
                "details": {"date_certainty": "estimated", "stale": False, "source_url": "https://www.nasdaq.com/market-activity/earnings"},
            }],
        },
        "market_state": "closed", "checked_at": "2026-12-05T17:30:00Z",
    }).model_dump(mode="json")

    daily = response["attention"]["coverage"][0]
    assert daily["as_of_session"] == "2026-12-04"
    assert daily["latest_close_checked_count"] == 3
    assert daily["close_checked_count"] == 2
    assert daily["volume_checked_count"] == 0
    assert daily["reason_counts"] == {"missing_latest_close": 1, "missing_volume": 4}
    assert daily["refresh_pending"] is True
    weekly = response["weekly_events"]
    assert weekly["coverage"][0]["requested_count"] == 1
    assert weekly["coverage"][0]["reason_counts"] == {"estimated_date": 1}
    assert weekly["items"][0]["details"]["date_certainty"] == "estimated"
    assert weekly["items"][0]["details"]["stale"] is False


@pytest.mark.parametrize("value", [-1, True])
def test_coverage_does_not_convert_unknown_or_negative_input_to_a_count(value):
    with pytest.raises(ValidationError, match="reason_counts"):
        HomeAttentionCoverage(source="daily_prices", status="partial", reason_counts={"missing_volume": value})
