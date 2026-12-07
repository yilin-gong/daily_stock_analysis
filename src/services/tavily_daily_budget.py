"""Persist a deployment's daily Tavily request count on its application DB volume."""

from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.config import get_config


_BUDGET_ENV = "DSA_TAVILY_DAILY_REQUEST_LIMIT"
TAVILY_BUDGET_ERROR = "Tavily daily request budget exhausted or unavailable"


def tavily_daily_limit() -> int | None:
    value = os.getenv(_BUDGET_ENV)
    if value is None or not value.strip():
        return None
    try:
        return max(0, int(value))
    except ValueError:
        return 0


def reserve_tavily_request(limit: int, *, now: datetime | None = None) -> bool:
    """Atomically reserve one attempt before sending it. Refuse a missing or unwritable DB."""
    if limit <= 0:
        return False
    try:
        market_tz = ZoneInfo("America/New_York")
        day = (now or datetime.now(market_tz)).astimezone(market_tz).date().isoformat()
        path = Path(get_config().database_path).expanduser().resolve()
        # Open only the deployed DB. Creating an empty replacement could reset the cap.
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=1.0)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS tavily_daily_requests (
                market_day TEXT PRIMARY KEY NOT NULL,
                request_count INTEGER NOT NULL
            )""")
            reserved = db.execute("""INSERT INTO tavily_daily_requests (market_day, request_count) VALUES (?, 1)
                ON CONFLICT(market_day) DO UPDATE SET request_count = request_count + 1
                WHERE request_count < ?""", (day, limit))
            return reserved.rowcount == 1
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError, ZoneInfoNotFoundError):
        return False
