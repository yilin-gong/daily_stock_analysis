"""Apply stock-list edits against the latest configuration without losing concurrent changes."""

from __future__ import annotations

import re
from typing import Callable, TypeVar

from data_provider.base import normalize_stock_code
from src.services.stock_list_parser import ParseStatus, parse_analysis_target
from src.services.system_config_service import ConfigConflictError, SystemConfigService

_EditResult = TypeVar("_EditResult")
_MAX_EDIT_ATTEMPTS = 4


def watchlist_match_key(code: str) -> str:
    target = parse_analysis_target(code)
    if target.asset_type == ParseStatus.INDEX:
        return f"index:{target.canonical_id}"
    normalized = normalize_stock_code(code).upper()
    if re.fullmatch(r"\d{5}", normalized):
        normalized = f"HK{normalized}"
    return f"stock:{normalized}"


def edit_watchlist(
    service: SystemConfigService,
    edit: Callable[[list[str]], _EditResult],
) -> tuple[list[str], _EditResult]:
    """Read, edit and conditionally write the list, retrying version conflicts."""
    for attempt in range(_MAX_EDIT_ATTEMPTS):
        codes, version = service.get_watchlist_snapshot()
        updated = codes.copy()
        result = edit(updated)
        if updated == codes:
            return codes, result
        try:
            service.update(
                config_version=version,
                items=[{"key": "STOCK_LIST", "value": ",".join(updated)}],
                reload_now=True,
            )
        except ConfigConflictError:
            if attempt + 1 == _MAX_EDIT_ATTEMPTS:
                raise
        else:
            return updated, result
    raise AssertionError("Watchlist edit attempts exhausted")
