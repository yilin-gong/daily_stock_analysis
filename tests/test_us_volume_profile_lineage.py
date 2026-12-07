"""Saved attachments and model-visible estimates have distinct provenance."""

from types import SimpleNamespace

import pytest

from api.v1.schemas.history import ReportDetails
from src.analysis_context_pack_overview import (
    extract_analysis_context_pack_overview,
    sanitize_context_snapshot_for_api,
)
from src.services.run_flow import build_history_run_flow_snapshot


def _estimate(stock_code="AAPL"):
    return {
        "stock_code": stock_code, "status": "available", "source": "alpaca_sip", "method": "minute_close",
        "bar_interval_minutes": 1, "session_timezone": "America/New_York",
        "window_start": "2026-11-27T09:30:00-05:00", "window_end": "2026-11-27T09:31:00-05:00",
        "retrieved_at": "2026-11-27T10:15:00-05:00", "session_count": 1, "bar_count": 2, "total_volume": 120.0,
        "bins": [{"price_low": 205, "price_high": 206, "volume": 120.0, "volume_percent": 100.0}],
    }


def _snapshot(*, code="AAPL", market="us", profile=None, used=None):
    value = {
        "analysis_context_pack_overview": {
            "subject": {"code": code, "market": market},
            "blocks": [{"key": "chip", "status": "not_supported", "missing_reasons": ["chip_not_supported"]}],
            "data_quality": {"overall_score": 75, "level": "usable"},
        },
        "us_volume_profile": profile if profile is not None else _estimate(),
        "technical_chart_snapshot": {"bars": ["keep private"]},
    }
    if used is not None:
        value["us_volume_profile_used_in_analysis"] = used
    return value


def _details(snapshot):
    return ReportDetails(context_snapshot=sanitize_context_snapshot_for_api(snapshot),
                         analysis_context_pack_overview=extract_analysis_context_pack_overview(
                             snapshot, restore_historical_provenance=True))


def _flow(snapshot):
    code = snapshot["analysis_context_pack_overview"]["subject"]["code"]
    return build_history_run_flow_snapshot(SimpleNamespace(code=code, context_snapshot=snapshot))


@pytest.mark.parametrize("used", [None, False])
def test_attachment_is_kept_outside_the_historical_model_input(used):
    snapshot = _snapshot(used=used)
    details = _details(snapshot)
    chip, = details.analysis_context_pack_overview.blocks
    assert chip.status == "not_supported"  # Preserved historical native chip status.
    assert chip.source is None
    assert chip.warnings == ["us_volume_profile_saved_only"]
    assert details.us_volume_profile.used_in_analysis is used
    assert "us_volume_profile" not in details.context_snapshot
    assert "technical_chart_snapshot" not in details.context_snapshot
    assert "us_volume_profile_used_in_analysis" not in details.context_snapshot

    flow = _flow(snapshot)
    attachment = next(node for node in flow.nodes if node.id == "us_volume_profile_attachment")
    assert attachment.provider == "alpaca_sip" and attachment.kind == "artifact"
    assert attachment.ended_at == "2026-11-27T10:15:00-05:00"
    assert attachment.metadata.get("used_in_analysis") is used
    assert any(edge.from_node == "history_save" and edge.to_node == attachment.id for edge in flow.edges)
    assert not any(edge.from_node == attachment.id and edge.to_node == "context_pack" for edge in flow.edges)


def test_explicit_verified_input_reconciles_chip_without_mislabeling_native_ownership():
    snapshot = _snapshot(used=True)
    details = _details(snapshot)
    chip, = details.analysis_context_pack_overview.blocks
    assert chip.status == "estimated" and chip.source == "alpaca_sip"
    assert chip.timestamp == "2026-11-27T09:31:00-05:00"
    assert chip.fetched_at == "2026-11-27T10:15:00-05:00"
    assert chip.missing_reasons == []
    assert details.analysis_context_pack_overview.counts.estimated == 1
    assert details.analysis_context_pack_overview.data_quality is None
    assert details.us_volume_profile.used_in_analysis is True

    flow = _flow(snapshot)
    chip_flow = next(node for node in flow.nodes if node.id == "context_block_chip")
    assert chip_flow.metadata["method"] == "minute_close"
    assert chip_flow.metadata["used_in_analysis"] is True
    assert any(edge.from_node == chip_flow.id and edge.to_node == "context_pack" for edge in flow.edges)
    assert all(node.id != "us_volume_profile_attachment" for node in flow.nodes)


def test_wrong_report_or_unverified_bins_do_not_create_a_model_input():
    wrong_symbol = _snapshot(profile=_estimate("MSFT"), used=True)
    invalid_sample = _estimate()
    invalid_sample["bins"][0]["volume_percent"] = 10
    wrong_market = _snapshot(code="VOD.L", market="uk", profile=_estimate("VOD.L"), used=True)
    for snapshot in (wrong_symbol, _snapshot(profile=invalid_sample, used=True), wrong_market):
        details = _details(snapshot)
        assert details.us_volume_profile is None
        assert details.analysis_context_pack_overview.blocks[0].status == "not_supported"
        assert not any(node.id == "us_volume_profile_attachment" for node in _flow(snapshot).nodes)


def test_known_unavailable_estimate_keeps_actual_neutral_failure_reason():
    profile = _estimate()
    profile.update(status="unavailable", reason="no_regular_session_data", window_start=None, window_end=None,
                   session_count=0, total_volume=0, bar_count=0, bins=[])
    snapshot = _snapshot(profile=profile, used=False)
    details = _details(snapshot)
    assert details.us_volume_profile.reason == "no_regular_session_data"
    assert details.us_volume_profile.used_in_analysis is False
    assert details.analysis_context_pack_overview.blocks[0].missing_reasons[0] == "us_volume_profile_no_regular_session_data"
    flow = _flow(snapshot)
    artifact = next(node for node in flow.nodes if node.id == "us_volume_profile_attachment")
    assert artifact.status == "skipped" and artifact.provider is None
    assert artifact.metadata["reason"] == "no_regular_session_data"
    assert flow.summary.failed_attempts == 0
