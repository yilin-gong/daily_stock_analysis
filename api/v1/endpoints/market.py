"""Read U.S. sector market data."""

import logging
from typing import Literal

from fastapi import APIRouter

from api.v1.schemas.market import MarketSectorSnapshot
from src.services.us_sector_snapshot import get_us_sector_snapshot

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/sectors", response_model=MarketSectorSnapshot, summary="Get U.S. sector ETF performance")
def get_market_sectors(market: Literal["us"] = "us") -> dict:
    snapshot = get_us_sector_snapshot()
    try:
        from src.services.us_sector_news import add_us_sector_news, schedule_us_sector_news_refresh

        if snapshot.get("as_of_date"):
            priced = snapshot.get("status") in {"ready", "partial"}
            schedule_us_sector_news_refresh(snapshot if priced else None)
        return add_us_sector_news(snapshot)
    except Exception as exc:
        logger.info("U.S. sector news unavailable (%s)", type(exc).__name__)
        return snapshot
