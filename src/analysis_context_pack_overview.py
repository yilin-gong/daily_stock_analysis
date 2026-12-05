# -*- coding: utf-8 -*-
"""Low-sensitivity public overview for Issue #1389 AnalysisContextPack P4."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from src.analysis_context_pack_prompt import (
    SENSITIVE_MARKERS,
    analysis_context_pack_to_dict,
    get_analysis_context_pack_block_labels,
    iter_analysis_context_pack_block_keys,
)
from src.market_phase_summary import MARKET_PHASE_SUMMARY_KEY
from src.schemas.analysis_context_pack import ContextFieldStatus
from src.services.us_volume_profile_evidence import is_valid_us_volume_profile


ANALYSIS_CONTEXT_PACK_OVERVIEW_KEY = "analysis_context_pack_overview"
_ALL_STATUSES = tuple(status.value for status in ContextFieldStatus)
_DATA_QUALITY_BLOCK_KEYS = {"quote", "daily_bars", "technical", "news", "fundamentals", "chip"}
HISTORICAL_PROVENANCE_WARNING = "historical_provenance_incomplete"
US_VOLUME_PROFILE_USED_KEY = "us_volume_profile_used_in_analysis"
_US_VOLUME_PROFILE_REASONS = {"unsupported_symbol", "provider_unavailable", "no_regular_session_data", "temporarily_busy"}
_LEGACY_SOURCE_NAMES = {"fallback", "unknown", "storage.get_analysis_context"}
_LEGACY_US_QUOTE_PROVIDERS = {
    "yfinancefetcher": "yfinance",
    "finnhubfetcher": "finnhub",
    "alphavantagefetcher": "alphavantage",
}
logger = logging.getLogger(__name__)


def render_analysis_context_pack_overview(
    pack: Any,
    *,
    report_language: str = "zh",
) -> Optional[Dict[str, Any]]:
    """Project an AnalysisContextPack into a public, low-sensitivity overview."""
    try:
        payload = analysis_context_pack_to_dict(pack)
        subject = payload.get("subject")
        blocks = payload.get("blocks")
        if not isinstance(subject, Mapping) or not isinstance(blocks, Mapping):
            return None

        labels = get_analysis_context_pack_block_labels(report_language)
        overview_blocks: List[Dict[str, Any]] = []
        counts = {status: 0 for status in _ALL_STATUSES}

        for key in iter_analysis_context_pack_block_keys(blocks):
            block = blocks.get(key)
            if not isinstance(block, Mapping):
                continue
            status = _safe_status(block.get("status"))
            if status is None:
                continue

            counts[status] += 1
            overview_blocks.append(
                {
                    "key": _safe_text(key),
                    "label": labels.get(key, _safe_text(key)),
                    "status": status,
                    "source": _first_non_empty(
                        block.get("source"),
                        _first_item_field(block.get("items"), "source"),
                    ),
                    **_public_timestamps(block),
                    "warnings": _list_strings(block.get("warnings")),
                    "missing_reasons": _item_missing_reasons(block.get("items")),
                }
            )

        if not overview_blocks:
            return None

        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), Mapping) else {}
        return {
            "pack_version": _safe_text(payload.get("pack_version")) or "1.0",
            "created_at": _safe_text(payload.get("created_at")) or None,
            "subject": {
                "code": _safe_text(subject.get("code")),
                "stock_name": _safe_text(subject.get("stock_name")) or None,
                "market": _safe_text(subject.get("market")) or None,
            },
            "blocks": overview_blocks,
            "counts": counts,
            "data_quality": _sanitize_data_quality(payload.get("data_quality")),
            "warnings": _list_strings(_nested(payload, "data_quality", "warnings")),
            "metadata": {
                "trigger_source": _safe_text(metadata.get("trigger_source")) or None,
                "news_result_count": _safe_int(metadata.get("news_result_count")),
            },
        }
    except Exception as exc:
        logger.debug("render analysis context pack overview failed: %s", exc, exc_info=True)
        return None


def extract_analysis_context_pack_overview(
    context_snapshot: Any, *, restore_historical_provenance: bool = False
) -> Optional[Dict[str, Any]]:
    """Extract the persisted public overview from a context snapshot."""
    snapshot = _as_mapping(context_snapshot)
    if not snapshot:
        return None
    overview = snapshot.get(ANALYSIS_CONTEXT_PACK_OVERVIEW_KEY)
    if not isinstance(overview, Mapping):
        return None
    sanitized = _sanitize_persisted_overview(overview)
    if sanitized is not None and restore_historical_provenance:
        _restore_recorded_provenance(sanitized, snapshot)
    return sanitized


def _recorded_provider(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    source = value.strip()
    if not re.fullmatch(r"[\w][\w .-]{0,79}", source) or source.casefold() in _LEGACY_SOURCE_NAMES:
        return None
    visible = _safe_text(source)
    return visible if visible != "[REDACTED]" else None


def _legacy_quote_provider(snapshot: Mapping[str, Any], quote: Mapping[str, Any], code: str) -> Optional[str]:
    if str(quote.get("code") or "").casefold() != code.casefold():
        return None
    diagnostics = _as_mapping(snapshot.get("diagnostics")) or {}
    if str(diagnostics.get("stock_code") or "").casefold() != code.casefold():
        return None
    runs = diagnostics.get("provider_runs")
    if not isinstance(runs, list):
        return None
    successful = [
        run for run in runs
        if isinstance(run, Mapping)
        and run.get("data_type") == "realtime_quote"
        and run.get("operation") == "get_realtime_quote"
        and run.get("success") is True
    ]
    if len(successful) != 1:
        return None
    return _LEGACY_US_QUOTE_PROVIDERS.get(str(successful[0].get("provider") or "").casefold())


def _snapshot_news_sources(snapshot: Mapping[str, Any], enhanced: Mapping[str, Any], code: str) -> list[str]:
    channels = {"Codex 网页新闻": "Codex Web", "本地资讯证据池": "Local intelligence"}
    sources: dict[str, None] = {}
    for content in (snapshot.get("news_retrieval_content"), snapshot.get("news_content"), enhanced.get("news_context")):
        if not isinstance(content, str):
            continue
        evidence_channel = None
        evidence_row = False
        search_provider = None
        for line in content.splitlines():
            if line.startswith("## "):
                header = re.fullmatch(r"## (Codex 网页新闻|本地资讯证据池)（.+/([^/]+)）", line)
                evidence_channel = channels[header[1]] if header and header[2].casefold() == code.casefold() else None
                evidence_row = False
                search_provider = None
            elif line.startswith(("📰 最新消息 ", "📋 公司公告 ", "📈 机构分析 ", "⚠️ 风险排查 ", "📊 业绩预期 ", "🏭 行业分析 ")):
                provider = re.search(r" \(来源: ([^\n()]+)\):$", line)
                search_provider = _recorded_provider(provider[1]) if provider else None
                evidence_channel = None
            elif search_provider and re.match(r"^  1\. \S", line):
                sources[search_provider] = None
                search_provider = None
            elif evidence_channel and re.match(r"^[1-9][0-9]*\. \S", line):
                evidence_row = evidence_channel != "Codex Web" or "（Codex Web · " in line
            elif evidence_row and evidence_channel and line.startswith("   来源："):
                try:
                    url = urlsplit(line.removeprefix("   来源：").strip())
                    valid = url.scheme in {"http", "https"} and url.hostname and url.username is None
                except ValueError:
                    valid = False
                if valid:
                    sources[evidence_channel] = None
                    evidence_channel = None
    return list(sources)


def recorded_us_volume_profile(snapshot: Mapping[str, Any], stock_code: str) -> dict[str, Any]:
    """Read persisted minute-volume provenance without turning an appendix into model input."""
    profile = _as_mapping(snapshot.get("us_volume_profile")) or {}
    if is_valid_us_volume_profile(profile, stock_code):
        used = snapshot.get(US_VOLUME_PROFILE_USED_KEY)
        return {
            "source": profile["source"],
            "timestamp": profile["window_end"],
            "retrieved_at": _public_timestamps({"fetched_at": profile.get("retrieved_at")}).get("fetched_at"),
            "bar_count": profile["bar_count"],
            "used_in_analysis": used if isinstance(used, bool) else None,
        }
    reason = profile.get("reason")
    if profile.get("status") == "unavailable" and isinstance(reason, str) and reason in _US_VOLUME_PROFILE_REASONS:
        saved_code = str(profile.get("stock_code") or "").upper().removesuffix(".US").replace("-", ".").replace("_", ".")
        report_code = stock_code.upper().removesuffix(".US").replace("-", ".").replace("_", ".")
        if saved_code and saved_code == report_code:
            return {"reason": reason, "used_in_analysis": False if snapshot.get(US_VOLUME_PROFILE_USED_KEY) is False else None}
    return {}


def reconcile_us_volume_profile_overview(overview: Dict[str, Any], profile: Mapping[str, Any]) -> None:
    """Use proven input for the input summary and preserve legacy block status otherwise."""
    chip = next((block for block in overview["blocks"] if block["key"] == "chip"), None)
    if profile.get("used_in_analysis") is True:
        if chip is None:
            chip = {"key": "chip", "label": "chip", "warnings": [], "missing_reasons": []}
            overview["blocks"].append(chip)
        changed_status = chip.get("status") != "estimated"
        chip.update(status="estimated", source=profile["source"], timestamp=profile["timestamp"], missing_reasons=[])
        chip.setdefault("provider_timestamp", profile["timestamp"])
        if profile.get("retrieved_at"):
            chip.setdefault("fetched_at", profile["retrieved_at"])
        chip["warnings"] = [warning for warning in chip["warnings"]
                            if warning not in {"chip_not_supported", "us_volume_profile_saved_only"}]
        if changed_status:
            _recount_overview(overview)
    elif chip and chip["status"] in {"missing", "not_supported", "fetch_failed"}:
        if profile.get("source") and "us_volume_profile_saved_only" not in chip["warnings"]:
            chip["warnings"].append("us_volume_profile_saved_only")
        reason = profile.get("reason")
        if reason:
            code = f"us_volume_profile_{reason}"
            if code not in chip["missing_reasons"] and reason not in chip["missing_reasons"]:
                chip["missing_reasons"] = [code, *chip["missing_reasons"]][:3]


def _recount_overview(overview: Dict[str, Any]) -> None:
    for status in overview["counts"]:
        overview["counts"][status] = sum(block["status"] == status for block in overview["blocks"])
    # A stored score cannot describe a changed set of block statuses.
    overview.pop("data_quality", None)


def _restore_recorded_provenance(overview: Dict[str, Any], snapshot: Mapping[str, Any]) -> None:
    """Fill public sources from the report's own evidence, without fetching current data."""
    blocks = {block["key"]: block for block in overview["blocks"]}
    enhanced = _as_mapping(snapshot.get("enhanced_context")) or {}
    subject = overview["subject"]
    quote = _as_mapping(snapshot.get("realtime_quote_raw")) or _as_mapping(enhanced.get("realtime")) or {}
    quote_block = blocks.get("quote")
    quote_provider = _recorded_provider(quote.get("source"))
    is_us = str(subject.get("market") or "").casefold() == "us"
    historical = False
    corrected_status = False

    if quote_block and quote_block["status"] not in {"missing", "not_supported", "fetch_failed"}:
        legacy_quote = is_us and str(quote.get("source") or "").casefold() == "fallback"
        if not quote_provider and legacy_quote:
            quote_provider = _legacy_quote_provider(snapshot, quote, subject["code"])
        if not _recorded_provider(quote_block["source"]):
            quote_block["source"] = quote_provider
            historical = legacy_quote or bool(quote_provider)
        for key, value in _public_timestamps(quote).items():
            if key not in quote_block:
                quote_block[key] = value
                historical = True
        price = quote.get("price")
        if (
            legacy_quote
            and quote_block["status"] == "fallback"
            and "realtime_provider_fallback" in quote_block["warnings"]
            and not (quote.get("fallback_from") or quote.get("fallbackFrom"))
            and isinstance(price, (int, float)) and not isinstance(price, bool)
            and 0 < price < float("inf")
        ):
            # Older US fetchers used "fallback" as a provider name even on success.
            quote_block["status"] = "partial"
            quote_block["warnings"] = [
                "historical_quote_origin_incomplete" if warning == "realtime_provider_fallback" else warning
                for warning in quote_block["warnings"]
            ]
            historical = corrected_status = True

    daily = blocks.get("daily_bars")
    if (
        daily and daily["status"] in {"available", "partial"}
        and (not daily["source"] or daily["source"].casefold() in _LEGACY_SOURCE_NAMES)
    ):
        daily_context = _as_mapping(enhanced.get("analysis_context")) or enhanced
        sources = {}
        for key in ("today", "yesterday"):
            bar = _as_mapping(daily_context.get(key)) or {}
            provider = _recorded_provider(bar.get("data_source") or bar.get("dataSource"))
            if provider and bar.get("close") is not None:
                sources[provider] = None
        historical |= bool(sources) or daily["source"] == "storage.get_analysis_context"
        daily["source"] = " + ".join(sources) or None

    technical = blocks.get("technical")
    if technical and not technical["source"] and "intraday_realtime_overlay" in technical["warnings"]:
        today = _as_mapping(enhanced.get("today")) or {}
        marker = today.get("data_source") or today.get("dataSource")
        if quote_provider and isinstance(marker, str) and marker in {f"realtime:{quote_provider}", "realtime:fallback"}:
            if marker != "realtime:fallback" or str(quote.get("source") or "").casefold() == "fallback":
                technical["source"] = f"realtime:{quote_provider}"
                historical = True

    if is_us:
        reconcile_us_volume_profile_overview(overview, recorded_us_volume_profile(snapshot, subject["code"]))

    news = blocks.get("news")
    if news and news["status"] == "available" and not news["source"]:
        sources = _snapshot_news_sources(snapshot, enhanced, subject["code"])
        if sources:
            news["source"] = " + ".join(sources)
            historical = True

    if corrected_status:
        _recount_overview(overview)
    if historical and HISTORICAL_PROVENANCE_WARNING not in overview["warnings"]:
        overview["warnings"].append(HISTORICAL_PROVENANCE_WARNING)


