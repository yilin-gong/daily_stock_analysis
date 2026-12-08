"""Point-in-time links from a report to its preceding archive evidence."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import logging
import re
from typing import Any

from sqlalchemy import or_, select

from src.core.trading_calendar import get_market_now
from src.formatters import markdown_to_plain_text
from src.report_language import normalize_report_language
from src.schemas.decision_action import build_action_fields, normalize_decision_action
from src.services.report_market_background import _market_payload, extract_market_background
from src.services.stock_code_utils import resolve_daily_stock_identity
from src.services.stock_list_parser import ParseStatus, parse_analysis_target
from src.storage import AnalysisHistory, DatabaseManager
from src.utils.data_processing import parse_json_field
from src.utils.market_review_region import MARKET_REVIEW_REGION_ORDER, MARKET_REVIEW_REGION_SET

logger = logging.getLogger(__name__)
_LOOKBACK = timedelta(days=7)
_QUERY_LIMIT = 36
_MARKET = "market_review"
_REGION_ORDER = ("us", *(region for region in MARKET_REVIEW_REGION_ORDER if region != "us"))


@dataclass(frozen=True)
class _Identity:
    market: str
    code: str
    candidates: tuple[str, ...]


def _mapping(value: Any) -> Mapping:
    parsed = parse_json_field(value)
    return parsed if isinstance(parsed, Mapping) else {}


def _time(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
        return stamp.astimezone(timezone.utc) if isinstance(stamp, datetime) and stamp.utcoffset() is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _archived_time(value: datetime | None) -> datetime | None:
    # AnalysisHistory's DateTime is persisted as server-local wall time. Match
    # HistoryService's public serialization; never treat an unknown input string as local.
    try:
        return _time(value.astimezone()) if isinstance(value, datetime) else None
    except (ValueError, OverflowError, OSError):
        return None


def _session_date(value: Any, market: str, cutoff: datetime) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return value if day.isoformat() == value and day <= get_market_now(market, cutoff).date() else None


def _region(value: Any) -> str | None:
    region = value.strip().lower() if isinstance(value, str) else None
    return region if region in MARKET_REVIEW_REGION_SET else None


def _phase(snapshot: Mapping) -> Mapping:
    value = snapshot.get("market_phase_summary")
    return value if isinstance(value, Mapping) else {}


def _identity(value: Any, phase: Mapping) -> _Identity | None:
    code = value.strip() if isinstance(value, str) else ""
    if not code:
        return None
    market = _region(phase.get("market"))
    target = parse_analysis_target(code)
    if target.asset_type == ParseStatus.INDEX and target.matched_index is not None:
        if market not in (None, "cn"):
            return None
        canonical = target.canonical_id
        aliases = tuple(dict.fromkeys((canonical, canonical.upper(), code, *target.matched_index.aliases)))
        return _Identity("cn", canonical, aliases)

    us_code = code.upper().removesuffix(".US")
    if market in (None, "us") and re.fullmatch(r"[A-Z]{1,5}[.-][A-Z]", us_code):
        code = us_code.replace("-", ".")
    identity = resolve_daily_stock_identity(code, market_hint=market)
    if identity is None or (market and market != identity.market):
        return None
    canonical = identity.normalized_code
    aliases = list(identity.code_candidates)
    if identity.market == "us" and re.fullmatch(r"[A-Z]{1,5}(?:\.[A-Z])?", canonical):
        dashed = canonical.replace(".", "-")
        aliases.extend((dashed, f"{canonical}.US", f"{dashed}.US"))
    return _Identity(identity.market, canonical, tuple(dict.fromkeys(aliases)))


def _brief(value: Any, limit: int = 280) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    value = re.sub(r"```.*?(?:```|$)", " ", value[:3000], flags=re.DOTALL)
    value = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"<[^>]+>", " ", value)
    text = " ".join(markdown_to_plain_text(value).split()).strip(" |•-—")
    if not text:
        return None
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _edition(snapshot: Mapping, raw: Mapping, region: str) -> dict | None:
    payload = _mapping(snapshot.get("market_review_payload") or raw.get("market_review_payload"))
    recorded_region = _region(snapshot.get("market_review_region"))
    if recorded_region not in (None, region):
        return None
    if isinstance(payload.get("markets"), (dict, list)):
        return _market_payload(payload, region)
    payload_region = _region(payload.get("region"))
    if payload.get("region") is not None and payload_region != region:
        return None
    if region != payload_region and region != recorded_region:
        return None
    return _market_payload(payload, region)


def _background(edition: dict, region: str, cutoff: datetime) -> dict | None:
    payload = extract_market_background(edition, region=region)
    if not payload:
        return None
    result = {"region": region, "indices": [], "sectors": [], "catalysts": []}
    for key in ("indices", "sectors", "catalysts"):
        for row in payload.get(key, []):
            day = row.get("session_date")
            if day is not None and _session_date(day, region, cutoff) is None:
                continue
            if key == "catalysts":
                published = _time(row.get("published_at"))
                updated = _time(row["updated_at"]) if "updated_at" in row else published
                if published is None or updated is None or not published <= updated <= cutoff:
                    continue
            result[key].append(row)
    if not any(result[key] for key in ("indices", "sectors", "catalysts")):
        return None
    days = {row["session_date"] for key in ("indices", "sectors", "catalysts") for row in result[key] if row.get("session_date")}
    if len(days) == 1:
        result["session_date"] = days.pop()
    return result


def _prior_rows(db: DatabaseManager, record: Mapping, cutoff: datetime, codes: tuple[str, ...], *, market: bool):
    if not codes:
        return []
    # IDs prevent a later imported/backdated report from contaminating an old
    # report. The independently applied timestamp ceiling also rejects archives
    # that were replaced in-place after the current report was made.
    after = (cutoff - _LOOKBACK).astimezone().replace(tzinfo=None)
    before = cutoff.astimezone().replace(tzinfo=None)
    history = AnalysisHistory
    filters = [
        history.id < record["id"], history.created_at >= after, history.created_at <= before,
        history.code.in_(codes),
        history.report_type == _MARKET if market else or_(history.report_type.is_(None), history.report_type != _MARKET),
    ]
    if query_id := record.get("query_id"):
        filters.append(or_(history.query_id.is_(None), history.query_id != query_id))
    statement = (
        select(history.id, history.code, history.query_id, history.created_at, history.report_type,
               history.analysis_summary, history.operation_advice, history.context_snapshot, history.raw_result)
        .where(*filters).order_by(history.created_at.desc(), history.id.desc()).limit(_QUERY_LIMIT)
    )
    with db.get_session() as session:
        return session.execute(statement).all()


def _stock_reviews(rows, identity: _Identity, cutoff: datetime) -> list[dict]:
    items = []
    signatures = set()
    runs = set()
    for row in rows:
        saved = _archived_time(row.created_at)
        if saved is None or not cutoff - _LOOKBACK <= saved <= cutoff or (row.query_id and row.query_id in runs):
            continue
        phase = _phase(_mapping(row.context_snapshot))
        candidate = _identity(row.code, phase)
        if candidate is None or (candidate.market, candidate.code) != (identity.market, identity.code):
            continue
        raw = _mapping(row.raw_result)
        recorded_advice = raw.get("operation_advice") or row.operation_advice
        advice = _brief(recorded_advice, 120)
        summary = _brief(row.analysis_summary or raw.get("analysis_summary"))
        action_fields = build_action_fields(
            operation_advice=recorded_advice,
            explicit_action=normalize_decision_action(raw.get("action")) or normalize_decision_action(raw.get("action_label")),
            report_type=row.report_type,
            report_language=normalize_report_language(raw.get("report_language")),
            decision_action_source=raw.get("decision_action_source"),
        )
        if not summary and not advice and not action_fields.get("action"):
            continue
        signature = (action_fields.get("action"), (advice or "").casefold(), (summary or "").casefold())
        if signature in signatures:
            continue
        signatures.add(signature)
        if row.query_id:
            runs.add(row.query_id)
        item = {"record_id": row.id, "created_at": saved.isoformat(), "stock_code": identity.code,
                "operation_advice": advice, "summary": summary, **action_fields}
        if day := _session_date(phase.get("session_date"), identity.market, saved):
            item["session_date"] = day
        items.append(item)
        if len(items) == 3:
            break
    return items


def _market_reviews(rows, region: str, cutoff: datetime, limit: int) -> list[dict]:
    items = []
    used_sessions = set()
    for row in rows:
        saved = _archived_time(row.created_at)
        if saved is None or not cutoff - _LOOKBACK <= saved <= cutoff:
            continue
        snapshot = _mapping(row.context_snapshot)
        raw = _mapping(row.raw_result)
        edition = _edition(snapshot, raw, region)
        if edition is None:
            continue
        background = _background(edition, region, min(saved, cutoff))
        raw_day = edition.get("session_date") or edition.get("trade_date") or (background or {}).get("session_date")
        day = _session_date(raw_day, region, saved)
        if (raw_day is not None and day is None) or day in used_sessions:
            continue
        summary = _brief(edition.get("summary") or edition.get("analysis_summary"))
        if not summary and _region(snapshot.get("market_review_region")) == region:
            summary = _brief(row.analysis_summary)
        if not background and not summary:
            continue
        item = {"record_id": row.id, "created_at": saved.isoformat(), "region": region,
                "summary": summary, "background": background}
        if day:
            item["session_date"] = day
            used_sessions.add(day)
        items.append(item)
        if len(items) == limit:
            break
    return items


def build_report_review_continuity(
    record: Mapping,
    *,
    db_manager: DatabaseManager,
    context_snapshot: Any = None,
    raw_result: Any = None,
) -> dict:
    """Show limited archived evidence using the report's own observation cutoff."""
    result = {"status": "unavailable", "previous_reports": [], "market_reviews": []}
    saved = _time(record.get("created_at"))
    if saved is None:
        return result
    snapshot = _mapping(context_snapshot if context_snapshot is not None else record.get("context_snapshot"))
    raw = _mapping(raw_result if raw_result is not None else record.get("raw_result"))
    is_market = record.get("report_type") == _MARKET
    is_saved = type(record.get("id")) is int and record["id"] > 0
    if is_market:
        region = None
        for candidate in _REGION_ORDER:
            edition = _edition(snapshot, raw, candidate)
            if edition is not None:
                region = candidate
                if background := _background(edition, region, saved):
                    result["current_market_background"] = background
                    result["status"] = "available"
                break
        if region is None or not is_saved:
            return result
        identity = None
        cutoff = saved
    else:
        phase = _phase(snapshot)
        identity = _identity(record.get("storage_stock_code") or record.get("stock_code"), phase)
        if identity is None or not is_saved:
            return result
        region = identity.market
        observation = _time(phase.get("market_local_time")) if _region(phase.get("market")) == region else None
        cutoff = min(saved, observation) if observation is not None else saved
    try:
        if identity is not None:
            rows = _prior_rows(db_manager, record, cutoff, identity.candidates, market=False)
            result["previous_reports"] = _stock_reviews(rows, identity, cutoff)
        market_rows = _prior_rows(db_manager, record, cutoff, ("MARKET", "market"), market=True)
        result["market_reviews"] = _market_reviews(market_rows, region, cutoff, 2 if is_market else 1)
    except Exception:
        logger.warning("Could not read preceding report evidence", exc_info=True)
        return result
    result["status"] = "available" if any((result["previous_reports"], result["market_reviews"], result.get("current_market_background"))) else "empty"
    return result
