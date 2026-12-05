"""Apply explicit selections from persisted U.S. screening runs."""

from __future__ import annotations

import logging
from typing import Any

from data_provider.base import normalize_stock_code
from data_provider.us_index_mapping import is_us_stock_code
from src.services.system_config_service import SystemConfigService
from src.services.task_queue import AnalysisTaskQueue
from src.services.watchlist_service import edit_watchlist, watchlist_match_key

logger = logging.getLogger(__name__)

MAX_SELECTION_CODES = 100
_QUEUE_BATCH_LIMIT = 50


def _us_symbol(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    code = normalize_stock_code(value).upper()
    return code if is_us_stock_code(code) else None


def resolve_screening_selection(run: dict[str, Any], requested: list[str]) -> list[tuple[str, str | None]]:
    """Verify membership by normalized stock identity and preserve receipt order."""
    result = run.get("result")
    candidates = result.get("candidates") if isinstance(result, dict) else None
    valid = {
        code for row in candidates if isinstance(row, dict) and (code := _us_symbol(row.get("code")))
    } if isinstance(candidates, list) else set()

    seen = set()
    selection: list[tuple[str, str | None]] = []
    for raw in requested:
        code = _us_symbol(raw)
        if not code:
            selection.append((raw.strip(), "unsupported_symbol"))
        elif code not in valid:
            selection.append((code, "not_in_run"))
        elif code in seen:
            selection.append((code, "duplicate_selection"))
        else:
            seen.add(code)
            selection.append((code, None))
    return selection


def promote_selected_stocks(codes: list[str], service: SystemConfigService) -> dict[str, dict[str, str]]:
    """Append selected symbols in a single stock-list write, retaining existing entries."""
    if not codes:
        return {}

    def append(current: list[str]) -> dict[str, dict[str, str]]:
        present = {watchlist_match_key(code) for code in current}
        outcomes: dict[str, dict[str, str]] = {}
        for code in codes:
            key = watchlist_match_key(code)
            status = "already_present" if key in present else "added"
            if status == "added":
                present.add(key)
                current.append(code)
            outcomes[code] = {"status": status}
        return outcomes

    _, outcomes = edit_watchlist(service, append)
    return outcomes


def queue_selected_stocks(codes: list[str], queue: AnalysisTaskQueue) -> dict[str, dict[str, str]]:
    """Use existing queue deduplication and keep receipts for successful chunks."""
    outcomes = {code: {"status": "not_submitted"} for code in codes}
    for offset in range(0, len(codes), _QUEUE_BATCH_LIMIT):
        chunk = codes[offset:offset + _QUEUE_BATCH_LIMIT]
        try:
            accepted, duplicates = queue.submit_tasks_batch(
                stock_codes=chunk, report_type="detailed", selection_source="import", notify=False,
            )
        except Exception as exc:
            logger.warning("Screening analysis queue submission failed (%s)", type(exc).__name__)
            break
        for task in accepted:
            outcomes[task.stock_code] = {"status": "queued", "task_id": task.task_id}
        for task in duplicates:
            outcomes[task.stock_code] = {"status": "already_running", "task_id": task.existing_task_id}
    return outcomes
