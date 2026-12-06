"""Read Tradytics market structure on demand, scoped to live data or a saved report."""

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query

from api.deps import get_config_dep, get_database_manager
from api.v1.endpoints.stock_earnings import _view_scope
from api.v1.schemas.tradytics_market_structure import TradyticsMarketStructureResponse
from src.config import Config
from src.services.us_tradytics_market_structure import get_tradytics_market_structure
from src.storage import DatabaseManager


router = APIRouter()


@router.get(
    "/{stock_code}/market-structure",
    response_model=TradyticsMarketStructureResponse,
    summary="查询美股期权流、做市商 Gamma 或场外成交价位",
)
def stock_market_structure(
    stock_code: str,
    section: Literal["options", "gamma", "darkpool"] = Query(...),
    report_id: int | None = Query(None, gt=0),
    db: DatabaseManager = Depends(get_database_manager),
    config: Config = Depends(get_config_dep),
) -> dict:
    scope, reason = _view_scope(stock_code, report_id, db)
    if reason:
        return {**scope, "market": "us", "status": "unavailable", "reason": reason,
                "checked_at": datetime.now(timezone.utc)}
    market_structure = get_tradytics_market_structure(
        scope["symbol"], section=section, config=config, db_manager=db,
        as_of=scope["as_of"] if report_id is not None else None, refresh=report_id is None,
    )
    if report_id is None:
        scope["as_of"] = datetime.now(timezone.utc)
    return {**market_structure, **scope}