def sanitize_context_snapshot_for_api(context_snapshot: Any) -> Any:
    """Return a context snapshot without separately exposed public summary fields."""
    snapshot = _as_mapping(context_snapshot)
    if snapshot is not None:
        sanitized = dict(snapshot)
        sanitized.pop(ANALYSIS_CONTEXT_PACK_OVERVIEW_KEY, None)
        sanitized.pop(MARKET_PHASE_SUMMARY_KEY, None)
        sanitized.pop("daily_market_context_summary", None)
        sanitized.pop("technical_chart_snapshot", None)
        sanitized.pop("portfolio_context", None)
        enhanced_context = sanitized.get("enhanced_context")
        if isinstance(enhanced_context, Mapping):
            safe_enhanced_context = dict(enhanced_context)
            safe_enhanced_context.pop("daily_market_context_summary", None)
            safe_enhanced_context.pop("portfolio_context", None)
            sanitized["enhanced_context"] = safe_enhanced_context
        return sanitized
    return context_snapshot


def _as_mapping(value: Any) -> Optional[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, Mapping) else None
    return None


def _sanitize_persisted_overview(overview: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    subject = overview.get("subject")
    blocks = overview.get("blocks")
    if not isinstance(subject, Mapping) or not isinstance(blocks, list):
        return None

    subject_code = _safe_text(subject.get("code"))
    if not subject_code:
        return None

    overview_blocks: List[Dict[str, Any]] = []
    counts = {status: 0 for status in _ALL_STATUSES}
    for block in blocks:
        if not isinstance(block, Mapping):
            return None

        key = _safe_text(block.get("key"))
        status = _safe_status(block.get("status"))
        if not key or status is None:
            return None

        counts[status] += 1
        overview_blocks.append(
            {
                "key": key,
                "label": _safe_text(block.get("label")) or key,
                "status": status,
                "source": _safe_text(block.get("source")) or None,
                **_public_timestamps(block),
                "warnings": _list_strings(block.get("warnings")),
                "missing_reasons": _list_strings(block.get("missing_reasons"), limit=3),
            }
        )

    if not overview_blocks:
        return None

    metadata = overview.get("metadata") if isinstance(overview.get("metadata"), Mapping) else {}
    sanitized = {
        "pack_version": _safe_text(overview.get("pack_version")) or "1.0",
        "created_at": _safe_text(overview.get("created_at")) or None,
        "subject": {
            "code": subject_code,
            "stock_name": _safe_text(subject.get("stock_name")) or None,
            "market": _safe_text(subject.get("market")) or None,
        },
        "blocks": overview_blocks,
        "counts": counts,
        "warnings": _list_strings(overview.get("warnings")),
        "metadata": {
            "trigger_source": _safe_text(metadata.get("trigger_source")) or None,
            "news_result_count": _safe_int(metadata.get("news_result_count")),
        },
    }
    if "data_quality" in overview:
        sanitized["data_quality"] = _sanitize_data_quality(overview.get("data_quality"))
    return sanitized


def _public_timestamps(block: Mapping[str, Any]) -> Dict[str, str]:
    """Preserve timing provenance without treating retrieval time as observation time."""
    metadata = block.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    result: Dict[str, str] = {}
    for key in ("timestamp", "provider_timestamp", "fetched_at"):
        # Rendered blocks carry named times in metadata; persisted overviews
        # already have these allowlisted fields at the top level.
        value = block.get(key) if key in block else metadata.get(key)
        if not isinstance(value, str) or "T" not in value:
            continue
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            continue
        result[key] = value
    return result


def _sanitize_data_quality(value: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(value, Mapping):
        return None
    return {
        "overall_score": _safe_score(value.get("overall_score")),
        "level": _safe_quality_level(value.get("level")),
        "block_scores": _safe_block_scores(value.get("block_scores")),
        "limitations": _list_strings(value.get("limitations"), limit=5),
    }


def _safe_status(value: Any) -> Optional[str]:
    text = _safe_text(value)
    return text if text in _ALL_STATUSES else None


def _safe_quality_level(value: Any) -> Optional[str]:
    text = _safe_text(value)
    return text if text in {"good", "usable", "limited", "poor"} else None


def _safe_score(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if 0 <= value <= 100:
        return value
    return None


def _safe_block_scores(value: Any) -> Dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    result: Dict[str, int] = {}
    for key, score in value.items():
        text_key = _safe_text(key)
        safe_score = _safe_score(score)
        if text_key in _DATA_QUALITY_BLOCK_KEYS and safe_score is not None:
            result[text_key] = safe_score
    return result


def _safe_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    lowered = text.lower()
    if any(marker in lowered for marker in SENSITIVE_MARKERS):
        return "[REDACTED]"
    return text


def _list_strings(value: Any, *, limit: int = 5) -> List[str]:
    if not isinstance(value, list):
        return []
    result: List[str] = []
    for item in value:
        text = _safe_text(item)
        if text and text not in result:
            result.append(text)
    return result[:limit]


def _first_non_empty(*values: Any) -> Optional[str]:
    for value in values:
        text = _safe_text(value)
        if text:
            return text
    return None


def _first_item_field(items: Any, field: str) -> Optional[str]:
    if not isinstance(items, Mapping):
        return None
    for item in items.values():
        if not isinstance(item, Mapping):
            continue
        value = _safe_text(item.get(field))
        if value:
            return value
    return None


def _item_missing_reasons(items: Any) -> List[str]:
    if not isinstance(items, Mapping):
        return []
    reasons: List[str] = []
    for item in items.values():
        if not isinstance(item, Mapping):
            continue
        reason = _safe_text(item.get("missing_reason"))
        if reason and reason not in reasons:
            reasons.append(reason)
    return reasons[:3]


def _nested(value: Any, *keys: str) -> Any:
    current = value
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _safe_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None
